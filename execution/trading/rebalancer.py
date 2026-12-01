"""Rebalancer —— 目标持仓转交易指令。

规则：先卖后买；结合盘口控制滑点；控制单票成交量占比；T+1 当日买入不可卖。
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from shared.logger import log_risk_block


class RebalanceOrder(BaseModel):
    """拆单结果。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    side: str  # buy / sell
    quantity: int = Field(gt=0)
    reference_price: float = Field(gt=0)
    reason: str


@dataclass
class Position:
    symbol: str
    volume: int
    cost_price: float
    bought_today: bool = False


class Rebalancer:
    """对比目标权重与实际持仓，生成买卖指令。"""

    def __init__(
        self,
        capital: float,
        max_volume_participation: float = 0.01,
        lot_size: int = 100,
    ) -> None:
        self.capital = capital
        self.max_volume_participation = max_volume_participation
        self.lot_size = lot_size

    def plan(
        self,
        target_weights: dict[str, float],
        positions: list[Position],
        prices: dict[str, float],
        volumes: dict[str, float],
        st_symbols: set[str] | None = None,
        suspended: set[str] | None = None,
    ) -> list[RebalanceOrder]:
        """生成调仓指令，先卖后买。"""
        st_symbols = st_symbols or set()
        suspended = suspended or set()
        current = {p.symbol: p for p in positions}

        sells: list[RebalanceOrder] = []
        buys: list[RebalanceOrder] = []

        # 1. 先卖：不在目标池 / ST / 停牌 / 当日买入不可卖
        for symbol, pos in current.items():
            if pos.bought_today:
                log_risk_block("t_plus_1_sell", symbol=symbol, volume=pos.volume)
                continue
            if symbol in st_symbols or symbol in suspended:
                log_risk_block("state_block_sell", symbol=symbol)
                continue
            if symbol not in target_weights or prices.get(symbol, 0) <= 0:
                sells.append(
                    RebalanceOrder(
                        symbol=symbol, side="sell", quantity=pos.volume,
                        reference_price=prices.get(symbol, 0.01), reason="not_in_target",
                    )
                )

        # 2. 后买：目标池新增或加仓
        for symbol, weight in target_weights.items():
            if symbol in st_symbols or symbol in suspended:
                log_risk_block("state_block_buy", symbol=symbol)
                continue
            price = prices.get(symbol, 0)
            if price <= 0:
                continue
            target_value = self.capital * weight
            target_qty = int(target_value / price / self.lot_size) * self.lot_size
            held_qty = current[symbol].volume if symbol in current else 0
            diff = target_qty - held_qty
            if diff <= 0:
                continue
            # 成交量占比限制
            max_qty = int(volumes.get(symbol, 0) * self.max_volume_participation)
            if max_qty > 0:
                diff = min(diff, max_qty // self.lot_size * self.lot_size)
            if diff > 0:
                buys.append(
                    RebalanceOrder(
                        symbol=symbol, side="buy", quantity=diff,
                        reference_price=price, reason="target_weight",
                    )
                )

        return sells + buys
