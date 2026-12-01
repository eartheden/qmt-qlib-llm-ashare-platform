"""目标持仓信号文件契约 —— 研究端写、执行端读，本机唯一真相源。

关键机制：
1. checksum：payload 的 sha256，防止文件截断/损坏（全本地部署仍保留此校验）。
2. 幂等键：strategy + date + symbol + seq 生成唯一业务流水号，断线重连先查当日委托再决定是否补单。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from shared.schema.config import Frequency, TargetWeight


def compute_checksum(payload: list[TargetWeight]) -> str:
    """对目标权重列表计算稳定 sha256（键排序，与顺序无关）。"""
    # 按 symbol 排序：目标持仓是集合语义，顺序不应影响校验和
    ordered = sorted((p.model_dump() for p in payload), key=lambda d: d["symbol"])
    canonical = json.dumps(ordered, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SignalEnvelope(BaseModel):
    """带校验和的信号信封。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy_name: str
    frequency: Frequency
    trade_date: str = Field(pattern=r"^\d{8}$")
    generated_at: str
    version: str = "1.0"
    checksum: str
    payload: list[TargetWeight]

    @model_validator(mode="after")
    def _verify_checksum(self) -> SignalEnvelope:
        expected = compute_checksum(self.payload)
        if self.checksum != expected:
            raise ValueError(
                f"信号校验和不一致：声明 {self.checksum}，实际 {expected}，可能传输损坏或被篡改"
            )
        return self

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, text: str) -> SignalEnvelope:
        return cls.model_validate_json(text)

    def save(self, directory: Path) -> Path:
        """原子写入：先写临时文件再 rename，避免执行端读到半截文件。"""
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{self.frequency.value}_{self.strategy_name}_{self.trade_date}.json"
        target = directory / filename
        tmp = directory / f".{filename}.tmp"
        tmp.write_text(self.to_json(), encoding="utf-8")
        tmp.replace(target)
        return target


def make_order_remark(strategy: str, trade_date: str, symbol: str, seq: int) -> str:
    """生成写入 order_remark 的唯一业务流水号，作为幂等键。

    QMT 的 order_remark 在断线重连后仍可查询，是防重复下单的锚点。
    """
    return f"{strategy}_{trade_date}_{symbol}_{seq:03d}"


def parse_order_remark(remark: str) -> tuple[str, str, str, int] | None:
    """解析流水号，失败返回 None（说明非本系统委托）。

    用 rsplit 从右切分，因为策略名（如 daily_topk）本身可能含下划线。
    """
    parts = remark.rsplit("_", 3)
    if len(parts) != 4:
        return None
    strategy, date, symbol, seq = parts
    if not (date.isdigit() and len(date) == 8 and seq.isdigit()):
        return None
    return strategy, date, symbol, int(seq)
