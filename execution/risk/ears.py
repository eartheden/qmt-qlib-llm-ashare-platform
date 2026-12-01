"""EARS 实盘风控模块 —— 独立于回测框架，事件驱动 + 状态驱动。

四类规则：
U Ubiquitous   T+1 强制
E Event-driven 涨停未开板 / 重大利空 -> 拒绝买入
U Unwanted     单日回撤>3% / 连续下单失败>3次 -> 熔断
S State-driven ST/停牌/流动性不足 -> 排除调仓池
O Optional     LLM 大盘择时 -> 压缩总仓位
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from llm.parsers.sentiment import SentimentResult
from shared.logger import log_risk_block
from shared.schema.config import RiskRulesConfig


class RiskAction(str, Enum):
    ALLOW = "allow"
    BLOCK = "block"
    CIRCUIT_BREAK = "circuit_break"


class MarketState(BaseModel):
    """标的实时状态快照。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    is_st: bool = False
    is_suspended: bool = False
    is_limit_up_locked: bool = False      # 涨停封单未开板
    avg_turnover_20d: float = 0.0
    bought_today: bool = False            # T+1：当日买入不可卖
    daily_pnl_pct: float = 0.0            # 组合当日净值变动
    consecutive_order_failures: int = 0


class RiskVerdict(BaseModel):
    """风控裁决。"""

    model_config = ConfigDict(extra="forbid")

    action: RiskAction
    reason: str
    max_exposure_pct: float = 1.0


class EARSRiskEngine:
    """EARS 规则引擎。所有下单前必须经过 check()。"""

    def __init__(self, rules: RiskRulesConfig, sentiment: dict[str, SentimentResult] | None = None) -> None:
        self.rules = rules
        self.sentiment = sentiment or {}
        self._circuit_broken = False

    def check(self, state: MarketState, intent: str) -> RiskVerdict:
        """intent: 'buy' 或 'sell'。"""
        if self._circuit_broken:
            return RiskVerdict(
                action=RiskAction.CIRCUIT_BREAK, reason="熔断状态未解除，拒绝一切交易"
            )

        # U - Unwanted: 熔断。只看亏损方向：上涨 3% 不是回撤，不能熔断。
        if state.daily_pnl_pct <= -self.rules.daily_drawdown_circuit_breaker:
            self._circuit_broken = True
            log_risk_block("daily_drawdown", pnl=state.daily_pnl_pct, symbol=state.symbol)
            return RiskVerdict(
                action=RiskAction.CIRCUIT_BREAK, reason="单日净值回撤触发熔断"
            )
        if state.consecutive_order_failures >= self.rules.max_consecutive_order_failures:
            self._circuit_broken = True
            log_risk_block("order_failures", count=state.consecutive_order_failures)
            return RiskVerdict(
                action=RiskAction.CIRCUIT_BREAK, reason="连续下单失败达上限，熔断"
            )

        # S - State-driven
        if state.is_st:
            log_risk_block("st_stock", symbol=state.symbol)
            return RiskVerdict(action=RiskAction.BLOCK, reason="ST 标的排除")
        if state.is_suspended:
            log_risk_block("suspended", symbol=state.symbol)
            return RiskVerdict(action=RiskAction.BLOCK, reason="停牌标的排除")
        if state.avg_turnover_20d < self.rules.liquidity_min_avg_turnover:
            log_risk_block("illiquid", symbol=state.symbol, turnover=state.avg_turnover_20d)
            return RiskVerdict(action=RiskAction.BLOCK, reason="流动性不足排除")

        # U - Ubiquitous: T+1
        if intent == "sell" and state.bought_today:
            log_risk_block("t_plus_1", symbol=state.symbol)
            return RiskVerdict(action=RiskAction.BLOCK, reason="T+1：当日买入不可卖出")

        # E - Event-driven
        if intent == "buy":
            if state.is_limit_up_locked and self.rules.block_limit_up_buy:
                log_risk_block("limit_up_locked", symbol=state.symbol)
                return RiskVerdict(action=RiskAction.BLOCK, reason="涨停封板未开板，拒绝买入")
            sn = self.sentiment.get(state.symbol)
            if sn and sn.blocks_buy and self.rules.block_major_negative_news:
                log_risk_block("major_negative", symbol=state.symbol, score=sn.score, event=sn.event_type)
                return RiskVerdict(
                    action=RiskAction.BLOCK, reason=f"重大利空：{sn.event_type.value}"
                )

        exposure = 1.0
        # O - Optional: LLM 大盘择时
        if self.rules.llm_macro_timing_enabled:
            if self._macro_risk_high():
                exposure = self.rules.max_gross_exposure_on_high_risk
                log_risk_block("macro_high_risk", exposure=exposure)

        return RiskVerdict(
            action=RiskAction.ALLOW, reason="风控通过", max_exposure_pct=exposure
        )

    def _macro_risk_high(self) -> bool:
        # 预留：由 LLM 宏观评分模块注入，MVP 恒 False
        return False

    def reset_circuit_breaker(self, manual_confirm: bool = False) -> None:
        """解除熔断。实盘必须人工二次确认。"""
        if not manual_confirm:
            raise PermissionError("熔断解除需要人工二次确认")
        self._circuit_broken = False
