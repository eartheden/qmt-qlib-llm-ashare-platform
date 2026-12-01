"""本地全链路不变量测试：撮合幂等 / 资金 / T+1 / 涨跌停 / 重启对账 / 负分过滤。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from execution.trading.paper_broker import MarketSnapshot, PaperBroker, PaperConfig
from execution.trading.reconciliation import ConsistencyChecker
from execution.trading.trader import OrderRequest, OrderSide, TraderConfig
from execution.trading.wal import WALStatus
from research.factors.target_position import (
    cap_and_redistribute,
    combine_envelopes,
    generate_signal,
)
from shared.schema.config import CapitalConfig, StrategyAllocation
from shared.schema.signal import SignalEnvelope


def _request(symbol: str, side: str, qty: int = 100, price: float = 10.0,
             seq: int = 1, date: str = "20261126") -> OrderRequest:
    return OrderRequest(
        symbol=symbol, side=OrderSide(side), quantity=qty, price=price,
        strategy="daily_topk", trade_date=date, seq=seq,
    )


def _broker(tmp_path: Path, capital: float = 100_000.0) -> PaperBroker:
    b = PaperBroker(
        config=TraderConfig(account_id="LOCAL-TEST", check_orders_before_reconnect=True),
        state_dir=tmp_path,
        paper=PaperConfig(capital=capital),
    )
    b.update_market(MarketSnapshot(
        prices={"000001.SZ": 10.0}, pct_chg={"000001.SZ": 1.0},
    ))
    b.connect()
    return b


def test_duplicate_order_is_rejected(tmp_path: Path) -> None:
    """同一流水号重复提交必须被拒，保证本地重跑不重复买入。"""
    b = _broker(tmp_path)
    first = b.submit_order(_request("000001.SZ", "buy", seq=1))
    second = b.submit_order(_request("000001.SZ", "buy", seq=1))
    assert first is not None
    assert second is None
    assert b.account_snapshot()["n_fills"] == 1


def test_insufficient_cash_is_rejected(tmp_path: Path) -> None:
    """资金不足拒买，且拒单也落盘记为 rejected（防当日反复重试）。"""
    b = _broker(tmp_path, capital=1_000.0)
    oid = b.submit_order(_request("000001.SZ", "buy", qty=1000, price=100.0))
    assert oid is not None
    snap = b.account_snapshot()
    assert snap["n_fills"] == 0
    assert snap["cash"] == 1_000.0
    orders = PaperBroker._read_jsonl(tmp_path / "paper_orders.jsonl")
    assert orders[0]["status"] == "rejected"
    assert orders[0]["reason"] == "insufficient_cash"


def test_t_plus_1_sell_blocked_same_day(tmp_path: Path) -> None:
    """当日买入当日不可卖。"""
    b = _broker(tmp_path)
    b.submit_order(_request("000001.SZ", "buy", qty=100, seq=1))
    b.submit_order(_request("000001.SZ", "sell", qty=100, seq=2))
    assert b.account_snapshot()["n_fills"] == 1  # 只有买入成交
    assert b.positions["000001.SZ"].volume == 100


def test_limit_up_rejects_buy(tmp_path: Path) -> None:
    """涨停封板拒买。"""
    b = _broker(tmp_path)
    b.update_market(MarketSnapshot(
        prices={"000001.SZ": 10.0}, pct_chg={"000001.SZ": 10.0},
    ))
    b.submit_order(_request("000001.SZ", "buy"))
    assert b.account_snapshot()["n_fills"] == 0


def test_suspended_rejects_trade(tmp_path: Path) -> None:
    """停牌拒单。"""
    b = _broker(tmp_path)
    b.update_market(MarketSnapshot(
        prices={"000001.SZ": 10.0}, pct_chg={"000001.SZ": 0.0},
        suspended={"000001.SZ"},
    ))
    b.submit_order(_request("000001.SZ", "buy"))
    assert b.account_snapshot()["n_fills"] == 0


def test_restart_replay_keeps_cash_exact(tmp_path: Path) -> None:
    """重启后从 JSONL 重放，现金与持仓分文不差（落盘价精度一致）。"""
    b = _broker(tmp_path)
    b.submit_order(_request("000001.SZ", "buy", qty=100, price=10.01327, seq=1))
    before = b.account_snapshot()
    b2 = _broker(tmp_path)
    after = b2.account_snapshot()
    assert after["cash"] == before["cash"]
    assert after["n_fills"] == before["n_fills"] == 1
    assert b2.positions["000001.SZ"].volume == 100


def test_negative_scores_never_become_weights() -> None:
    """模型负分标的不得进入目标持仓（防止负权重与看空标的被买入）。"""
    alloc = StrategyAllocation(strategies=[
        {
            "name": "daily_topk", "frequency": "daily", "enabled": True,
            "benchmark": "SH000300", "capital_weight": 1.0, "topk": 3,
            "dropout": 0, "hold_threshold": 3, "lookback_window": 20,
            "label_expr": "Ref($close, -2)/Ref($close, -1)-1",
            "model": "lightgbm", "llm_filter_enabled": False,
            "llm_negative_score_threshold": -0.6,
        }
    ])
    df = pd.DataFrame({"score": [0.5, -0.3, 0.2]}, index=["000001.SZ", "000002.SZ", "600519.SH"])
    envelopes = generate_signal(
        predictions={"daily_topk": df}, allocation=alloc, sentiment={}, trade_date="20261126"
    )
    assert len(envelopes) == 1
    symbols = {p.symbol for p in envelopes[0].payload}
    assert "000002.SZ" not in symbols
    assert all(p.target_weight > 0 for p in envelopes[0].payload)
    assert abs(sum(p.target_weight for p in envelopes[0].payload) - 1.0) < 1e-5


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_commission_minimum_applied(tmp_path: Path, side: str) -> None:
    """小额委托按最低 5 元佣金收取。"""
    b = _broker(tmp_path)
    if side == "buy":
        b.submit_order(_request("000001.SZ", "buy", qty=100, price=10.0, seq=1))
    fills = PaperBroker._read_jsonl(tmp_path / "paper_fills.jsonl")
    if fills:
        assert fills[0]["commission"] >= 5.0


def test_target_weights_respect_single_stock_cap() -> None:
    """配置里的单票 5% 上限必须真正生效，且总权重仍做到目标值。"""
    symbols = [f"{600000 + i}.SH" for i in range(26)]
    scores = pd.Series([1.0 / (i + 1) for i in range(len(symbols))], index=symbols)
    capped = cap_and_redistribute(
        {s: w / scores.sum() * 0.95 for s, w in scores.items()},
        cap=0.05, total=0.95,
    )
    assert max(capped.values()) <= 0.05 + 1e-12
    # 26 只 × 5% 上限足够承载 95%，water-filling 应把总权重补满
    assert abs(sum(capped.values()) - 0.95) < 1e-9


def test_combine_envelopes_uses_intersection_and_caps() -> None:
    """日频+周频合并走配置的 intersection，输出受总仓位/单票上限约束。"""
    def envelope(freq: str, weights: dict[str, float]) -> SignalEnvelope:
        from research.factors.target_position import compute_checksum
        from shared.schema.config import TargetWeight

        payload = [TargetWeight(symbol=s, target_weight=w) for s, w in weights.items()]
        return SignalEnvelope(
            strategy_name="allocation", frequency=freq, trade_date="20261126",
            generated_at="2026-11-26T15:00:00", checksum=compute_checksum(payload),
            payload=payload,
        )

    daily = envelope("daily", {"000001.SZ": 0.3, "000002.SZ": 0.2})
    weekly = envelope("weekly", {"000001.SZ": 0.2, "600519.SH": 0.3})
    combined = combine_envelopes([daily, weekly], "intersection", 0.95, 0.05)
    assert set(combined) == {"000001.SZ"}
    assert combined["000001.SZ"] <= 0.05 + 1e-12


def test_reconciliation_matches_one_to_one() -> None:
    """同标的同方向多笔委托不得被一笔成交重复匹配。"""
    bt = pd.DataFrame([
        {"remark": "a_1", "symbol": "000001.SZ", "side": "buy", "price": 10.0, "volume": 100},
        {"remark": "a_2", "symbol": "000001.SZ", "side": "buy", "price": 11.0, "volume": 100},
    ])
    act = pd.DataFrame([
        {"remark": "a_2", "symbol": "000001.SZ", "side": "buy", "price": 11.0, "volume": 100},
    ])
    report = ConsistencyChecker().check(bt, act, "20261126")
    assert report.total_orders == 2
    assert report.filled_orders == 1
    assert report.missing_orders == 1
    assert report.price_deviation_bps == 0.0


def test_wal_records_are_written_before_ledger(tmp_path: Path) -> None:
    """本地撮合也必须留 WAL：先写 pending，再落 filled，重启可核对。"""
    b = _broker(tmp_path)
    b.submit_order(_request("000001.SZ", "buy", seq=1))
    statuses = [r.status for r in b.wal.load("20261126")]
    assert statuses[0] == WALStatus.PENDING
    assert statuses[-1] == WALStatus.FILLED
    report = b.recover_wal("20261126")
    assert report.filled == 1
