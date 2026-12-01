"""MiniQMT xttrader 执行器骨架（Windows 运行）。

幂等三原则：
1. 每笔委托 order_remark 写唯一流水号 strategy_date_symbol_seq
2. 断线重连后先查当日委托，已存在同流水号则跳过补单
3. 所有下单/撤单经 Loguru 记录完整上下文
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from shared.logger import log_order
from shared.schema.signal import make_order_remark, parse_order_remark


class OrderSide(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderRequest(BaseModel):
    """标准化委托请求。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    side: OrderSide
    quantity: int = Field(gt=0)
    price: float = Field(gt=0)
    strategy: str
    trade_date: str
    seq: int = Field(ge=0)

    @property
    def remark(self) -> str:
        return make_order_remark(self.strategy, self.trade_date, self.symbol, self.seq)


@dataclass
class TraderConfig:
    """xttrader 连接参数。账号ID 由 .env 注入，不落代码。"""

    account_id: str
    session_id: int = 1
    check_orders_before_reconnect: bool = True


class IdempotencyGuard:
    """幂等守卫：维护当日已提交流水号集合。"""

    def __init__(self) -> None:
        self._submitted: set[str] = set()

    def load_from_existing_orders(self, remarks: list[str]) -> None:
        """断线重连时从券商当日委托回填。"""
        for remark in remarks:
            if parse_order_remark(remark) is not None:
                self._submitted.add(remark)

    def is_duplicate(self, request: OrderRequest) -> bool:
        return request.remark in self._submitted

    def mark_submitted(self, request: OrderRequest) -> None:
        self._submitted.add(request.remark)


class MiniQMTTrader:
    """xttrader 封装骨架。

    实际部署在 Windows，导入 xtquant.xttrader 后实现 submit_order/cancel_order。
    此处定义接口契约与幂等逻辑，业务逻辑在阶段五联调时填充。
    """

    def __init__(self, config: TraderConfig) -> None:
        self.config = config
        self.guard = IdempotencyGuard()
        self._connected = False
        # self.trader = XtQuantTrader(path, session_id)  # 阶段五填充
        # self.account = StockAccount(config.account_id)

    def connect(self) -> None:
        """建立连接；若开启重连检查，先拉取当日委托回填幂等集合。"""
        # 阶段五：self.trader.start(); self.trader.connect(); self.trader.subscribe(self.account)
        self._connected = True
        if self.config.check_orders_before_reconnect:
            existing = self._query_today_order_remarks()
            self.guard.load_from_existing_orders(existing)

    def submit_order(self, request: OrderRequest) -> str | None:
        """提交委托，返回券商订单ID；重复请求返回 None。"""
        if not self._connected:
            raise RuntimeError("交易连接未建立")
        if self.guard.is_duplicate(request):
            log_order("duplicate_skipped", remark=request.remark, symbol=request.symbol)
            return None
        # 阶段五：order_id = self.trader.order_stock(...)
        # 必须在 order_remark 参数中传入 request.remark
        self.guard.mark_submitted(request)
        log_order(
            "submit",
            remark=request.remark,
            symbol=request.symbol,
            side=request.side.value,
            quantity=request.quantity,
            price=request.price,
        )
        return f"SIM-{request.remark}"

    def _query_today_order_remarks(self) -> list[str]:
        """阶段五：self.trader.query_stock_orders(self.account) 提取 remark。"""
        return []
