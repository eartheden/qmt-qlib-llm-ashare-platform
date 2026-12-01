"""分级告警通知器 —— 借鉴 lite-qmt-executor 的 Notifier 接口。

统一 push() 接口，企业微信/飞书/钉钉各自实现；无 webhook 时自动 No-op，不阻断主链路。
密钥走 .env 的 WEBHOOK_URL，禁止硬编码。
"""

from __future__ import annotations

import json
import urllib.request
from enum import Enum
from typing import Protocol

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from shared.schema.config import EnvSettings


class AlertLevel(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class Alert(BaseModel):
    """告警消息。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1)
    content: str
    level: AlertLevel = AlertLevel.INFO


class Notifier(Protocol):
    def push(self, alert: Alert) -> bool:
        """推送告警，返回是否成功。"""
        ...


class NoopNotifier:
    """无 webhook 时的空实现。"""

    def push(self, alert: Alert) -> bool:
        logger.debug(f"无 webhook，跳过告警：{alert.title}")
        return True


class WebhookNotifier:
    """支持企业微信/飞书/钉钉三种 webhook，按 URL 自动识别格式。"""

    def __init__(self, url: str, timeout: float = 5.0) -> None:
        self.url = url
        self.timeout = timeout

    def _payload(self, alert: Alert) -> dict[str, object]:
        prefix = f"[{alert.level.value}] {alert.title}"
        text = f"{prefix}\n{alert.content}"
        if "qyapi.weixin.qq.com" in self.url:
            return {"msgtype": "text", "text": {"content": text}}
        if "oapi.dingtalk.com" in self.url:
            return {"msgtype": "text", "text": {"content": text}}
        if "feishu.cn" in self.url:
            return {"msg_type": "text", "content": {"text": text}}
        return {"text": text}  # 通用兜底

    def push(self, alert: Alert) -> bool:
        """推送告警。用标准库 urllib，避免新增运行时依赖。"""
        data = json.dumps(self._payload(alert)).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    logger.warning(f"告警返回非 200：{resp.status}")
                    return False
            logger.bind(event="notify", level=alert.level.value).info(f"告警已推送：{alert.title}")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.bind(event="notify_error").error(f"告警推送失败：{alert.title} | {exc}")
            return False


def make_notifier() -> Notifier:
    """从 .env 构造通知器；未配置 WEBHOOK_URL 时返回 NoopNotifier。"""
    url = EnvSettings().WEBHOOK_URL.strip()
    return WebhookNotifier(url) if url else NoopNotifier()
