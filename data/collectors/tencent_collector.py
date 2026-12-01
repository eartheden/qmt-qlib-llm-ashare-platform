"""腾讯行情采集器 —— 免费、无需 token、不限流。

为什么弃用 AkShare 东财源 / BaoStock：
- 东财 push2 行情接口短时间请求过多会临时限流（Push2RateLimitError），恢复需 5~40 分钟
- BaoStock 服务端在本环境登录卡死（socket 可连但无响应）
- 腾讯源 stock_zh_a_hist_tx 稳定、单次约 0.6s、双复权齐全，作为行情主源

双价口径：后复权(hfq)算收益率，不复权("")算涨跌停/委托价。
"""

from __future__ import annotations

import time

import pandas as pd
from loguru import logger

# 腾讯源英文列 -> 标准列
_COLUMN_MAP = {
    "date": "date",
    "open": "open",
    "close": "close",
    "high": "high",
    "low": "low",
    "volume": "volume",
    "amount": "amount",
    "turnover": "turnover_rate",
}


class TencentCollector:
    """腾讯日线行情采集，内部做轻量节流与失败重试。"""

    def __init__(self, request_interval: float = 0.15, retries: int = 2) -> None:
        self.request_interval = request_interval
        self.retries = retries

    def fetch_daily(
        self, symbol: str, start_date: str, end_date: str, adjust: str = "hfq"
    ) -> pd.DataFrame:
        """取单只股票日线。

        Args:
            symbol: 带市场前缀，如 sh600519 / sz000001
            adjust: hfq=后复权；""=不复权
        """
        import akshare as ak

        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                time.sleep(self.request_interval)
                df = ak.stock_zh_a_hist_tx(
                    symbol=symbol, start_date=start_date, end_date=end_date, adjust=adjust
                )
                if df is None or df.empty:
                    logger.warning(f"腾讯无行情 {symbol} adjust={adjust}")
                    return pd.DataFrame()
                out = df.rename(columns=_COLUMN_MAP)
                out = out[[c for c in _COLUMN_MAP.values() if c in out.columns]].copy()
                out["date"] = pd.to_datetime(out["date"], errors="coerce")
                for c in ["open", "high", "low", "close", "volume", "amount", "turnover_rate"]:
                    if c in out.columns:
                        out[c] = pd.to_numeric(out[c], errors="coerce")
                # 腾讯 turnover 为小数（0.0032=0.32%），统一为百分比
                if "turnover_rate" in out.columns:
                    out["turnover_rate"] = out["turnover_rate"] * 100
                out["pct_chg"] = out["close"].pct_change() * 100
                out["symbol"] = self._to_full_symbol(symbol)
                return out.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
            except Exception as exc:  # noqa: BLE001 - 免费源需容错
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
        logger.warning(f"腾讯行情失败 {symbol} adjust={adjust}: {last_exc}")
        return pd.DataFrame()

    @staticmethod
    def _to_tx_code(symbol: str) -> str:
        """600519.SH -> sh600519。"""
        if symbol[:2].lower() in ("sh", "sz", "bj"):
            return symbol.lower().replace(".", "")
        code, market = symbol.split(".")
        return f"{market.lower()}{code}"

    @staticmethod
    def _to_full_symbol(tx_code: str) -> str:
        """sh600519 -> 600519.SH。"""
        tx_code = tx_code.lower()
        prefix, code = tx_code[:2], tx_code[2:]
        return f"{code}.{prefix.upper()}"
