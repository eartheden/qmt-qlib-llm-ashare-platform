"""阶段二数据管线主控：采集 -> 清洗 -> 校验 -> 落盘。

用法：
    python -m data.pipeline --universe hs300 --start 20230101 --end 20261128 --limit 60 --out data/processed

数据源决策（2026-11-30 实测后确定）：
- 行情：腾讯源 stock_zh_a_hist_tx（免费/不限流/双复权），东财限流、BaoStock 卡死已弃用
- 财务：同花顺指标 + 巨潮真实公告日期（严格 PIT），BaoStock 财务接口不可用
- 交易日历：从行情数据日期推导，不依赖额外接口
- 双价落库：后复权算收益，不复权算涨跌停/委托价
- 质量校验不通过则标记，绝不静默产出脏数据
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
from loguru import logger

from data.collectors.akshare_collector import AkShareCollector
from data.collectors.tencent_collector import TencentCollector
from data.collectors.ths_financial_collector import THSFinancialCollector
from data.quality.validator import DataValidator


def get_universe(kind: str, limit: int) -> list[str]:
    """获取标的池代码（6位）。"""
    import akshare as ak

    if kind == "hs300":
        df = ak.index_stock_cons_weight_csindex(symbol="000300")
        codes = df["成分券代码"].astype(str).str.zfill(6).tolist()
    elif kind == "all_a":
        df = AkShareCollector().fetch_all_symbols()
        codes = [s.split(".")[0] for s in df["symbol"].tolist()]
    else:
        raise ValueError(f"未知 universe：{kind}")
    codes = [c for c in codes if not c.startswith(("4", "8"))]
    return codes[:limit] if limit > 0 else codes


def fetch_prices(
    symbols: list[str], start_date: str, end_date: str
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """批量拉后复权与不复权行情。"""
    collector = TencentCollector()
    hfq_frames: list[pd.DataFrame] = []
    raw_frames: list[pd.DataFrame] = []
    total = len(symbols)
    for i, symbol in enumerate(symbols, 1):
        tx_code = TencentCollector._to_tx_code(symbol)
        hfq = collector.fetch_daily(tx_code, start_date, end_date, adjust="hfq")
        raw = collector.fetch_daily(tx_code, start_date, end_date, adjust="")
        if not hfq.empty:
            hfq_frames.append(hfq)
        if not raw.empty:
            raw_frames.append(raw)
        if i % 20 == 0 or i == total:
            logger.info(f"行情进度 {i}/{total}，累计后复权 {sum(len(f) for f in hfq_frames)} 条")
    return (
        pd.concat(hfq_frames, ignore_index=True) if hfq_frames else pd.DataFrame(),
        pd.concat(raw_frames, ignore_index=True) if raw_frames else pd.DataFrame(),
    )


def run(
    universe: str, start: str, end: str, limit: int, out_dir: Path, with_financials: bool = True
) -> int:
    """执行完整管线，返回处理股票数（负数表示质量校验未过）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    codes = get_universe(universe, limit)
    logger.info(f"标的池 {universe}，共 {len(codes)} 只")
    symbols = [AkShareCollector._to_full_symbol(c) for c in codes]

    hfq, raw = fetch_prices(symbols, start, end)
    if hfq.empty:
        logger.error("行情数据为空，终止")
        return 0
    logger.info(f"行情拉取完成：后复权 {len(hfq)} 条，不复权 {len(raw)} 条")

    validator = DataValidator()
    report_hfq = validator.validate(hfq, "hfq_price")
    report_raw = validator.validate(raw, "raw_price")
    logger.info("\n" + report_hfq.summary() + "\n" + report_raw.summary())

    hfq.to_parquet(out_dir / "price_hfq.parquet", index=False)
    raw.to_parquet(out_dir / "price_raw.parquet", index=False)
    calendar = sorted(hfq["date"].dropna().unique())
    pd.DataFrame({"trade_date": pd.to_datetime(calendar).strftime("%Y%m%d")}).to_parquet(
        out_dir / "calendar.parquet", index=False
    )
    logger.info(f"交易日历落盘：{len(calendar)} 天（从行情日期推导）")

    if with_financials:
        collector = THSFinancialCollector()
        fin = collector.fetch_financials(symbols, int(start[:4]), int(end[:4]))
        if not fin.empty:
            fin.to_parquet(out_dir / "financial_pit.parquet", index=False)
            logger.info(f"PIT 财务落盘：{len(fin)} 条，公告日范围 {fin['ann_date'].min()}~{fin['ann_date'].max()}")
        else:
            logger.warning("PIT 财务为空，本轮仅用行情因子")

    if not report_hfq.passed or not report_raw.passed:
        logger.error("质量校验未通过，数据已落盘但禁止进入建模阶段")
        return -len(codes)
    return len(codes)


def main() -> None:
    parser = argparse.ArgumentParser(description="阶段二数据管线")
    parser.add_argument("--universe", choices=["hs300", "all_a"], default="hs300")
    parser.add_argument("--start", default="20230101")
    parser.add_argument("--end", default="20261128")
    parser.add_argument("--limit", type=int, default=300)
    parser.add_argument("--out", default="data/processed")
    parser.add_argument("--no-financials", action="store_true", help="跳过财务采集")
    args = parser.parse_args()

    count = run(
        args.universe, args.start, args.end, args.limit, Path(args.out),
        with_financials=not args.no_financials,
    )
    logger.info(f"管线完成，处理股票数：{abs(count)}，质量校验{'通过' if count >= 0 else '未通过'}")


if __name__ == "__main__":
    main()
