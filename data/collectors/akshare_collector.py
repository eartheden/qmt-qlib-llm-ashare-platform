"""AkShare 行情采集器 —— 完全免费、无需注册/Token。

用途：全A股日线行情（后复权算收益、原始价算涨跌停）、股票列表、交易日历。
铁律：AkShare 部分财务接口只有报告期无公告日，财务数据一律走 BaoStock（见 baostock_collector.py）。
"""

from __future__ import annotations

import time
from datetime import datetime

import pandas as pd
from loguru import logger

# 原始价列名（AkShare 返回中文列）到标准英文列的映射
_COLUMN_MAP = {
    "日期": "date",
    "开盘": "open",
    "收盘": "close",
    "最高": "high",
    "最低": "low",
    "成交量": "volume",
    "成交额": "amount",
    "振幅": "amplitude",
    "涨跌幅": "pct_chg",
    "涨跌额": "change",
    "换手率": "turnover_rate",
}


class AkShareCollector:
    """全A股行情采集。免费源为网页爬虫封装，需控制请求频率。"""

    def __init__(self, request_interval: float = 0.3) -> None:
        self.request_interval = request_interval

    def fetch_daily(
        self, symbol: str, start_date: str, end_date: str, adjust: str = "hfq"
    ) -> pd.DataFrame:
        """取单只股票日线。

        Args:
            symbol: 6位代码，如 600519
            adjust: hfq=后复权（算收益率用），""=不复权（算涨跌停/委托价用）

        Returns:
            标准英文列名 DataFrame
        """
        import akshare as ak

        time.sleep(self.request_interval)
        # AkShare 1.20.46+ 将 stock_zh_a_hist 更名为 stock_zh_a_hist_em，做兼容
        fetch = getattr(ak, "stock_zh_a_hist_em", None) or ak.stock_zh_a_hist
        df = fetch(
            symbol=symbol, period="daily", start_date=start_date, end_date=end_date, adjust=adjust
        )
        if df is None or df.empty:
            logger.warning(f"AkShare 无行情数据：{symbol} {start_date}-{end_date}")
            return pd.DataFrame()
        out = df.rename(columns=_COLUMN_MAP)
        out["date"] = pd.to_datetime(out["date"], format="%Y-%m-%d", errors="coerce")
        out["symbol"] = self._to_full_symbol(symbol)
        return out.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)

    def fetch_all_symbols(self) -> pd.DataFrame:
        """取全A股实时快照，含退市标记所需的代码清单。"""
        import akshare as ak

        df = ak.stock_zh_a_spot_em()
        if df is None or df.empty:
            logger.warning("AkShare 股票列表为空")
            return pd.DataFrame()
        out = df[["代码", "名称"]].rename(columns={"代码": "symbol", "名称": "name"})
        out["symbol"] = out["symbol"].map(self._to_full_symbol)
        return out

    @staticmethod
    def _to_full_symbol(code: str) -> str:
        """6位代码 -> 带市场后缀。"""
        code = str(code).zfill(6)
        if code.startswith(("6", "9")):
            return f"{code}.SH"
        if code.startswith(("4", "8")):
            return f"{code}.BJ"
        return f"{code}.SZ"

    @staticmethod
    def now_str() -> str:
        return datetime.now().isoformat()
