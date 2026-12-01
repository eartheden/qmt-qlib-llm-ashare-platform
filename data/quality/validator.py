"""数据质量校验清单：缺失率、复权跳变、日期对齐。"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class QualityReport:
    """数据质量报告。"""

    dataset: str
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return all(self.checks.values())

    def summary(self) -> str:
        lines = [f"[{self.dataset}] {'PASS' if self.passed else 'FAIL'}"]
        for name, ok in self.checks.items():
            lines.append(f"  {'OK ' if ok else 'BAD'} {name}: {self.details.get(name, '')}")
        return "\n".join(lines)


class DataValidator:
    """在数据进入 Qlib dump_bin 之前执行。"""

    def __init__(self, max_missing_pct: float = 0.05, max_return_jump: float = 0.5) -> None:
        self.max_missing_pct = max_missing_pct
        self.max_return_jump = max_return_jump

    def validate(self, df: pd.DataFrame, dataset: str = "daily") -> QualityReport:
        report = QualityReport(dataset=dataset)

        missing_pct = float(df.isna().mean().max())
        report.checks["缺失率"] = missing_pct <= self.max_missing_pct
        report.details["缺失率"] = f"最大列缺失率 {missing_pct:.2%}"

        if {"close", "symbol", "date"}.issubset(df.columns):
            sorted_df = df.sort_values(["symbol", "date"])
            ret = sorted_df.groupby("symbol")["close"].pct_change().abs()
            jumps = int((ret > self.max_return_jump).sum())
            report.checks["复权跳变"] = jumps == 0
            report.details["复权跳变"] = f"异常跳变 {jumps} 处（阈值 {self.max_return_jump:.0%}）"
            report.checks["日期单调"] = bool(sorted_df.groupby("symbol")["date"].is_monotonic_increasing.all())
            report.details["日期单调"] = "每只股票日期严格递增"
        else:
            report.checks["复权跳变"] = False
            report.details["复权跳变"] = "缺少 close/symbol/date 列，无法校验"
            report.checks["日期单调"] = False
            report.details["日期单调"] = "缺少日期列"

        duplicates = int(df.duplicated(subset=["symbol", "date"]).sum()) if {"symbol", "date"}.issubset(df.columns) else -1
        report.checks["无重复交易日"] = duplicates == 0
        report.details["无重复交易日"] = f"重复记录 {duplicates} 条"

        return report
