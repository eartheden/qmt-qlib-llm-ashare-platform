"""本地一键运行 —— 全程本机文件闭环，不依赖券商/网络/网盘/xtquant。

链路：
    预检（本地模式）
      → 读取 Walk-Forward 样本外预测
      → 生成目标持仓信号（带 checksum，写本地 SIGNAL_DIR）
      → SignalSync 校验加载（幂等）
      → Rebalancer 目标权重转指令（先卖后买 / T+1 / 涨跌停 / 流动性）
      → PaperBroker 本机撮合（佣金/印花税/滑点，JSONL 落盘）
      → ConsistencyChecker 理论 vs 实际对账
      → 落盘本地执行报告与账户快照

用法：
    .venv311/bin/python -m scripts.local_run
    .venv311/bin/python -m scripts.local_run --reset-state   # 清空本机模拟账户重跑

注意：这是**本地模拟运行**，用于验证全链路口径与联调，不代表真实成交，
也不可用于实盘。实盘须切换 MiniQMTTrader + 券商 SDK（Windows）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import pandas as pd
from loguru import logger

from execution.signal.sync import SignalSync
from execution.trading.paper_broker import MarketSnapshot, PaperBroker, PaperConfig
from execution.trading.rebalancer import Position, Rebalancer
from execution.trading.reconciliation import ConsistencyChecker
from execution.trading.trader import OrderRequest, OrderSide, TraderConfig
from research.factors.target_position import generate_signal, write_signals
from scripts.preflight import run_preflight
from shared.schema.config import (
    EnvSettings,
    StrategyAllocation,
    load_yaml_config,
)


def _latest_trade_date(predictions: pd.Series) -> str:
    """从预测索引取最新交易日 YYYYMMDD。"""
    latest = pd.Timestamp(predictions.index.get_level_values("date").max())
    return latest.strftime("%Y%m%d")


def _market_snapshot(raw: pd.DataFrame, trade_date: str) -> tuple[MarketSnapshot, dict[str, float]]:
    """从本地原始价表构造当日行情快照。"""
    day = raw[raw["date"].astype(str).str.replace("-", "").str.startswith(trade_date)]
    if day.empty:
        raise ValueError(f"行情文件中无 {trade_date} 的数据，无法撮合")

    prices: dict[str, float] = {}
    pct: dict[str, float] = {}
    volumes: dict[str, float] = {}
    for row in day.itertuples():
        close = float(row.close)
        if close <= 0:
            continue
        prices[row.symbol] = close
        pct[row.symbol] = float(getattr(row, "pct_chg", 0.0) or 0.0)
        volumes[row.symbol] = float(getattr(row, "volume", 0.0) or 0.0)
    return MarketSnapshot(prices=prices, pct_chg=pct), volumes


def _positions_from_broker(broker: PaperBroker) -> list[Position]:
    """把本机持仓转成 Rebalancer 输入；买入当日标记 T+1 不可卖。"""
    trade_date = ""
    for order in broker._orders:
        trade_date = str(order.get("trade_date", ""))
    return [
        Position(
            symbol=sym,
            volume=pos.volume,
            cost_price=pos.cost_price,
            bought_today=(pos.buy_date == trade_date),
        )
        for sym, pos in broker.positions.items()
    ]


def run(data_dir: Path, reports_dir: Path, reset_state: bool) -> int:
    """执行本地全链路，返回进程退出码。"""
    # 1. 本地预检：xtquant/QMT/账号均为可选，不阻断
    report = run_preflight(strict_live=False)
    print(report.render())
    if not report.ready:
        logger.error("本地预检未通过，拒绝运行")
        return 1

    pred_path = reports_dir / "predictions.parquet"
    raw_path = data_dir / "price_raw.parquet"
    for path in (pred_path, raw_path):
        if not path.exists():
            logger.error(f"缺少 {path}，请先运行建模与数据管线")
            return 1

    predictions = pd.read_parquet(pred_path)["pred"]
    raw = pd.read_parquet(raw_path)
    trade_date = _latest_trade_date(predictions)
    logger.info(f"本地运行交易日：{trade_date}（预测 {len(predictions)} 条）")

    # 2. 生成信号：复用研究端真实逻辑，写本地目录
    alloc = load_yaml_config("configs/strategy/allocation.yaml", StrategyAllocation)
    last_day = predictions.loc[predictions.index.get_level_values("date") == pd.Timestamp(trade_date)]
    score_df = last_day.to_frame("score").droplevel("date")
    envelopes = generate_signal(
        predictions={"daily_topk": score_df, "weekly_topk": score_df},
        allocation=alloc,
        sentiment={},  # 无 LLM key 时按既定降级规则不启用舆情过滤
        trade_date=trade_date,
    )
    if not envelopes:
        logger.error("未生成任何信号")
        return 1
    paths = write_signals(envelopes)
    logger.info(f"本地信号已落盘：{paths}")

    # 3. 执行端校验加载（模拟跨角色边界，仍是本机文件）
    env = EnvSettings()
    sync = SignalSync(inbox=env.SIGNAL_DIR)
    envelope = None
    for e in envelopes:
        loaded = sync.load_latest(e.strategy_name, trade_date, e.frequency.value)
        if loaded is not None:
            envelope = loaded
            break
    if envelope is None:
        logger.error("信号加载失败或校验未通过")
        return 1

    # 4. 本机撮合器
    state_dir = Path("data/local_state")
    if reset_state and state_dir.exists():
        shutil.rmtree(state_dir)
    broker = PaperBroker(
        config=TraderConfig(account_id="LOCAL-PAPER", check_orders_before_reconnect=True),
        state_dir=state_dir,
        paper=PaperConfig(capital=1_000_000.0),
    )
    broker.connect()
    market, volumes = _market_snapshot(raw, trade_date)
    broker.update_market(market)

    # 5. 调仓计划
    target_weights = {p.symbol: p.target_weight for p in envelope.payload}
    rebalancer = Rebalancer(
        capital=broker.paper.capital,
        max_volume_participation=0.01,
        lot_size=broker.paper.lot_size,
    )
    orders = rebalancer.plan(
        target_weights=target_weights,
        positions=_positions_from_broker(broker),
        prices=market.prices,
        volumes=volumes,
        st_symbols=market.st_symbols,
        suspended=market.suspended,
    )
    logger.info(f"调仓指令 {len(orders)} 笔（卖 {sum(1 for o in orders if o.side == 'sell')} / "
                f"买 {sum(1 for o in orders if o.side == 'buy')}）")

    # 6. 下单：先卖后买的顺序由 Rebalancer 保证
    theory_rows: list[dict[str, object]] = []
    for seq, order in enumerate(orders, start=1):
        req = OrderRequest(
            symbol=order.symbol,
            side=OrderSide(order.side),
            quantity=order.quantity,
            price=order.reference_price,
            strategy=envelope.strategy_name,
            trade_date=trade_date,
            seq=seq,
        )
        broker.submit_order(req)
        theory_rows.append({
            "symbol": order.symbol, "side": order.side,
            "price": order.reference_price, "volume": order.quantity,
        })

    # 7. 对账
    checker = ConsistencyChecker()
    deviation = checker.check(
        backtest_trades=pd.DataFrame(theory_rows),
        actual_trades=broker.fills_frame(),
        trade_date=trade_date,
    )
    snapshot = broker.account_snapshot()

    # 8. 落盘报告
    reports_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "=== 本地模拟执行报告 ===",
        f"交易日: {trade_date}",
        f"信号: {envelope.strategy_name}/{envelope.frequency.value} | 目标标的 {len(envelope.payload)} 只",
        "",
        "--- 对账 ---",
        f"理论指令: {deviation.total_orders} 笔 | 已成交: {deviation.filled_orders} 笔 | "
        f"未成交: {deviation.missing_orders} 笔",
        f"平均价格偏差: {deviation.price_deviation_bps:.1f} bps",
        f"说明: {deviation.details}",
        "",
        "--- 账户 ---",
        f"现金: {snapshot['cash']} | 市值: {snapshot['market_value']} | "
        f"总资产: {snapshot['total_asset']}（初始 1000000.00）",
        f"持仓 {len(snapshot['positions'])} 只 | 订单 {snapshot['n_orders']} 笔 | 成交 {snapshot['n_fills']} 笔",
        "",
        "注意: 本机模拟撮合，参考价±滑点成交，非真实盘口；不可用于实盘。",
    ]
    text = "\n".join(lines)
    (reports_dir / "local_execution_report.txt").write_text(text, encoding="utf-8")
    (reports_dir / "local_account.json").write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    logger.info("\n" + text)
    logger.info(f"本地执行报告已落盘：{reports_dir}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="本地一键运行（全本机文件闭环）")
    parser.add_argument("--data", default="data/processed")
    parser.add_argument("--reports", default="reports")
    parser.add_argument("--reset-state", action="store_true", help="清空本机模拟账户后重跑")
    args = parser.parse_args()
    sys.exit(run(Path(args.data), Path(args.reports), args.reset_state))


if __name__ == "__main__":
    main()
