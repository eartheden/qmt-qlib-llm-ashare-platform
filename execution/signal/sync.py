"""本机信号加载 —— 执行端轮询本地目录，校验 checksum 后加载（全本地部署）。"""

from __future__ import annotations

from pathlib import Path

from loguru import logger

from shared.schema.signal import SignalEnvelope


class SignalSync:
    """从本地目录加载目标持仓信号（研究端与执行端同机）。"""

    def __init__(self, inbox: Path, poll_interval_seconds: int = 5) -> None:
        self.inbox = inbox
        self.poll_interval = poll_interval_seconds
        self._processed: set[str] = set()

    def load_latest(self, strategy: str, trade_date: str, frequency: str) -> SignalEnvelope | None:
        """查找并返回指定信号；已处理过的跳过（幂等）。"""
        pattern = f"{frequency}_{strategy}_{trade_date}.json"
        matches = sorted(self.inbox.glob(pattern))
        if not matches:
            return None
        path = matches[-1]
        if path.name in self._processed:
            logger.debug(f"信号 {path.name} 已处理，跳过")
            return None
        try:
            envelope = SignalEnvelope.from_json(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            logger.error(f"信号 {path.name} 校验失败，拒绝执行：{exc}")
            return None
        self._processed.add(path.name)
        logger.info(f"加载信号 {path.name}，标的数 {len(envelope.payload)}")
        return envelope
