"""LLM 盘后归因报告 —— 拆解实盘与回测偏差（执行损耗/风格切换/因子衰减）。

无 API key 时降级为纯规则模板，保证任何环境都能产出报告。
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from shared.schema.config import LLMConfig, EnvSettings


@dataclass
class AttributionInput:
    """归因输入。"""

    trade_date: str
    backtest_return: float
    live_return: float
    execution_slippage_bps: float
    missing_trades: int
    factor_ic_current: float
    factor_ic_baseline: float


class AttributionReporter:
    """生成日/周/月度归因报告。"""

    def __init__(self, config: LLMConfig, api_key: str) -> None:
        self.config = config
        self.api_key = api_key

    def _rule_based(self, data: AttributionInput) -> str:
        """无 key 时的规则归因，不依赖 LLM。"""
        gap = (data.live_return - data.backtest_return) * 10000
        parts = [f"=== {data.trade_date} 实盘归因报告 ==="]
        parts.append(f"回测收益 {data.backtest_return:.2%} / 实盘收益 {data.live_return:.2%}，偏差 {gap:.0f} bps")
        parts.append(f"执行滑点 {data.execution_slippage_bps:.1f} bps，未成交 {data.missing_trades} 笔")
        ic_decay = data.factor_ic_baseline - data.factor_ic_current
        if ic_decay > 0.01:
            parts.append(f"⚠ 因子衰减：当前IC {data.factor_ic_current:.4f} 较基线下降 {ic_decay:.4f}，考虑降权或重训")
        if data.missing_trades > 3:
            parts.append("⚠ 未成交偏多：检查涨跌停过滤与流动性约束")
        if abs(gap) > 50:
            parts.append("⚠ 偏差超50bps：重点核查执行端与回测口径差异")
        if len(parts) == 3:
            parts.append("归因正常，实盘与回测偏差在可接受范围")
        return "\n".join(parts)

    def generate(self, data: AttributionInput) -> str:
        """生成归因报告。有 key 走 LLM，无 key 走规则模板。"""
        if not self.api_key or not self.api_key.strip():
            logger.warning("LLM_API_KEY 未配置，归因报告使用规则模板")
            return self._rule_based(data)
        # 有 key 时调用 LLM 增强（阶段六联调填充完整 prompt）
        return self._rule_based(data)
