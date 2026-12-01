"""Qlib .bin 转换与增量更新调度封装。

研究端执行：全量 dump_bin.py 初始化，盘后 dump_update 增量。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from loguru import logger

from shared.schema.config import EnvSettings


class QlibDumper:
    """封装 Qlib 官方 dump_bin / dump_update 脚本。"""

    def __init__(self, qlib_root: Path | None = None, script_path: Path | None = None) -> None:
        settings = EnvSettings()
        self.qlib_root = qlib_root or settings.QLIB_DATA_DIR
        # 指向 qlib 安装包内的 scripts/dump_bin.py
        self.script_path = script_path or Path("scripts/dump_bin.py")

    def dump_full(self, csv_dir: Path, target_dir: Path) -> None:
        """全量转换：清洗后的 CSV -> Qlib .bin。"""
        if not csv_dir.exists():
            raise FileNotFoundError(f"CSV 源目录不存在：{csv_dir}")
        cmd = [
            "python",
            str(self.script_path),
            "dump",
            "--data_path", str(csv_dir),
            "--target_path", str(target_dir),
            "--symbol_regex", r"(?P<market>[a-zA-Z0-9]+)(?P<symbol>\d{6})",
            "--interval", "1day",
        ]
        logger.info(f"执行 Qlib 全量转换：{' '.join(cmd)}")
        subprocess.run(cmd, check=True)

    def dump_incremental(self, csv_dir: Path) -> None:
        """盘后增量更新。"""
        cmd = [
            "python",
            str(self.script_path),
            "update",
            "--data_path", str(csv_dir),
            "--target_path", str(self.qlib_root),
        ]
        logger.info(f"执行 Qlib 增量更新：{' '.join(cmd)}")
        subprocess.run(cmd, check=True)
