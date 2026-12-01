"""因子工程 —— Alpha158 风格量价因子 + 自定义动量/波动因子。

纯 pandas 实现，产出可直接转 Qlib 特征。
防未来函数：所有因子只用 T 日及之前数据，label 用 T+1 收益（回测侧信号再滞后一期）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class FeatureEngineer:
    """从后复权价计算量价因子。"""

    def __init__(self, windows: tuple[int, ...] = (5, 10, 20, 60)) -> None:
        self.windows = windows

    def build(self, df: pd.DataFrame) -> pd.DataFrame:
        """输入 price_hfq 长表，输出 index=(date,symbol) 的因子宽表。"""
        df = df.sort_values(["symbol", "date"]).copy()
        base_cols = {"date", "symbol", "open", "high", "low", "close", "volume", "amount", "pct_chg"}
        feature_cols: list[str] = []

        def add(name: str, series: pd.Series) -> None:
            df[name] = series
            feature_cols.append(name)

        # 收益率类
        for w in self.windows:
            add(f"ret_{w}d", df.groupby("symbol")["close"].pct_change(w))
        ret_1d = df.groupby("symbol")["close"].pct_change(1)
        add("ret_1d", ret_1d)

        # 动量：过去20日剔除最近5日（经典 1-month reversal 规避）
        add(
            "mom_20d_ex5",
            df.groupby("symbol")["close"].transform(lambda s: s.shift(5) / s.shift(25) - 1),
        )

        # 波动率
        add("vol_20d", ret_1d.groupby(df["symbol"]).transform(lambda s: s.rolling(20).std()))

        # 均线偏离
        for w in (5, 20, 60):
            ma = df.groupby("symbol")["close"].transform(lambda s: s.rolling(w).mean())
            add(f"bias_{w}d", df["close"] / ma - 1)

        # 量能
        add("vol_ratio_5d", df.groupby("symbol")["volume"].transform(lambda s: s / s.rolling(5).mean()))
        add("amount_log", np.log1p(df["amount"].clip(lower=0)))
        if "turnover_rate" in df.columns:
            add("turnover_rate", pd.to_numeric(df["turnover_rate"], errors="coerce"))

        # 价格位置
        add("high_low_ratio", df["high"] / df["low"] - 1)
        roll_min = df.groupby("symbol")["low"].transform(lambda s: s.rolling(20).min())
        roll_max = df.groupby("symbol")["high"].transform(lambda s: s.rolling(20).max())
        add("close_position", (df["close"] - roll_min) / (roll_max - roll_min + 1e-8))

        # Label：T 日收盘生成信号，T+1 日收益。回测侧将信号滞后一期执行，杜绝前视。
        df["label"] = df.groupby("symbol")["close"].shift(-1) / df["close"] - 1
        df = df.dropna(subset=["label"])
        return df.set_index(["date", "symbol"])[feature_cols + ["label"]]

    @staticmethod
    def feature_columns(df: pd.DataFrame) -> list[str]:
        return [c for c in df.columns if c != "label"]
