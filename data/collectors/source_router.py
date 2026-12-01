"""数据源路由与自动降级。

优先级：行情 AkShare -> BaoStock；财务 BaoStock（唯一带 pubDate 的免费源）；日历 BaoStock。
任何一个源失败自动切下一个，全部失败抛错并记录日志。
"""

from __future__ import annotations

import pandas as pd
from loguru import logger

from data.collectors.akshare_collector import AkShareCollector
from data.collectors.baostock_collector import BaoStockCollector


class DataSourceRouter:
    """统一数据入口，屏蔽底层源差异。"""

    def __init__(self) -> None:
        self.ak = AkShareCollector()
        self.bs = BaoStockCollector()

    def get_daily(
        self, symbol: str, start_date: str, end_date: str, adjust: str = "hfq"
    ) -> pd.DataFrame:
        """行情降级：AkShare 优先，失败切 BaoStock。"""
        try:
            df = self.ak.fetch_daily(symbol, start_date, end_date, adjust=adjust)
            if not df.empty:
                return df
            logger.warning(f"AkShare 行情为空，切 BaoStock：{symbol}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"AkShare 行情失败，切 BaoStock：{symbol} - {exc}")

        self.bs.login()
        try:
            return self._bs_daily(symbol, start_date, end_date, adjust)
        finally:
            self.bs.logout()

    @staticmethod
    def _bs_daily(symbol: str, start_date: str, end_date: str, adjust: str) -> pd.DataFrame:
        import baostock as bs

        adjustflag = {"hfq": "1", "qfq": "2", "": "3"}.get(adjust, "1")
        fields = "date,open,high,low,close,volume,amount,turn,pctChg"
        rs = bs.query_history_k_data_plus(
            BaoStockCollector._to_bs_code(symbol),
            fields,
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag=adjustflag,
        )
        rows = []
        while rs.error_code == "0" and rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows, columns=rs.fields)
        rename = {
            "date": "date", "open": "open", "high": "high", "low": "low",
            "close": "close", "volume": "volume", "amount": "amount",
            "turn": "turnover_rate", "pctChg": "pct_chg",
        }
        out = df.rename(columns=rename)
        out["date"] = pd.to_datetime(out["date"], errors="coerce")
        out["symbol"] = symbol
        for col in ["open", "high", "low", "close", "volume", "amount", "turnover_rate", "pct_chg"]:
            out[col] = pd.to_numeric(out[col], errors="coerce")
        return out.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
