"""LLM 舆情/事件结构化输出 —— 强制 Pydantic 校验。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EventType(str, Enum):
    """重大利空事件类型，命中即拒绝买入。"""

    NONE = "none"
    INVESTIGATION = "investigation"       # 立案调查
    DELIST_RISK = "delist_risk"           # 退市风险
    FRAUD = "fraud"                       # 财务造假
    MAJOR_LOSS = "major_loss"             # 重大亏损
    REGULATORY_PENALTY = "regulatory_penalty"  # 监管处罚


class SentimentResult(BaseModel):
    """单条公告/新闻的 LLM 打分结果。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    published_at: str = Field(description="实际发布时间 ISO8601，用于下一交易时段对齐")
    score: float = Field(ge=-1.0, le=1.0, description="舆情得分，-1 极负面 / +1 极正面")
    event_type: EventType = EventType.NONE
    is_major_negative: bool = False
    reasoning: str = Field(default="", max_length=300)

    @field_validator("is_major_negative")
    @classmethod
    def _align_event_flag(cls, v: bool, info: object) -> bool:
        # 由 pipeline 统一根据 event_type 与 score 覆写，此处仅接受 LLM 原始判断
        return v

    @property
    def blocks_buy(self) -> bool:
        """是否应拦截买入。"""
        return self.is_major_negative or self.score <= -0.6


class SentimentBatch(BaseModel):
    """批量输出容器，防止 LLM 返回非数组。"""

    model_config = ConfigDict(extra="forbid")

    results: list[SentimentResult]
