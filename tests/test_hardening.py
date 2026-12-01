"""加固模块测试：WAL 灾备 / Notifier 分级 / 预检 / 多模型 IC 筛选。

全部离线，不依赖真实网络与 xtquant。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from execution.notification import Alert, AlertLevel, NoopNotifier, WebhookNotifier
from execution.risk.ears import EARSRiskEngine, MarketState, RiskAction
from execution.trading.wal import WALAction, WALRecord, WALStatus, WALStore
from research.models.ensemble import evaluate_models, select_and_average
from scripts.preflight import run_preflight
from shared.schema.config import RiskRulesConfig
from shared.schema.signal import make_order_remark


def test_wal_recover_marks_filled_and_cancels_pending(tmp_path):
    store = WALStore(tmp_path / "wal")
    date = "20261201"
    rec_filled = WALRecord(
        ts="2026-12-01T09:30:00", trade_date=date,
        remark=make_order_remark("daily_topk", date, "600519.SH", 1),
        symbol="600519.SH", action=WALAction.BUY, quantity=100,
        status=WALStatus.SUBMITTED,
    )
    rec_pending = WALRecord(
        ts="2026-12-01T09:31:00", trade_date=date,
        remark=make_order_remark("daily_topk", date, "000001.SZ", 2),
        symbol="000001.SZ", action=WALAction.BUY, quantity=200,
        status=WALStatus.SUBMITTED,
    )
    store.append(rec_filled)
    store.append(rec_pending)

    cancelled: list[str] = []

    def cancel_fn(remark: str) -> bool:
        cancelled.append(remark)
        return True

    report = store.recover(
        date, cancel_fn, query_filled_fn=lambda _: {rec_filled.remark}
    )
    assert report.scanned == 2
    assert report.filled == 1
    assert report.cancelled == 1
    assert cancelled == [rec_pending.remark]

    final = {r.remark: r.status for r in store.load(date) if r.status in (
        WALStatus.FILLED, WALStatus.CANCELLED
    )}
    assert final[rec_filled.remark] == WALStatus.FILLED
    assert final[rec_pending.remark] == WALStatus.CANCELLED


def test_wal_rejects_malformed_remark(tmp_path):
    store = WALStore(tmp_path / "wal")
    store.append(
        WALRecord(
            ts="2026-12-01T09:30:00", trade_date="20261201",
            remark="not-a-valid-remark", symbol="600519.SH",
            action=WALAction.BUY, quantity=100,
        )
    )
    # 非法流水号在 load 时被跳过，不构成恢复依据
    assert store.load("20261201") == []


def test_notifier_payload_by_vendor():
    alert = Alert(title="熔断", content="单日回撤超 3%", level=AlertLevel.CRITICAL)
    wecom = WebhookNotifier("https://qyapi.weixin.qq.com/x")._payload(alert)
    assert wecom["msgtype"] == "text"
    assert "[CRITICAL]" in wecom["text"]["content"]  # type: ignore[index]
    assert WebhookNotifier("https://oapi.dingtalk.com/x")._payload(alert)["msgtype"] == "text"
    assert WebhookNotifier("https://open.feishu.cn/x")._payload(alert)["msg_type"] == "text"
    assert NoopNotifier().push(alert) is True


def test_preflight_never_blocks_research():
    report = run_preflight(strict_live=False)
    # Python/依赖/目录可写是必需项，必须全部通过
    required = [i for i in report.items if i.required]
    assert all(i.passed for i in required), [i.detail for i in required if not i.passed]
    assert isinstance(report.render(), str)


def test_ears_verdict_construction_and_drawdown_direction():
    """所有风控裁决必须能构造；上涨不得触发回撤熔断，下跌 3% 必须熔断。"""
    engine = EARSRiskEngine(RiskRulesConfig())
    state = MarketState(
        symbol="000001.SZ", daily_pnl_pct=0.05, avg_turnover_20d=50_000_000
    )
    verdict = engine.check(state, "buy")
    assert verdict.action == RiskAction.ALLOW

    blocked = engine.check(MarketState(
        symbol="000001.SZ", is_st=True, avg_turnover_20d=50_000_000
    ), "buy")
    assert blocked.action == RiskAction.BLOCK

    engine2 = EARSRiskEngine(RiskRulesConfig())
    down = engine2.check(MarketState(
        symbol="000001.SZ", daily_pnl_pct=-0.031, avg_turnover_20d=50_000_000
    ), "buy")
    assert down.action == RiskAction.CIRCUIT_BREAK
    assert engine2.check(state, "buy").action == RiskAction.CIRCUIT_BREAK


def test_ensemble_filters_and_averages():
    dates = pd.date_range("2024-01-01", periods=20, freq="B")
    symbols = ["000001.SZ", "600519.SH", "600036.SH", "000002.SZ"]  # 每日需 >=3 只才能算截面 IC
    idx = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    rng = np.random.default_rng(42)
    label = pd.Series(rng.normal(0, 0.02, len(idx)), index=idx)
    preds = {
        "good": label + pd.Series(rng.normal(0, 0.001, len(idx)), index=idx),
        "bad": pd.Series(rng.normal(0, 0.1, len(idx)), index=idx),
    }
    scores = evaluate_models(preds, label)
    by_name = {s.name: s for s in scores}
    assert by_name["good"].ic > by_name["bad"].ic

    ensemble, selected = select_and_average(scores, min_ic=0.1, min_icir=0.0, top_n=3)
    assert len(selected) == 1
    assert selected[0].name == "good"
    assert len(ensemble) > 0
    assert ensemble.name == "pred"
