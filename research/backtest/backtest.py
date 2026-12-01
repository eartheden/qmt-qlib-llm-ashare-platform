"""高保真回测配置 —— 贴近 A股真实摩擦。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class BacktestConfig(BaseModel):
    """Qlib backtest 参数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account: float = 1_000_000.0
    benchmark: str = "SH000300"  # 日频用沪深300，周频用 SH000905（中证500），见 configs/strategy/allocation.yaml
    exchange_kwargs: dict[str, object] = Field(default_factory=lambda: {
        "limit_threshold": 0.095,   # 主板；创业板/科创板策略改为 0.195
        "deal_price": "close",
        "open_cost": 0.0003,        # 佣金
        "close_cost": 0.0005,       # 佣金 + 印花税
        "min_cost": 5.0,            # 最低 5 元佣金
    })
    strategy: dict[str, object] = Field(default_factory=lambda: {
        "class": "TopkDropoutStrategy",
        "module_path": "qlib.contrib.strategy",
        "kwargs": {"topk": 50, "n_drop": 5},
    })


def build_report_summary(metrics: dict[str, float]) -> dict[str, float]:
    """提取标准回测报告指标。"""
    keys = ["annualized_return", "sharpe", "max_drawdown", "calmar", "turnover", "excess_return"]
    return {k: metrics.get(k, 0.0) for k in keys}
