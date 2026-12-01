"""BaoStock 采集器 —— 免费、无需密钥，提供带 pubDate 的 PIT 财务。

为什么财务必须走 BaoStock：
- query_profit_data / query_growth_data 等原生返回 pubDate（实际公告日）与 statDate（报告期）
- PIT 对齐只能用 pubDate，用 statDate 会偷看未来 2~4 个月（真实泄漏可达 46% 交易日）

取数时点提示：BaoStock 财务数据自公告次日 1:30 入库，日K 17:30、复权因子 18:00。
盘后 ETL 应在 18:00 之后执行，避免拿到半成品。
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from loguru import logger

from data.cleaners.pit_aligner import REQUIRED_COLS
from shared.logger import log_llm_error


class PITDataError(ValueError):
    """财务数据缺公告日，拒绝入库。"""


class BaoStockCollector:
    """BaoStock .login() 后使用，结束调用 logout()。"""

    def __init__(self) -> None:
        self._logged_in = False

    def login(self) -> None:
        import baostock as bs

        result = bs.login()
        if result.error_code != "0":
            raise ConnectionError(f"BaoStock 登录失败：{result.error_msg}")
        self._logged_in = True

    def logout(self) -> None:
        if self._logged_in:
            import baostock as bs

            bs.logout()
            self._logged_in = False

    def fetch_financials(
        self, symbols: list[str], start_year: int, end_year: int
    ) -> pd.DataFrame:
        """拉取长表财务数据，index 含 pubDate 作为 ann_date。

        覆盖盈利能力/成长能力/偿债能力/现金流量四类，字段自动加前缀避免同名冲突。
        """
        if not self._logged_in:
            raise RuntimeError("请先调用 login()")
        import baostock as bs

        frames: list[pd.DataFrame] = []
        for symbol in symbols:
            bs_code = self._to_bs_code(symbol)
            for year in range(start_year, end_year + 1):
                for quarter in range(1, 5):
                    for prefix, query_fn in (
                        ("profit", bs.query_profit_data),
                        ("growth", bs.query_growth_data),
                        ("balance", bs.query_balance_data),
                        ("cash", bs.query_cash_flow_data),
                    ):
                        rs = query_fn(code=bs_code, year=year, quarter=quarter)
                        if rs.error_code != "0":
                            logger.warning(f"BaoStock 查询失败 {symbol} {year}Q{quarter} {prefix}: {rs.error_msg}")
                            continue
                        rows = []
                        while rs.next():
                            rows.append(rs.get_row_data())
                        if not rows:
                            continue
                        df = pd.DataFrame(rows, columns=rs.fields)
                        frames.append(self._normalize_financial(df, symbol, prefix))

        if not frames:
            return pd.DataFrame(columns=list(REQUIRED_COLS))
        combined = pd.concat(frames, ignore_index=True)
        self._enforce_pubdate(combined)
        return combined

    @staticmethod
    def _normalize_financial(df: pd.DataFrame, symbol: str, prefix: str) -> pd.DataFrame:
        """统一公告日列名并给财务字段加前缀。"""
        if "pubDate" not in df.columns:
            raise PITDataError(f"{symbol}/{prefix} 财务数据缺少 pubDate，拒绝入库")
        out = df.rename(columns={"pubDate": "ann_date", "statDate": "report_period"})
        out["ann_date"] = pd.to_datetime(out["ann_date"], errors="coerce").dt.strftime("%Y%m%d")
        out["report_period"] = pd.to_datetime(out["report_period"], errors="coerce").dt.strftime("%Y%m%d")
        out["symbol"] = symbol
        out = out.drop(columns=["code"], errors="ignore")
        # 长表化：field/value
        id_cols = ["symbol", "ann_date", "report_period"]
        value_cols = [c for c in out.columns if c not in id_cols]
        long = out.melt(id_vars=id_cols, value_vars=value_cols, var_name="field", value_name="value")
        long["field"] = f"{prefix}_" + long["field"].astype(str)
        return long.dropna(subset=["ann_date", "value"])

    @staticmethod
    def _enforce_pubdate(df: pd.DataFrame) -> None:
        """铁律校验：财务表无 pubDate/ann_date 直接拒绝。"""
        if "ann_date" not in df.columns:
            raise PITDataError("财务表无 pubDate 映射的 ann_date 列，拒绝入库")
        if df["ann_date"].isna().any():
            bad = int(df["ann_date"].isna().sum())
            raise PITDataError(f"财务表有 {bad} 条公告日为空，拒绝入库")

    def fetch_trade_calendar(self, start_date: str, end_date: str) -> list[str]:
        """取交易日历（YYYYMMDD）。"""
        import baostock as bs

        rs = bs.query_trade_dates(start_date=start_date, end_date=end_date)
        dates: list[str] = []
        while rs.error_code == "0" and rs.next():
            row = rs.get_row_data()
            if row[1] == "1":  # is_trading_day
                dates.append(row[0].replace("-", ""))
        return dates

    @staticmethod
    def _to_bs_code(symbol: str) -> str:
        """600000.SH -> sh.600000。"""
        code, market = symbol.split(".")
        return f"{market.lower()}.{code}"
