"""WAL 灾备日志 —— 借鉴 lite-qmt-executor 的崩溃自愈机制。

设计要点：
- 每笔委托在提交「之前」以 JSONL 追加落盘（含幂等流水号），fsync 保证断电可恢复。
- 进程重启后 load(trade_date) 重建当日委托状态，撤销未成交挂单，防止重复买入/超买。
- 只依赖标准库 + Pydantic，不 import xtquant，便于离线单测。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Callable

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from shared.schema.signal import parse_order_remark


class WALAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    CANCEL = "CANCEL"


class WALStatus(str, Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class WALRecord(BaseModel):
    """单条委托 WAL 记录。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ts: str = Field(description="ISO8601 时间戳")
    trade_date: str = Field(pattern=r"^\d{8}$")
    remark: str = Field(description="幂等流水号 strategy_date_symbol_seq")
    symbol: str
    action: WALAction
    quantity: int = Field(gt=0)
    price: float | None = None
    status: WALStatus = WALStatus.PENDING


class RecoveryReport(BaseModel):
    """恢复报告（恢复过程中累加计数，故非 frozen）。"""

    model_config = ConfigDict(extra="forbid")

    scanned: int = 0
    filled: int = 0
    cancelled: int = 0
    cancel_failed: int = 0
    stale_files_purged: int = 0


class WALStore:
    """按交易日分文件的 WAL 存储。

    cancel_fn(remark) -> bool：向券商撤单，成功返回 True。
    query_filled_fn(remarks) -> set[str]：查询已成交的流水号集合。
    """

    def __init__(self, wal_dir: Path, retention_days: int = 7) -> None:
        self.wal_dir = wal_dir
        self.retention_days = retention_days
        self.wal_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, trade_date: str) -> Path:
        return self.wal_dir / f"orders_{trade_date}.jsonl"

    def append(self, record: WALRecord) -> None:
        """落盘一条委托记录。必须先写 WAL 再向券商下单。"""
        path = self._path(record.trade_date)
        line = record.model_dump_json()
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            import os

            os.fsync(f.fileno())
        logger.bind(event="wal", remark=record.remark).debug(
            "WAL 追加 {action} {symbol} x{qty} -> {status}",
            action=record.action.value,
            symbol=record.symbol,
            qty=record.quantity,
            status=record.status.value,
        )

    def load(self, trade_date: str) -> list[WALRecord]:
        """读取当日 WAL；损坏行跳过并告警，不中断恢复。"""
        path = self._path(trade_date)
        if not path.exists():
            return []
        records: list[WALRecord] = []
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                rec = WALRecord.model_validate_json(line)
                if parse_order_remark(rec.remark) is None:
                    logger.warning(f"WAL {path.name}:{lineno} 流水号格式非法，跳过：{rec.remark}")
                    continue
                records.append(rec)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"WAL {path.name}:{lineno} 解析失败，跳过：{exc}")
        return records

    def recover(
        self,
        trade_date: str,
        cancel_fn: Callable[[str], bool],
        query_filled_fn: Callable[[list[str]], set[str]],
    ) -> RecoveryReport:
        """崩溃恢复：已成交的标记 filled，未成交的撤单，防重复下单。"""
        records = self.load(trade_date)
        pending = [r for r in records if r.status in (WALStatus.PENDING, WALStatus.SUBMITTED)]
        filled = query_filled_fn([r.remark for r in pending])
        report = RecoveryReport(scanned=len(records), filled=len(filled))

        for rec in pending:
            if rec.remark in filled:
                self.append(
                    WALRecord(
                        ts=self._now(), trade_date=trade_date, remark=rec.remark,
                        symbol=rec.symbol, action=rec.action, quantity=rec.quantity,
                        price=rec.price, status=WALStatus.FILLED,
                    )
                )
                continue
            ok = cancel_fn(rec.remark)
            if ok:
                report.cancelled += 1
                status = WALStatus.CANCELLED
            else:
                report.cancel_failed += 1
                status = WALStatus.REJECTED
            self.append(
                WALRecord(
                    ts=self._now(), trade_date=trade_date, remark=rec.remark,
                    symbol=rec.symbol, action=rec.action, quantity=rec.quantity,
                    price=rec.price, status=status,
                )
            )

        report.stale_files_purged = self.purge_stale()
        logger.bind(event="wal_recovery").info("WAL 恢复完成 | {report}", report=report.model_dump())
        return report

    def purge_stale(self) -> int:
        """清理超过 retention_days 的旧 WAL，返回清理数量。"""
        cutoff = datetime.now() - timedelta(days=self.retention_days)
        purged = 0
        for path in self.wal_dir.glob("orders_*.jsonl"):
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
            if mtime < cutoff:
                path.unlink()
                purged += 1
        return purged

    @staticmethod
    def _now() -> str:
        return datetime.now().isoformat(timespec="seconds")
