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
from research.factors.target_position import (
    combine_envelopes,
    generate_signal,
    write_signals,
)
from scripts.preflight import run_preflight
from shared.schema.config import (
    CapitalConfig,
    EnvSettings,
    StrategyAllocation,
    load_yaml_config,
)
from shared.schema.signal import SignalEnvelope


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


def _positions_from_broker(broker: PaperBroker, trade_date: str) -> list[Position]:
    """把本机持仓转成 Rebalancer 输入；买入当日标记 T+1 不可卖。

    必须用本次运行的 trade_date，而不是账本里最后一笔委托的日期：
    否则隔日重跑会把昨日买入误判为可卖，破坏 T+1。
    """
    return [
        Position(
            symbol=sym,
            volume=pos.volume,
            cost_price=pos.cost_price,
            bought_today=(pos.buy_date == trade_date),
        )
        for sym, pos in broker.positions.items()
    ]


def _weekly_scores(predictions: pd.Series, trade_date: str, lookback: int = 5) -> pd.DataFrame:
    """周频轨：最近 5 个交易日模型分的截面均值，独立于日频单日分数。"""
    dates = sorted(predictions.index.get_level_values("date").unique())
    chosen = [d for d in dates if d <= pd.Timestamp(trade_date)][-lookback:]
    recent = predictions.loc[predictions.index.get_level_values("date").isin(chosen)]
    return recent.groupby(level="symbol").mean().to_frame("score")


def run(data_dir: Path, reports_dir: Path, reset_state: bool, state_dir: Path | None = None) -> int:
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

    # 2. 生成信号：日频用当日截面，周频用近 5 日均值，避免两条轨道完全重复
    alloc = load_yaml_config("configs/strategy/allocation.yaml", StrategyAllocation)
    capital_cfg = load_yaml_config("configs/base.yaml", CapitalConfig)
    last_day = predictions.loc[predictions.index.get_level_values("date") == pd.Timestamp(trade_date)]
    score_df = last_day.to_frame("score").droplevel("date")
    weekly_df = _weekly_scores(predictions, trade_date)
    score_by_strategy = {
        name: (weekly_df if name == "weekly_topk" else score_df)
        for name in (s.name for s in alloc.strategies)
    }
    envelopes = generate_signal(
        predictions=score_by_strategy,
        allocation=alloc,
        sentiment={},  # 无 LLM key 时按既定降级规则不启用舆情过滤
        trade_date=trade_date,
        capital=capital_cfg,
    )
    if not envelopes:
        logger.error("未生成任何信号")
        return 1
    paths = write_signals(envelopes)
    logger.info(f"本地信号已落盘：{paths}")

    # 3. 执行端校验加载（模拟跨角色边界，仍是本机文件）
    env = EnvSettings()
    sync = SignalSync(inbox=env.SIGNAL_DIR)
    loaded_envelopes: list[SignalEnvelope] = []
    for e in envelopes:
        loaded = sync.load_latest(e.strategy_name, trade_date, e.frequency.value)
        if loaded is not None:
            loaded_envelopes.append(loaded)
    if not loaded_envelopes:
        logger.error("信号加载失败或校验未通过")
        return 1
    # 合并日频/周频信号，按配置仲裁并施加总仓位 95% / 单票 5% 上限。
    target_weights = combine_envelopes(
        loaded_envelopes, alloc.overlap_policy,
        capital_cfg.max_position_pct, capital_cfg.single_stock_max_pct,
    )
    if not target_weights:
        logger.error("合并后目标持仓为空，拒绝执行")
        return 1
    logger.info(
        f"合并目标：{len(target_weights)} 只，权重合计 {sum(target_weights.values()):.4f}，"
        f"单票上限 {capital_cfg.single_stock_max_pct:.2%}"
    )

    # 4. 本机撮合器
    state_dir = state_dir or env.PAPER_STATE_DIR
    if reset_state and state_dir.exists():
        shutil.rmtree(state_dir)
    broker = PaperBroker(
        config=TraderConfig(account_id="LOCAL-PAPER", check_orders_before_reconnect=True),
        state_dir=state_dir,
        paper=PaperConfig(capital=capital_cfg.total_capital),
    )
    broker.connect()
    broker.recover_wal(trade_date)
    market, volumes = _market_snapshot(raw, trade_date)
    broker.update_market(market)

    # 5. 调仓计划
    rebalancer = Rebalancer(
        capital=broker.paper.capital,
        max_volume_participation=capital_cfg.max_volume_participation,
        lot_size=broker.paper.lot_size,
    )
    orders = rebalancer.plan(
        target_weights=target_weights,
        positions=_positions_from_broker(broker, trade_date),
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
            strategy="allocation",
            trade_date=trade_date,
            seq=seq,
        )
        broker.submit_order(req)
        theory_rows.append({
            "remark": req.remark,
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
    today = pd.Timestamp.now().strftime("%Y%m%d")
    freshness_note = (
        "信号日期为当日" if trade_date == today
        else f"注意: 信号样本日为 {trade_date}，非今日行情；仅作历史链路复现，不代表实时机会。"
    )
    lines = [
        "=== 本地模拟执行报告 ===",
        f"交易日: {trade_date}",
        f"信号: 日频+周频合并（{alloc.overlap_policy}） | 目标标的 {len(target_weights)} 只 | "
        f"权重合计 {sum(target_weights.values()):.4f}",
        "",
        "--- 对账 ---",
        f"理论指令: {deviation.total_orders} 笔 | 已成交: {deviation.filled_orders} 笔 | "
        f"未成交: {deviation.missing_orders} 笔",
        f"平均价格偏差: {deviation.price_deviation_bps:.1f} bps",
        f"说明: {deviation.details}",
        "",
        "--- 账户 ---",
        f"现金: {snapshot['cash']} | 市值: {snapshot['market_value']} | "
        f"总资产: {snapshot['total_asset']}（初始 {capital_cfg.total_capital:.2f}）",
        f"持仓 {len(snapshot['positions'])} 只 | 订单 {snapshot['n_orders']} 笔 | 成交 {snapshot['n_fills']} 笔",
        "",
        freshness_note,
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
    parser.add_argument("--state-dir", default=None, help="覆盖 .env 的 PAPER_STATE_DIR（用于隔离复现）")
    args = parser.parse_args()
    sys.exit(run(
        Path(args.data), Path(args.reports), args.reset_state,
        Path(args.state_dir) if args.state_dir else None,
    ))


if __name__ == "__main__":
    main()
