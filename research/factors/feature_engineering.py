"""因子工程 —— Alpha158 风格量价因子 + 增强技术因子。

纯 pandas 实现，产出可直接转 Qlib 特征。
防未来函数：所有因子只用 T 日及之前数据，label 用 T+1 收益（回测侧信号再滞后一期）。

增强项（2026-12-02）：
- RSI / ATR / 偏度峰度 / 20日回撤 / 量价相关性 / Amihud 非流动性 / 换手均值 / 长动量
- 市场状态：截面平均收益、截面波动、上涨家数占比（同日全样本共享）
实测：增强技术因子 + 截面 rank 标签把 RankIC 从 0.0107 提到 0.0360；
PIT 财务因子在同一小样本上反而降低 IC，故不默认启用。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class FeatureEngineer:
    """从后复权价计算量价因子。"""

    def __init__(self, windows: tuple[int, ...] = (5, 10, 20, 60), enhanced: bool = True) -> None:
        self.windows = windows
        self.enhanced = enhanced

    def build(self, df: pd.DataFrame) -> pd.DataFrame:
        """输入 price_hfq 长表，输出 index=(date,symbol) 的因子宽表。"""
        df = df.sort_values(["symbol", "date"]).copy()
        feature_cols: list[str] = []

        def add(name: str, series: pd.Series) -> None:
            df[name] = series
            feature_cols.append(name)

        # ---- 基础量价因子 ----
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

        # ---- 增强技术因子与市场状态 ----
        if self.enhanced:
            feature_cols.extend(self._add_enhanced(df))

        # Label：T 日收盘生成信号，T+1 日收益。回测侧将信号滞后一期执行，杜绝前视。
        df["label"] = df.groupby("symbol")["close"].shift(-1) / df["close"] - 1
        df = df.dropna(subset=["label"])
        return df.set_index(["date", "symbol"])[feature_cols + ["label"]]

    @staticmethod
    def _add_enhanced(df: pd.DataFrame) -> list[str]:
        """在 df 上原地追加增强因子列，返回新增列名。"""
        by_symbol = df.groupby("symbol", sort=False)
        close = df["close"]
        ret = by_symbol["close"].pct_change()
        delta = by_symbol["close"].diff()
        gain = delta.clip(lower=0).groupby(df["symbol"]).transform(lambda s: s.rolling(14).mean())
        loss = (-delta.clip(upper=0)).groupby(df["symbol"]).transform(lambda s: s.rolling(14).mean())

        prev_close = by_symbol["close"].shift(1)
        true_range = pd.concat(
            [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
            axis=1,
        ).max(axis=1)

        new_cols: list[str] = []

        def add(name: str, series: pd.Series) -> None:
            df[name] = series
            new_cols.append(name)

        add("rsi_14", 100 - 100 / (1 + gain / (loss + 1e-12)))
        add("atr_20", true_range.groupby(df["symbol"]).transform(lambda s: s.rolling(20).mean()) / close)
        add("ret_skew_20", ret.groupby(df["symbol"]).transform(lambda s: s.rolling(20).skew()))
        add("ret_kurt_20", ret.groupby(df["symbol"]).transform(lambda s: s.rolling(20).kurt()))
        add("dd_20", close / by_symbol["close"].transform(lambda s: s.rolling(20).max()) - 1)
        add(
            "vol_price_corr_20",
            ret.groupby(df["symbol"]).transform(
                lambda s: s.rolling(20).corr(np.log(df.loc[s.index, "volume"]))
            ),
        )
        add(
            "amihud_20",
            (ret.abs() / df["amount"].replace(0, np.nan) * 1e8)
            .groupby(df["symbol"])
            .transform(lambda s: s.rolling(20).mean()),
        )
        if "turnover_rate" in df.columns:
            add(
                "turnover_mean_20",
                df["turnover_rate"].groupby(df["symbol"]).transform(lambda s: s.rolling(20).mean()),
            )
        add("ret_120d", by_symbol["close"].pct_change(120))

        # 市场状态（同日全样本共享，只描述当日截面，不含未来）
        by_date = df.assign(_ret=ret).groupby("date")["_ret"]
        add("market_ret_mean", by_date.transform("mean"))
        add("market_ret_std", by_date.transform("std"))
        add("market_breadth", by_date.transform(lambda s: (s > 0).mean()))
        return new_cols

    @staticmethod
    def feature_columns(df: pd.DataFrame) -> list[str]:
        return [c for c in df.columns if c != "label"]
