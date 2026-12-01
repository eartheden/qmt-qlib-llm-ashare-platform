"""端到端关键不变量测试 —— 防未来函数 / 幂等 / T+1 / 数据校验。

这些是量化平台最容易出错且后果最严重的地方，固化成回归测试。
不依赖真实网络，用最小构造数据验证。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from data.cleaners.pit_aligner import PITAligner
from data.collectors.ths_financial_collector import FinancialDataError, THSFinancialCollector
from execution.trading.rebalancer import Position, Rebalancer
from research.backtest.engine import TopkDropoutBacktest, annualized_return
from research.factors.feature_engineering import FeatureEngineer
from research.models.trainer import WalkForwardTrainer
from shared.schema.signal import make_order_remark, parse_order_remark


def _mini_price() -> pd.DataFrame:
    """构造两只股票各 30 天的行情。"""
    dates = pd.date_range("2024-01-01", periods=30, freq="B")
    rows = []
    for symbol, base in [("000001.SZ", 10.0), ("600519.SH", 100.0)]:
        for i, d in enumerate(dates):
            close = base * (1 + 0.01 * np.sin(i / 3))
            rows.append(
                {
                    "date": d, "symbol": symbol,
                    "open": close * 0.995, "high": close * 1.01, "low": close * 0.99,
                    "close": close, "volume": 1_000_000.0 + i * 1000,
                    "amount": close * 1_000_000, "turnover_rate": 0.5,
                    "pct_chg": 0.5,
                }
            )
    return pd.DataFrame(rows)


def test_feature_label_is_next_day_return() -> None:
    """标签必须是 T+1 收益，且因子不含未来数据。"""
    features = FeatureEngineer(windows=(5, 10)).build(_mini_price())
    assert "label" in features.columns
    assert features.index.names == ["date", "symbol"]
    # 最后一天 label 必为 NaN（无未来收益），已被 dropna 剔除
    max_date = features.index.get_level_values("date").max()
    assert max_date < pd.Timestamp("2024-02-09")


def test_backtest_signal_lagged_one_day() -> None:
    """T 日信号只能决定 T+1 持仓 —— 用极端信号验证不吃当日收益。"""
    dates = pd.date_range("2024-01-01", periods=5, freq="B")
    idx = pd.MultiIndex.from_product([dates, ["000001.SZ", "600519.SH"]], names=["date", "symbol"])
    # 每个交易日 000001 信号最高
    preds = pd.DataFrame({"pred": [1.0, 0.0] * 5}, index=idx)
    raw = _mini_price()
    raw = raw[raw["date"].isin(dates)].copy()
    raw["pct_chg"] = 0.0
    result = TopkDropoutBacktest(topk=1, n_drop=0, capital=100_000).run(preds, raw)
    # 首日无信号应跳过，收益天数应为 4 而非 5
    assert len(result.daily_returns) == 4
    # 关键：持仓必须真正建立，收益不能全是 0（曾因多索引取错层导致换手恒为 0）
    assert result.turnover > 0
    assert (result.daily_returns.abs() > 1e-9).any()


def test_dropout_buffer_reduces_turnover() -> None:
    """TopkDropout 缓冲应显著降低换手，而不是排名一变就换仓。"""
    dates = pd.date_range("2024-01-01", periods=12, freq="B")
    symbols = ["000001.SZ", "600519.SH", "000002.SZ"]
    idx = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    rows = []
    for d in dates:
        # 后 7 天把 000002 换到第二位；有缓冲时不应立刻换掉 600519
        scores = (1.0, 0.5, 0.0) if d < dates[5] else (1.0, 0.0, 0.5)
        for s, v in zip(symbols, scores):
            rows.append(v)
    preds = pd.DataFrame({"pred": rows}, index=idx)

    raw = _mini_price()
    extra = raw[raw["symbol"] == "000001.SZ"].copy()
    extra["symbol"] = "000002.SZ"
    raw = pd.concat([raw, extra], ignore_index=True)
    raw = raw[raw["date"].isin(dates)].copy()
    raw["pct_chg"] = 0.0
    no_buffer = TopkDropoutBacktest(topk=2, n_drop=0, capital=100_000).run(preds, raw)
    buffered = TopkDropoutBacktest(topk=2, n_drop=1, capital=100_000).run(preds, raw)
    assert buffered.turnover < no_buffer.turnover


def test_rank_label_training_supported() -> None:
    """截面 rank 标签必须能完成 Walk-Forward 且产出样本外预测。"""
    features = FeatureEngineer(windows=(5, 10), enhanced=False).build(_mini_price())
    result = WalkForwardTrainer(
        train_window=10, test_window=5, label_mode="rank"
    ).fit_predict(features)
    assert not result.predictions.empty
    assert result.n_windows >= 1


def test_pit_uses_announcement_not_report_period() -> None:
    """PIT 对齐必须用公告日，报告期在公告日之前不可见。"""
    fin = pd.DataFrame(
        {
            "symbol": ["600519.SH", "600519.SH"],
            "ann_date": ["20240403", "20241030"],
            "report_period": ["20231231", "20240630"],
            "field": ["ths_basic_eps", "ths_basic_eps"],
            "value": [59.49, 30.0],
        }
    )
    aligner = PITAligner()
    trade_dates = pd.Series(pd.date_range("2024-01-01", "2024-06-30", freq="B"))
    panel = aligner.align(fin, trade_dates)
    # 公告日 2024-04-03 之前，PIT 面板不应有任何该股票的财务快照
    before = panel.loc[panel.index.get_level_values("date") < pd.Timestamp("2024-04-03")]
    assert before.empty  # 公告日之前完全不可见
    # 2024-06-03 是交易日（周一），此时年报已公告，中报（公告日 2024-10-30）未公告
    after_ann = panel.loc[pd.Timestamp("2024-06-03")]
    assert float(after_ann["ths_basic_eps"].iloc[0]) == 59.49  # 年报可见，中报尚未公告


def test_pit_latest_row_does_not_mix_stale_fields() -> None:
    """最新公告缺失的字段不得沿用上一份公告 —— 整条快照一起切换。"""
    fin = pd.DataFrame({
        "symbol": ["000001.SZ"] * 4,
        "ann_date": ["20240101", "20240401", "20240401", "20240701"],
        "report_period": ["20231231", "20240331", "20240331", "20240630"],
        "field": ["eps", "eps", "roe", "roe"],
        "value": [1.0, 2.0, 0.2, 0.3],
    })
    panel = PITAligner().align(fin, pd.Series(pd.to_datetime(["20240501", "20240801"])))
    may = panel.loc[pd.Timestamp("2024-05-01")].iloc[0]
    aug = panel.loc[pd.Timestamp("2024-08-01")].iloc[0]
    assert float(may["eps"]) == 2.0 and float(may["roe"]) == 0.2
    # 7 月公告只披露 roe：快照必须整条切到 7 月，eps 为 NaN，不能沿用 4 月的 2.0
    assert pd.Timestamp(aug["ann_date"]) == pd.Timestamp("2024-07-01")
    assert pd.isna(aug["eps"])
    assert float(aug["roe"]) == 0.3


def test_backtest_volume_participation_limit() -> None:
    """回测必须尊重当日成交量参与率，不能假设无限流动性。"""
    dates = pd.date_range("2024-01-01", periods=4, freq="B")
    symbols = ["000001.SZ", "600519.SH"]
    idx = pd.MultiIndex.from_product([dates, symbols], names=["date", "symbol"])
    preds = pd.DataFrame({"pred": [1.0, 0.0] * len(dates)}, index=idx)
    rows = []
    for d in dates:
        for s in symbols:
            rows.append({
                "date": d, "symbol": s, "close": 10.0, "pct_chg": 0.0,
                "volume": 1_000.0 if s == "000001.SZ" else 1_000_000.0,
            })
    raw = pd.DataFrame(rows)
    # capital=100_000, topk=1 -> 每票 100_000 元；低价股当日成交额仅 1 万元，
    # 1% 参与率上限 100 元，必须拒买；高价股当日成交额 1000 万，允许买入。
    result = TopkDropoutBacktest(topk=1, n_drop=0, capital=100_000).run(preds, raw)
    assert result.turnover == 0.0


def test_financial_without_real_announcement_rejected() -> None:
    """财务数据无真实公告日必须拒绝入库。"""
    bad = pd.DataFrame({"symbol": ["600519.SH"], "ann_date": [None], "value": [1.0]})
    with pytest.raises(FinancialDataError):
        THSFinancialCollector._enforce_pubdate(bad)


def test_report_name_mapping() -> None:
    """同花顺报告期名称 -> 报告期日期映射正确。"""
    assert THSFinancialCollector._parse_report_name("2025三季报") == ("20250930", "2025")
    assert THSFinancialCollector._parse_report_name("2024年报") == ("20241231", "2024")
    assert THSFinancialCollector._parse_report_name("乱码") is None


def test_order_remark_idempotent_with_underscore() -> None:
    """策略名含下划线时流水号仍可正确解析（防重复下单）。"""
    for strategy in ("daily_topk", "weekly_topk", "a_b_c"):
        remark = make_order_remark(strategy, "20261201", "600000.SH", 7)
        parsed = parse_order_remark(remark)
        assert parsed == (strategy, "20261201", "600000.SH", 7)


def test_rebalancer_respects_t_plus_1() -> None:
    """当日买入的持仓当日不可卖出。"""
    reb = Rebalancer(capital=1_000_000)
    positions = [Position(symbol="000001.SZ", volume=1000, cost_price=10.0, bought_today=True)]
    orders = reb.plan(
        target_weights={"600519.SH": 0.5},
        positions=positions,
        prices={"000001.SZ": 10.0, "600519.SH": 100.0},
        volumes={"000001.SZ": 1_000_000, "600519.SH": 1_000_000},
    )
    assert not any(o.symbol == "000001.SZ" and o.side == "sell" for o in orders)


def test_rebalancer_excludes_st_and_suspended() -> None:
    """ST / 停牌标的不得进入调仓指令。"""
    reb = Rebalancer(capital=1_000_000)
    orders = reb.plan(
        target_weights={"000001.SZ": 0.3, "600519.SH": 0.3},
        positions=[],
        prices={"000001.SZ": 10.0, "600519.SH": 100.0},
        volumes={"000001.SZ": 1_000_000, "600519.SH": 1_000_000},
        st_symbols={"000001.SZ"},
        suspended={"600519.SH"},
    )
    assert orders == []


def test_annualized_return_geometric() -> None:
    """年化收益必须按几何复利计算，不能用 (prod-1)**(252/n) 的错误公式。"""
    # 每天 +0.1%，252 天 -> 约 +28.7%（不是负数）
    r = pd.Series([0.001] * 252)
    val = annualized_return(r)
    assert 0.25 < val < 0.32
    # 三年累计 +20.8% / 690 交易日 -> 年化约 +7%，不能出现 -43% 这种符号错误
    equity = pd.Series(np.geomspace(1.0, 1.208, num=690))
    r2 = equity / equity.shift(1).fillna(1.0) - 1
    val2 = annualized_return(r2)
    assert 0.05 < val2 < 0.10
