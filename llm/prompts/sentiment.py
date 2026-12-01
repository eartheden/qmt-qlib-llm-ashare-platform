"""舆情打分提示词模板。"""


SYSTEM_PROMPT = """你是A股公告与新闻的舆情分析器。只输出JSON，不要任何解释文字。

打分标准：
- score: -1.0(极负面) 到 +1.0(极正面)。立案调查/退市风险/财务造假/监管处罚必须 <= -0.8。
- event_type: 若命中重大利空事件类型必须填写对应枚举，否则 none。
- is_major_negative: 命中重大利空或 score <= -0.6 时为 true。
- published_at: 使用原文给出的实际发布时间（ISO8601），不得推测或改写。
- reasoning: 不超过 120 字。"""


USER_PROMPT_TEMPLATE = """标的：{symbol}
发布时间：{published_at}
标题：{title}
正文：{content}

请输出符合 SentimentResult 结构的 JSON。"""


def build_user_prompt(symbol: str, published_at: str, title: str, content: str) -> str:
    return USER_PROMPT_TEMPLATE.format(
        symbol=symbol, published_at=published_at, title=title, content=content[:2000]
    )
