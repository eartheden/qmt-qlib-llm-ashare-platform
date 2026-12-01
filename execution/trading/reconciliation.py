"""仿真与回测一致性校验 —— 盘后对比实际成交与理论成交，定位偏差来源。"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from loguru import logger


@dataclass
class DeviationReport:
    """偏差报告。"""

    trade_date: str
    total_orders: int
    filled_orders: int
    missing_orders: int
    price_deviation_bps: float
    details: str


class ConsistencyChecker:
    """对比回测理论成交与仿真实际成交。"""

    def check(
        self,
        backtest_trades: pd.DataFrame,
        actual_trades: pd.DataFrame,
        trade_date: str,
    ) -> DeviationReport:
        """两类 DataFrame 均含 symbol/side/price/volume 列。"""
        required = {"symbol", "side", "price", "volume"}
        for name, df in (("backtest", backtest_trades), ("actual", actual_trades)):
            if df is not None and not df.empty and not required.issubset(df.columns):
                raise ValueError(f"{name} 成交表缺少列：{required - set(df.columns)}")

        if backtest_trades is None or backtest_trades.empty:
            return DeviationReport(trade_date, 0, 0, 0, 0.0, "无理论成交")

        # 优先按幂等流水号一对一匹配；没有流水号时按（symbol, side, volume）
        # 加出现序号配对，避免一笔成交被多笔理论委托重复匹配。
        if "remark" in backtest_trades.columns and "remark" in actual_trades.columns:
            keys = ["remark"]
            left, right = backtest_trades, actual_trades
        else:
            keys = ["symbol", "side"]
            if "volume" in backtest_trades.columns and "volume" in actual_trades.columns:
                keys.append("volume")
            left, right = backtest_trades.copy(), actual_trades.copy()
            left["_match_seq"] = left.groupby(keys).cumcount()
            right["_match_seq"] = right.groupby(keys).cumcount()
            keys.append("_match_seq")
        merged = left.merge(right, on=keys, suffixes=("_bt", "_act"), how="left")
        filled = int(merged["price_act"].notna().sum())
        missing = len(merged) - filled
        dev = (merged["price_act"] - merged["price_bt"]).abs() / merged["price_bt"] * 10000
        avg_dev = float(dev.mean()) if not dev.empty and not dev.isna().all() else 0.0

        detail_lines = []
        if missing > 0:
            detail_lines.append(f"未成交 {missing} 笔（可能涨停未买/跌停未卖/流动性不足）")
        if avg_dev > 10:
            detail_lines.append(f"平均滑点 {avg_dev:.1f} bps 偏高，检查盘口与拆单逻辑")

        report = DeviationReport(
            trade_date=trade_date,
            total_orders=len(merged),
            filled_orders=filled,
            missing_orders=missing,
            price_deviation_bps=avg_dev,
            details="; ".join(detail_lines) or "一致性良好",
        )
        logger.info(f"一致性校验 {trade_date}：{report.details}")
        return report
