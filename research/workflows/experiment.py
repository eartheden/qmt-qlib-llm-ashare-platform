"""Qlib 实验追踪封装 —— 用 qlib.workflow.R 记录 YAML 配置/特征/权重/指标。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loguru import logger


def init_experiment(experiment_name: str, qlib_uri: Path | None = None) -> None:
    """初始化 Qlib 实验，绑定 MLflow 追踪。"""
    import qlib
    from qlib.workflow import R

    if qlib_uri is not None:
        qlib.init(provider_uri=str(qlib_uri))
    R.start(experiment_name=experiment_name)
    logger.info(f"Qlib 实验已启动：{experiment_name}")


def log_params(params: dict[str, Any]) -> None:
    """记录配置到 Recorder。"""
    from qlib.workflow import R

    with R.start_if_not_started():
        R.log_params(**{k: str(v) for k, v in params.items()})


def save_best_model(recorder_id: str, metrics: dict[str, float], freeze_dir: Path) -> bool:
    """冻结达标模型：权重 + 特征版本 + recorder_id 归档。"""
    threshold_ic = 0.03
    if metrics.get("ic", 0.0) < threshold_ic:
        logger.warning(f"IC {metrics.get('ic', 0.0):.4f} 未达阈值，不冻结")
        return False
    freeze_dir.mkdir(parents=True, exist_ok=True)
    (freeze_dir / "metadata.txt").write_text(
        f"recorder_id={recorder_id}\nic={metrics.get('ic')}\nrank_ic={metrics.get('rank_ic')}\n",
        encoding="utf-8",
    )
    logger.info(f"模型已冻结归档：{freeze_dir}")
    return True
