"""目标持仓生成 —— 融合双策略预测 + LLM 过滤 + 资金分配，输出本地信号文件。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from loguru import logger

from llm.parsers.sentiment import SentimentResult
from shared.schema.config import (
    CapitalConfig,
    EnvSettings,
    Frequency,
    SignalConfig,
    StrategyAllocation,
    TargetWeight,
)
from shared.schema.signal import SignalEnvelope, compute_checksum


def resolve_overlap(
    daily_weights: dict[str, float], weekly_weights: dict[str, float], policy: str
) -> dict[str, float]:
    """多策略重叠标的仲裁。"""
    if policy == "intersection":
        common = set(daily_weights) & set(weekly_weights)
        return {s: (daily_weights[s] + weekly_weights[s]) / 2 for s in common}
    if policy == "union":
        merged = dict(daily_weights)
        for s, w in weekly_weights.items():
            merged[s] = (merged[s] + w) / 2 if s in merged else w
        return merged
    raise ValueError(f"未知重叠策略：{policy}")


def cap_and_redistribute(
    weights: dict[str, float], cap: float, total: float
) -> dict[str, float]:
    """按单票上限做 water-filling，尽可能把总权重做到 total。

    - cap <= 0 或 total <= 0：返回空目标（空仓）
    - 若标的数 × cap 不足 total：全部顶格，返回可达的最大总权重
    """
    positive = {s: max(float(w), 0.0) for s, w in weights.items() if float(w) > 0}
    if not positive or cap <= 0 or total <= 0:
        return {}
    reachable = min(float(total), cap * len(positive))
    active = dict(positive)
    result: dict[str, float] = {}
    remaining = reachable
    while active and remaining > 1e-12:
        active_sum = sum(active.values())
        if active_sum <= 0:
            break
        scaled = {s: w * remaining / active_sum for s, w in active.items()}
        over = {s: w for s, w in scaled.items() if w > cap + 1e-15}
        if not over:
            result.update(scaled)
            remaining = 0.0
            break
        for s in over:
            result[s] = cap
            remaining -= cap
            del active[s]
    return {s: w for s, w in result.items() if w > 1e-12}


def combine_envelopes(
    envelopes: list[SignalEnvelope],
    policy: str,
    total: float,
    cap: float,
) -> dict[str, float]:
    """按配置的 overlap_policy 合并多频率信号，并施加总仓位与单票上限。"""
    maps = [{p.symbol: p.target_weight for p in env.payload} for env in envelopes]
    maps = [m for m in maps if m]
    if not maps:
        return {}
    combined = maps[0]
    for other in maps[1:]:
        combined = resolve_overlap(combined, other, policy)
    return cap_and_redistribute(combined, cap, total)


def generate_signal(
    predictions: dict[str, pd.DataFrame],
    allocation: StrategyAllocation,
    sentiment: dict[str, SentimentResult],
    trade_date: str,
    capital: CapitalConfig | None = None,
) -> list[SignalEnvelope]:
    """生成每个频率的信号文件。

    predictions 键为策略名，值为 index=symbol、columns=score 的 DataFrame。
    """
    by_freq: dict[Frequency, dict[str, float]] = {}
    for strategy in allocation.strategies:
        if not strategy.enabled:
            continue
        df = predictions.get(strategy.name)
        if df is None or df.empty:
            logger.warning(f"策略 {strategy.name} 无预测结果，跳过")
            continue
        # 只保留正分标的：LightGBM 输出可为负，负分归一化会产生负权重被拒绝，
        # 且负分代表模型看空，本就不应进入目标持仓。
        positive = df[df["score"] > 0]
        if positive.empty:
            logger.warning(f"策略 {strategy.name} 无正分标的，跳过（空仓）")
            continue
        top = positive.nlargest(strategy.topk, "score")
        weights = (top["score"] / top["score"].sum() * strategy.capital_weight).to_dict()
        if capital is not None:
            weights = cap_and_redistribute(
                weights, capital.single_stock_max_pct, strategy.capital_weight
            )
        by_freq.setdefault(strategy.frequency, {}).update(weights)

    envelopes: list[SignalEnvelope] = []
    for freq, weights in by_freq.items():
        # LLM 负面过滤
        clean = {
            sym: w for sym, w in weights.items()
            if sym not in sentiment or not sentiment[sym].blocks_buy
        }
        payload = [TargetWeight(symbol=s, target_weight=round(w, 6)) for s, w in clean.items()]
        envelopes.append(
            SignalEnvelope(
                strategy_name="allocation",
                frequency=freq,
                trade_date=trade_date,
                generated_at=datetime.now().isoformat(),
                checksum=compute_checksum(payload),
                payload=payload,
            )
        )
    return envelopes


def write_signals(envelopes: list[SignalEnvelope]) -> list[str]:
    """写入本地目录（.env 的 SIGNAL_DIR，全本地部署）。"""
    inbox = EnvSettings().SIGNAL_DIR
    paths = [env.save(inbox) for env in envelopes]
    for p in paths:
        logger.info(f"信号已写入：{p}")
    return [str(p) for p in paths]
