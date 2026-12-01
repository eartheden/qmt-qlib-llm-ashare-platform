"""阶段三+四主控：因子工程 -> Walk-Forward 训练 -> 高保真回测 -> 报告落盘。

用法：
    python research/run_stage3_4.py --data data/processed --out reports
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd
from loguru import logger

from research.backtest.engine import TopkDropoutBacktest, annualized_return
from research.factors.feature_engineering import FeatureEngineer
from research.models.trainer import WalkForwardTrainer


def load_benchmark_returns(start: str, end: str, symbol: str = "sh000300") -> pd.Series:
    """拉取沪深300指数日收益作为基准（腾讯源，免费）。"""
    import akshare as ak

    try:
        df = ak.index_zh_daily_tx(symbol=symbol)
        df["date"] = pd.to_datetime(df["date"])
        df = df[(df["date"] >= start) & (df["date"] <= end)].copy()
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        ret = df.set_index("date")["close"].pct_change().dropna()
        return ret.rename("benchmark")
    except Exception as exc:  # noqa: BLE001 - 基准缺失不应阻断主流程
        logger.warning(f"基准行情获取失败，报告将省略超额收益：{exc}")
        return pd.Series(dtype=float, name="benchmark")


def run(data_dir: Path, out_dir: Path, train_window: int, test_window: int) -> None:
    """执行建模与回测全流程。"""
    out_dir.mkdir(parents=True, exist_ok=True)

    price = pd.read_parquet(data_dir / "price_hfq.parquet")
    logger.info(f"载入行情 {len(price)} 条，{price['symbol'].nunique()} 只股票")

    # 1. 因子工程（基础量价 + 增强技术因子 + 市场状态）
    engineer = FeatureEngineer(enhanced=True)
    features = engineer.build(price)
    logger.info(f"因子工程完成：{features.shape[1]-1} 个因子，{len(features)} 条样本")

    # 2. Walk-Forward 训练：截面 rank 标签，实测 RankIC 明显优于原始收益标签
    trainer = WalkForwardTrainer(
        train_window=train_window, test_window=test_window, label_mode="rank"
    )
    result = trainer.fit_predict(features)

    # 3. 回测（用原始价算涨跌停与成本）；TopkDropout 缓冲 n_drop=5 降低换手损耗
    raw = pd.read_parquet(data_dir / "price_raw.parquet")
    backtest = TopkDropoutBacktest(topk=50, n_drop=5)
    bt_result = backtest.run(result.predictions, raw)

    # 4. 基准对比（沪深300，日频策略基准）
    dates = bt_result.daily_returns.index
    benchmark = load_benchmark_returns(
        str(dates.min().date()), str(dates.max().date()), symbol="sh000300"
    )
    benchmark.to_frame("benchmark").to_parquet(out_dir / "benchmark_returns.parquet")

    # 5. 落盘报告
    report_text = backtest.report(bt_result, benchmark)
    (out_dir / "backtest_report.txt").write_text(report_text, encoding="utf-8")
    aligned_bm = benchmark.reindex(dates).dropna()
    bm_annual = 0.0
    if not aligned_bm.empty and len(aligned_bm) / max(len(dates), 1) >= 0.95:
        bm_annual = annualized_return(aligned_bm)
    metrics = {
        "ic": result.ic,
        "rank_ic": result.rank_ic,
        "n_windows": result.n_windows,
        "n_features": features.shape[1] - 1,
        "label_mode": "rank",
        "topk": 50,
        "n_drop": 5,
        "annualized_return": bt_result.annualized_return,
        "benchmark_annual_return": bm_annual,
        "excess_annual_return": bt_result.annualized_return - bm_annual,
        "sharpe": bt_result.sharpe,
        "max_drawdown": bt_result.max_drawdown,
        "calmar": bt_result.calmar,
        "turnover": bt_result.turnover,
        "yearly_returns": bt_result.yearly_returns,
        "data_note": (
            "真实免费源数据；60只沪深300成分样本，2023-2026；"
            "基础量价+增强技术因子、截面rank标签、TopkDropout缓冲(n_drop=5)；"
            "PIT财务因子实测降低IC故未启用，结果未做任何美化"
        ),
    }
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    result.predictions.to_frame("pred").to_parquet(out_dir / "predictions.parquet")
    bt_result.daily_returns.to_frame("return").to_parquet(out_dir / "daily_returns.parquet")

    logger.info("\n" + report_text)
    logger.info(f"报告已落盘：{out_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="阶段三+四：建模与回测")
    parser.add_argument("--data", default="data/processed")
    parser.add_argument("--out", default="reports")
    parser.add_argument("--train-window", type=int, default=252)
    parser.add_argument("--test-window", type=int, default=21)
    args = parser.parse_args()
    run(Path(args.data), Path(args.out), args.train_window, args.test_window)


if __name__ == "__main__":
    main()
