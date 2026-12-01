"""阶段二数据层离线自检 —— 全部用 mock 数据，不依赖网络/账号。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

from data.cleaners.pit_aligner import PITAligner
from data.collectors.baostock_collector import PITDataError, BaoStockCollector
from data.quality.validator import DataValidator
from llm.pipeline import SentimentPipeline
from shared.schema.config import LLMConfig


def test_pit_aligner_uses_announcement_date_not_report_period() -> None:
    """验证 PIT 对齐按公告日生效，报告期早于公告日时不能用报告期偷看。"""
    financials = pd.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            "ann_date": ["20260430", "20260831"],   # 公告日
            "report_period": ["20260331", "20260630"],  # 报告期（更早）
            "field": ["profit_roeAvg", "profit_roeAvg"],
            "value": [0.05, 0.08],
        }
    )
    aligner = PITAligner()
    trade_dates = pd.Series(["20260515", "20260715"])
    result = aligner.align(financials, trade_dates)

    # 5月15日：年报已公告(4/30)，但半年报(报告期6/30)尚未公告 -> 只能用 0.05
    may = result.loc[("2026-05-15", "600000.SH"), "profit_roeAvg"]
    assert float(may) == pytest.approx(0.05)
    # 7月15日：半年报已公告(8/31)还没到，仍用 0.05；若误用报告期 6/30 会拿到 0.08 = 未来函数
    jul = result.loc[("2026-07-15", "600000.SH"), "profit_roeAvg"]
    assert float(jul) == pytest.approx(0.05)


def test_financial_without_pubdate_is_rejected() -> None:
    """铁律：财务数据缺 pubDate 直接抛错。"""
    df = pd.DataFrame({"code": ["sh.600000"], "statDate": ["2026-03-31"], "roeAvg": [0.05]})
    with pytest.raises(PITDataError):
        BaoStockCollector._normalize_financial(df, "600000.SH", "profit")


def test_normalize_maps_pubdate_to_ann_date() -> None:
    df = pd.DataFrame(
        {"code": ["sh.600000"], "pubDate": ["2026-04-30"], "statDate": ["2026-03-31"], "roeAvg": ["0.05"]}
    )
    out = BaoStockCollector._normalize_financial(df, "600000.SH", "profit")
    assert set(out["ann_date"]) == {"20260430"}
    assert set(out["report_period"]) == {"20260331"}
    assert "profit_roeAvg" in set(out["field"])


def test_quality_validator_catches_bad_data() -> None:
    df = pd.DataFrame(
        {
            "symbol": ["600000.SH", "600000.SH"],
            "date": ["2026-01-05", "2026-01-06"],
            "close": [10.0, 30.0],  # 200% 跳变
        }
    )
    report = DataValidator().validate(df)
    assert report.checks["复权跳变"] is False
    assert report.passed is False


def test_llm_degrades_without_api_key() -> None:
    """无 API key 时降级返回空列表，不抛异常。"""
    pipeline = SentimentPipeline(LLMConfig(), api_key="")
    assert pipeline.enabled is False
    assert pipeline.score([{"symbol": "600000.SH"}]) == []


def test_align_to_next_trading_slot() -> None:
    from llm.pipeline import align_to_next_trading_slot

    dates = ["20260515", "20260518", "20260519"]
    # 盘后发布只能影响下一交易日
    assert align_to_next_trading_slot(datetime(2026, 5, 15, 20, 0), dates) == "20260518"
    # 开盘前发布可影响当日
    assert align_to_next_trading_slot(datetime(2026, 5, 18, 8, 0), dates) == "20260518"
