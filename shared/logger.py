"""统一 Loguru 日志：所有下单/撤单/风控拦截/LLM 异常均带完整上下文。"""

from __future__ import annotations

import sys

from loguru import logger

from shared.schema.config import EnvSettings

_settings = EnvSettings()

logger.remove()
logger.add(
    sys.stderr,
    level=_settings.LOG_LEVEL,
    format=(
        "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{module}</cyan>:<cyan>{line}</cyan> | "
        "<level>{message}</level>"
    ),
    enqueue=True,
    backtrace=True,
    diagnose=False,
)
logger.add(
    "logs/trade_{time:YYYY-MM-DD}.log",
    level="INFO",
    rotation="00:00",
    retention="30 days",
    encoding="utf-8",
    enqueue=True,
)


def log_order(action: str, **context: object) -> None:
    """记录下单/撤单，context 必须含流水号、标的、数量、价格。"""
    logger.bind(event="order", action=action, **context).info(
        "订单事件 {action} | {context}", action=action, context=context
    )


def log_risk_block(rule: str, **context: object) -> None:
    """记录风控拦截。"""
    logger.bind(event="risk_block", rule=rule, **context).warning(
        "风控拦截 {rule} | {context}", rule=rule, context=context
    )


def log_llm_error(**context: object) -> None:
    """记录 LLM 调用异常。"""
    logger.bind(event="llm_error", **context).error("LLM 异常 | {context}", context=context)
