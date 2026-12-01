"""XtQuantTraderCallback 异步回调骨架 —— 委托/成交/撤单/断线全覆盖。"""

from __future__ import annotations

from abc import ABC, abstractmethod

from loguru import logger

from shared.logger import log_order


class TradeCallback(ABC):
    """回调接口。xtquant 的 XtQuantTraderCallback 需继承此类并注册。"""

    @abstractmethod
    def on_disconnected(self) -> None:
        """断线通知：触发告警，停止新开仓。"""

    @abstractmethod
    def on_order_status(self, order_id: int, status: int, remark: str) -> None:
        """委托回报。"""

    @abstractmethod
    def on_stock_trade(self, order_id: int, symbol: str, traded_volume: int, price: float) -> None:
        """成交回报。"""

    @abstractmethod
    def on_cancel_error(self, order_id: int, error_id: int, error_msg: str) -> None:
        """撤单/废单回调。"""


class LoggingTradeCallback(TradeCallback):
    """MVP 日志版回调，联调阶段接入 Webhook 告警。"""

    def on_disconnected(self) -> None:
        logger.error("MiniQMT 连接断开，暂停新开仓并触发告警")

    def on_order_status(self, order_id: int, status: int, remark: str) -> None:
        log_order("status", order_id=order_id, status=status, remark=remark)

    def on_stock_trade(self, order_id: int, symbol: str, traded_volume: int, price: float) -> None:
        log_order("filled", order_id=order_id, symbol=symbol, volume=traded_volume, price=price)

    def on_cancel_error(self, order_id: int, error_id: int, error_msg: str) -> None:
        log_order("cancel_error", order_id=order_id, error_id=error_id, message=error_msg)
