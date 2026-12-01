"""独立 PIT 财务采集脚本（归档用，不阻塞行情/建模主线）。

巨潮公告接口单只约 4s（内部分页），60 只约 4~5 分钟。独立运行便于观察进度与重试。

用法：
    python -m data.fetch_financials --limit 60 --start-year 2023 --end-year 2026
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
from loguru import logger

from data.collectors.ths_financial_collector import THSFinancialCollector


def run(limit: int, start_year: int, end_year: int, out_dir: Path) -> int:
    """采集财务长表并落盘，返回记录数。"""
    import akshare as ak

    df = ak.index_stock_cons_weight_csindex(symbol="000300")
    codes = df["成分券代码"].astype(str).str.zfill(6).tolist()
    codes = [c for c in codes if not c.startswith(("4", "8"))][:limit]
    symbols = [f"{c}.SH" if c.startswith("6") else f"{c}.SZ" for c in codes]
    logger.info(f"财务采集标的 {len(symbols)} 只，年份 {start_year}-{end_year}")

    collector = THSFinancialCollector()
    frames: list[pd.DataFrame] = []
    for i, symbol in enumerate(symbols, 1):
        code = symbol.split(".")[0]
        try:
            indicators = collector._fetch_with_retry(
                lambda: collector._call_ths(code), f"THS {symbol}"
            )
            notices = collector._fetch_with_retry(
                lambda: collector._call_cninfo(code, start_year - 1, end_year + 1),
                f"巨潮 {symbol}",
            )
            frame = collector._assemble(symbol, indicators, notices, start_year, end_year)
            if not frame.empty:
                frames.append(frame)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"财务跳过 {symbol}: {exc}")
        if i % 10 == 0 or i == len(symbols):
            logger.info(f"财务进度 {i}/{len(symbols)}，累计 {sum(len(f) for f in frames)} 条")

    if not frames:
        logger.error("财务数据为空，未落盘")
        return 0
    out = pd.concat(frames, ignore_index=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "financial_pit.parquet"
    out.to_parquet(target, index=False)
    logger.info(f"PIT 财务落盘 {len(out)} 条 -> {target}，公告日 {out['ann_date'].min()}~{out['ann_date'].max()}")
    return len(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="独立 PIT 财务采集")
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--start-year", type=int, default=2023)
    parser.add_argument("--end-year", type=int, default=2026)
    parser.add_argument("--out", default="data/processed")
    args = parser.parse_args()
    run(args.limit, args.start_year, args.end_year, Path(args.out))


if __name__ == "__main__":
    main()
