"""LLM 另类数据流水线 —— 异步抓取 + 打分 + 按实际发布时间对齐。

铁律：严禁用盘后新闻预测当日收盘。所有舆情分必须对齐到「发布时间之后的下一个可交易时段」。
"""

from __future__ import annotations

from datetime import datetime

from loguru import logger

from llm.parsers.sentiment import SentimentResult, SentimentBatch
from llm.prompts.sentiment import build_user_prompt, SYSTEM_PROMPT
from shared.logger import log_llm_error
from shared.schema.config import LLMConfig


def align_to_next_trading_slot(published_at: datetime, trade_dates: list[str]) -> str:
    """将发布时间对齐到下一个可交易日的 YYYYMMDD。

    盘后（>15:00）发布的消息只能影响下一交易日，绝不能回看当日。
    """
    pub_date = published_at.strftime("%Y%m%d")
    for date in sorted(trade_dates):
        if date > pub_date:
            return date
        if date == pub_date and published_at.hour < 9:
            return date  # 开盘前消息可影响当日
    return ""  # 无后续交易日，丢弃


class SentimentPipeline:
    """批量舆情打分。"""

    def __init__(self, config: LLMConfig, api_key: str) -> None:
        self.config = config
        self.api_key = api_key  # 来自 .env，禁止硬编码

    @property
    def enabled(self) -> bool:
        """是否有 API key。无 key 时自动降级，不影响主链路。"""
        return bool(self.api_key and self.api_key.strip())

    def score(self, results_raw: list[dict[str, object]]) -> list[SentimentResult]:
        """用 OpenAI 兼容接口批量打分，返回经 Pydantic 校验的结果。

        无 API key 时降级：返回空列表并记录提示，LLM 负面过滤自动失效但不阻断交易链路。
        """
        if not self.enabled:
            logger.warning("LLM_API_KEY 未配置，舆情过滤已降级为关闭（不影响主链路）")
            return []
        from openai import OpenAI

        client = OpenAI(
            base_url=self.config.base_url, api_key=self.api_key, timeout=self.config.timeout_seconds
        )
        outputs: list[SentimentResult] = []
        for item in results_raw:
            prompt = build_user_prompt(
                symbol=str(item.get("symbol", "")),
                published_at=str(item.get("published_at", "")),
                title=str(item.get("title", "")),
                content=str(item.get("content", "")),
            )
            try:
                response = client.chat.completions.create(
                    model=self.config.model,
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens,
                    response_format={"type": "json_object"},
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                )
                content = response.choices[0].message.content or "{}"
                # 单条返回解包为 results 列表以复用校验
                parsed = SentimentBatch.model_validate({"results": [__import__("json").loads(content)]})
                outputs.extend(parsed.results)
            except Exception as exc:  # noqa: BLE001
                log_llm_error(symbol=item.get("symbol"), error=str(exc))
                logger.warning(f"舆情打分失败，标的 {item.get('symbol')} 本次跳过")
        return outputs
