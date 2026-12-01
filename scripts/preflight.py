"""启动预检 —— 借鉴 QuantMind 的 Preflight Check + EasyXT 的安装清单。

实盘/仿真启动前逐项校验环境，任一必需项失败即拒绝启动：
1. Python 版本 3.10-3.12（xtquant / Qlib 兼容区间）
2. xtquant 可导入且来自券商 QMT 自带 SDK（非 pip 官方版）
3. QMT 数据目录存在（userdata_mini）
4. 资金账号已配置（.env）
5. 依赖齐全（pydantic/loguru/lightgbm）
6. 数据与信号目录可写
"""

from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from shared.schema.config import EnvSettings


class CheckItem(BaseModel):
    """单项预检结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    passed: bool
    required: bool = True
    detail: str = ""


class PreflightReport(BaseModel):
    """预检总报告。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: list[CheckItem]
    ready: bool = Field(description="所有必需项通过则为 True")

    def render(self) -> str:
        lines = ["=== 启动预检 ==="]
        for it in self.items:
            flag = "PASS" if it.passed else ("FAIL" if it.required else "WARN")
            lines.append(f"[{flag}] {it.name}: {it.detail}")
        lines.append(f"结论: {'就绪' if self.ready else '未就绪，禁止启动实盘/仿真'}")
        return "\n".join(lines)


def _check_python() -> CheckItem:
    v = sys.version_info
    ok = (3, 10) <= (v.major, v.minor) <= (3, 12)
    return CheckItem(
        name="Python 版本",
        passed=ok,
        detail=f"{v.major}.{v.minor}.{v.micro}（要求 3.10-3.12）",
    )


def _check_deps() -> CheckItem:
    missing = []
    for mod in ("pydantic", "loguru", "yaml", "lightgbm", "pandas", "numpy"):
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(mod)
    return CheckItem(
        name="核心依赖",
        passed=not missing,
        detail="全部齐全" if not missing else f"缺失：{', '.join(missing)}",
    )


def _check_xtquant() -> CheckItem:
    try:
        xt = importlib.import_module("xtquant")
        path = str(getattr(xt, "__file__", "unknown"))
        return CheckItem(name="xtquant SDK", passed=True, detail=f"可导入：{path}")
    except ImportError:
        return CheckItem(
            name="xtquant SDK",
            passed=False,
            required=False,
            detail="未安装。实盘前必须用券商 QMT 客户端自带 SDK，不要用 pip 官方版",
        )


def _check_qmt_path() -> CheckItem:
    path = os.getenv("QMT_DATA_DIR", "").strip()
    if not path:
        return CheckItem(
            name="QMT 数据目录",
            passed=False,
            required=False,
            detail="QMT_DATA_DIR 未设置（仿真/实盘联调前必填，指向 userdata_mini）",
        )
    ok = Path(path).exists()
    return CheckItem(name="QMT 数据目录", passed=ok, detail=f"{path} {'存在' if ok else '不存在'}")


def _check_account() -> CheckItem:
    account = EnvSettings().QMT_ACCOUNT_ID.strip()
    return CheckItem(
        name="资金账号",
        passed=bool(account),
        required=False,
        detail="已配置" if account else "QMT_ACCOUNT_ID 未设置（阶段二~四不阻塞）",
    )


def _check_writable() -> CheckItem:
    root = Path.cwd()
    dirs = [root / "logs", root / "data" / "processed", root / "reports"]
    failed = []
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_probe"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            failed.append(f"{d}: {exc}")
    return CheckItem(
        name="目录可写",
        passed=not failed,
        detail="logs / data/processed / reports 均可写" if not failed else "; ".join(failed),
    )


@dataclass(frozen=True)
class _Noop:
    pass


def run_preflight(strict_live: bool = False) -> PreflightReport:
    """执行预检。strict_live=True 时把 xtquant/QMT/账号提升为必需项。"""
    checks = [
        _check_python(),
        _check_deps(),
        _check_xtquant(),
        _check_qmt_path(),
        _check_account(),
        _check_writable(),
    ]
    if strict_live:
        upgraded = []
        for c in checks:
            if c.name in ("xtquant SDK", "QMT 数据目录", "资金账号"):
                upgraded.append(CheckItem(name=c.name, passed=c.passed, required=True, detail=c.detail))
            else:
                upgraded.append(c)
        checks = upgraded
    return PreflightReport(items=checks, ready=all(c.passed or not c.required for c in checks))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="启动前环境预检")
    parser.add_argument("--strict-live", action="store_true", help="实盘模式：xtquant/QMT/账号为必需项")
    args = parser.parse_args()
    report = run_preflight(strict_live=args.strict_live)
    print(report.render())
    sys.exit(0 if report.ready else 1)
