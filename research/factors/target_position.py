"""目标持仓生成 —— 融合双策略预测 + LLM 过滤 + 资金分配，输出本地信号文件。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
from loguru import logger

from llm.parsers.sentiment import SentimentResult
from shared.schema.config import (
    Frequency,
    SignalConfig,
    StrategyAllocation,
    TargetWeight,
)
from shared.schema.signal import SignalEnvelope, compute_checksum
from shared.schema.config import EnvSettings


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


def generate_signal(
    predictions: dict[str, pd.DataFrame],
    allocation: StrategyAllocation,
    sentiment: dict[str, SentimentResult],
    trade_date: str,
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
