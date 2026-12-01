"""同花顺财务指标 + 巨潮真实公告日期 —— 严格 PIT，无未来函数。

为什么换掉 BaoStock：
- BaoStock 服务端在本环境 socket 连上但 login() 永久无响应
- 同花顺 stock_financial_key_indicator_ths 提供 report_date（报告期）+ 24 项核心指标
- 巨潮 stock_zh_a_disclosure_report_cninfo 提供每份财报的**真实公告日期**
- 用公告日期而非报告期做 PIT 对齐，杜绝偷看未来

财报公告日期映射规则（report_name -> 巨潮公告标题关键词）：
    YYYY年报   -> f"{year}年年度报告"（注意跨年：2025年报在2026年公告）
    YYYY一季报 -> f"{year}年第一季度报告"
    YYYY中报   -> f"{year}年半年度报告"
    YYYY三季报 -> f"{year}年第三季度报告"
"""

from __future__ import annotations

import re
import time

import pandas as pd
from loguru import logger

from data.cleaners.pit_aligner import REQUIRED_COLS


class FinancialDataError(ValueError):
    """财务数据缺真实公告日，拒绝入库。"""


class THSFinancialCollector:
    """拉取带真实公告日的财务长表（symbol/ann_date/report_period/field/value）。"""

    def __init__(self, request_interval: float = 0.15, retries: int = 2) -> None:
        self.request_interval = request_interval
        self.retries = retries

    def fetch_financials(
        self, symbols: list[str], start_year: int, end_year: int
    ) -> pd.DataFrame:
        """拉取财务指标长表，ann_date 来自巨潮真实公告日期。

        巨潮查询窗口需向前扩展一年（年报在次年 4 月公告）。
        """
        frames: list[pd.DataFrame] = []
        for symbol in symbols:
            code = symbol.split(".")[0]
            try:
                indicators = self._fetch_with_retry(
                    lambda: self._call_ths(code), f"THS指标 {symbol}"
                )
                notices = self._fetch_with_retry(
                    lambda: self._call_cninfo(code, start_year - 1, end_year + 1),
                    f"巨潮公告 {symbol}",
                )
                if indicators.empty:
                    continue
                frame = self._assemble(symbol, indicators, notices, start_year, end_year)
                if not frame.empty:
                    frames.append(frame)
            except Exception as exc:  # noqa: BLE001 - 免费源容错
                logger.warning(f"财务采集失败 {symbol}: {exc}")
        if not frames:
            return pd.DataFrame(columns=list(REQUIRED_COLS))
        return pd.concat(frames, ignore_index=True)

    def _call_ths(self, code: str) -> pd.DataFrame:
        import akshare as ak

        time.sleep(self.request_interval)
        return ak.stock_financial_key_indicator_ths(symbol=code)

    def _call_cninfo(self, code: str, start_year: int, end_year: int) -> pd.DataFrame:
        import akshare as ak

        time.sleep(self.request_interval)
        return ak.stock_zh_a_disclosure_report_cninfo(
            symbol=code,
            start_date=f"{start_year}0101",
            end_date=f"{end_year}1231",
        )

    def _fetch_with_retry(self, fn, label: str) -> pd.DataFrame:
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                df = fn()
                return df if df is not None else pd.DataFrame()
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < self.retries:
                    time.sleep(0.5 * (attempt + 1))
        logger.warning(f"{label} 失败: {last_exc}")
        return pd.DataFrame()

    @staticmethod
    def _announce_date_map(notices: pd.DataFrame) -> dict[str, str]:
        """从巨潮公告标题提取 {报告期YYYYMMDD: 真实公告日YYYYMMDD}。"""
        if notices.empty or "公告标题" not in notices.columns or "公告时间" not in notices.columns:
            return {}
        out: dict[str, str] = {}
        title_series = notices["公告标题"].astype(str)
        time_series = pd.to_datetime(notices["公告时间"], errors="coerce")
        # 匹配规则：标题同时含 "{year}年" 和报告类型关键词，排除英文/摘要/问询/更正
        patterns = [
            (r"(\d{4})年年度报告$", "1231", "年报"),
            (r"(\d{4})年第一季度报告$", "0331", "一季报"),
            (r"(\d{4})年半年度报告$", "0630", "中报"),
            (r"(\d{4})年第三季度报告$", "0930", "三季报"),
        ]
        for idx, title in title_series.items():
            cleaned = title.strip()
            if re.search(r"英文|摘要|问询|更正|说明|意见|取消|延期", cleaned):
                continue
            for pattern, suffix, _kind in patterns:
                m = re.search(pattern, cleaned)
                if not m:
                    continue
                year = int(m.group(1))
                ann = time_series.loc[idx]
                if pd.isna(ann):
                    continue
                key = f"{year}{suffix}"
                # 同一报告期多条公告取最早公告日（首次披露）
                if key not in out or ann < pd.Timestamp(out[key]):
                    out[key] = ann.strftime("%Y%m%d")
                break
        return out

    @staticmethod
    def _parse_report_name(report_name: str) -> tuple[str, str] | None:
        """'2025三季报' -> ('20250930', '2025')；返回 (报告期, 年份)。"""
        m = re.match(r"^(\d{4})(年报|一季报|中报|三季报)$", str(report_name).strip())
        if not m:
            return None
        year, kind = m.group(1), m.group(2)
        suffix = {"年报": "1231", "一季报": "0331", "中报": "0630", "三季报": "0930"}[kind]
        return f"{year}{suffix}", year

    def _assemble(
        self,
        symbol: str,
        indicators: pd.DataFrame,
        notices: pd.DataFrame,
        start_year: int,
        end_year: int,
    ) -> pd.DataFrame:
        """组装长表：只保留有真实公告日的报告期。"""
        required = {"report_date", "report_name", "metric_name", "value"}
        if not required.issubset(indicators.columns):
            logger.warning(f"{symbol} 财务指标列缺失：{required - set(indicators.columns)}")
            return pd.DataFrame()
        ann_map = self._announce_date_map(notices)
        if not ann_map:
            logger.warning(f"{symbol} 未找到任何真实财报公告日期，跳过")
            return pd.DataFrame()

        rows: list[dict[str, object]] = []
        for _, row in indicators.iterrows():
            parsed = self._parse_report_name(row["report_name"])
            if not parsed:
                continue
            report_period, year = parsed
            if not (start_year <= int(year) <= end_year):
                continue
            ann_date = ann_map.get(report_period)
            if not ann_date:
                continue  # 铁律：找不到真实公告日就丢弃，绝不用报告期替代
            rows.append(
                {
                    "symbol": symbol,
                    "ann_date": ann_date,
                    "report_period": report_period,
                    "field": f"ths_{row['metric_name']}",
                    "value": pd.to_numeric(row["value"], errors="coerce"),
                }
            )
        if not rows:
            return pd.DataFrame(columns=list(REQUIRED_COLS))
        out = pd.DataFrame(rows).dropna(subset=["value"])
        if out.empty:
            return pd.DataFrame(columns=list(REQUIRED_COLS))
        self._enforce_pubdate(out)
        return out

    @staticmethod
    def _enforce_pubdate(df: pd.DataFrame) -> None:
        """铁律校验：财务表无 ann_date 或为空，直接拒绝。"""
        if "ann_date" not in df.columns:
            raise FinancialDataError("财务表无真实公告日期 ann_date，拒绝入库")
        if df["ann_date"].isna().any():
            raise FinancialDataError("财务表存在空公告日期，拒绝入库")
        bad = df[~df["ann_date"].astype(str).str.fullmatch(r"\d{8}")]
        if not bad.empty:
            raise FinancialDataError(f"财务表有 {len(bad)} 条公告日期格式非法，拒绝入库")
