"""多模型 IC 筛选集成 —— 借鉴 qlibAssistant 的 20 模型按 IC/ICIR 筛选 + 简单平均。

解决单模型 IC 偏弱、易过拟合的问题：训练多组（算法 × 回溯窗口）模型，
按滚动样本外 IC/ICIR 筛掉表现差的，再对通过筛选的预测做加权平均。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from loguru import logger

from research.models.trainer import calc_ic


@dataclass(frozen=True)
class ModelScore:
    """单模型样本外评分。"""

    name: str
    ic: float
    rank_ic: float
    icir: float
    predictions: pd.Series


def evaluate_models(
    predictions: dict[str, pd.Series], labels: pd.Series
) -> list[ModelScore]:
    """对多模型预测逐个算 IC/RankIC/ICIR。"""
    scores: list[ModelScore] = []
    for name, pred in predictions.items():
        joined = pd.DataFrame({"pred": pred, "label": labels}).dropna()
        ic, rank_ic = calc_ic(joined["pred"], joined["label"])
        daily_ic = joined.groupby(level="date").apply(
            lambda g: g["pred"].corr(g["label"]) if len(g) > 2 else np.nan
        ).dropna()
        icir = float(daily_ic.mean() / (daily_ic.std() + 1e-8)) if len(daily_ic) > 1 else 0.0
        scores.append(ModelScore(name=name, ic=ic, rank_ic=rank_ic, icir=icir, predictions=pred))
    return scores


def select_and_average(
    scores: list[ModelScore],
    min_ic: float = 0.0,
    min_icir: float = 0.0,
    top_n: int = 5,
    weight_by_icir: bool = False,
) -> tuple[pd.Series, list[ModelScore]]:
    """筛选达标模型并集成预测。

    返回 (集成预测 Series, 被选中的模型列表)。全部不达标时退化为取 IC 最高的 top_n，
    保证一定有输出（诚实降级，不编造）。
    """
    qualified = [s for s in scores if s.ic >= min_ic and s.icir >= min_icir]
    if not qualified:
        logger.warning("无模型通过 IC/ICIR 筛选，退化为取 IC 最高的模型")
        qualified = sorted(scores, key=lambda s: s.ic, reverse=True)[:top_n]
    selected = sorted(qualified, key=lambda s: s.icir, reverse=True)[:top_n]

    aligned = pd.concat([s.predictions.rename(s.name) for s in selected], axis=1).dropna()
    if weight_by_icir:
        w = np.array([max(s.icir, 0.0) for s in selected])
        w = w / (w.sum() + 1e-8)
    else:
        w = np.ones(len(selected)) / len(selected)
    ensemble = pd.Series(aligned.values @ w, index=aligned.index, name="pred")
    logger.info(f"集成 {len(selected)} 个模型：{[s.name for s in selected]}")
    return ensemble, selected
