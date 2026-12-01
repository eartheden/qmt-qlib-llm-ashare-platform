"""财务数据 Point-in-Time 对齐 —— 严禁未来函数。

核心：财报只能用「实际公告日 ann_date」之后的数据，不能用 report_period 或 f_ann_date 之后。
"""

from __future__ import annotations

import pandas as pd
from loguru import logger

REQUIRED_COLS = {"symbol", "ann_date", "report_period", "field", "value"}


class PITAligner:
    """将财报原始表对齐为按公告日生效的 PIT 面板。"""

    def __init__(self, announce_col: str = "ann_date") -> None:
        self.announce_col = announce_col

    def align(self, financials: pd.DataFrame, trade_dates: pd.Series) -> pd.DataFrame:
        """对每个交易日，取当日及之前最近一条已公告财报。

        Args:
            financials: 含 symbol/ann_date/report_period/field/value 的长表
            trade_dates: 有序交易日序列

        Returns:
            宽表 index=(date, symbol)，columns=财务字段
        """
        missing = REQUIRED_COLS - set(financials.columns)
        if missing:
            raise ValueError(f"财报表缺少必要列：{missing}")

        df = financials.copy()
        df[self.announce_col] = pd.to_datetime(df[self.announce_col], format="%Y%m%d", errors="coerce")
        if df[self.announce_col].isna().any():
            bad = int(df[self.announce_col].isna().sum())
            logger.warning(f"发现 {bad} 条无法解析公告日的财报，已剔除")
            df = df.dropna(subset=[self.announce_col])

        wide = df.pivot_table(
            index=[self.announce_col, "symbol"], columns="field", values="value", aggfunc="last"
        ).sort_index()

        dates = pd.to_datetime(trade_dates)
        result_frames: list[pd.DataFrame] = []
        for trade_date in dates:
            # 每个 symbol 取公告日 <= trade_date 的**整条**最新快照。
            # 不能用 groupby.last()：它会逐列跳过 NaN，导致新公告里缺失的字段
            # 仍沿用旧公告的值，等于把过期财报当成最新财报。
            snapshot = wide.reset_index()
            snapshot = snapshot[snapshot[self.announce_col] <= trade_date]
            latest = snapshot.sort_values(self.announce_col).groupby("symbol").tail(1)
            latest.insert(0, "date", trade_date)
            result_frames.append(latest.set_index(["date", "symbol"]))

        if not result_frames:
            return pd.DataFrame()
        return pd.concat(result_frames).sort_index()
