"""阶段一基建自检：配置强校验、信号契约、幂等流水号。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from shared.schema.config import (
    RiskRulesConfig,
    StrategyAllocation,
    StrategyConfig,
    UniverseConfig,
)
from shared.schema.signal import (
    TargetWeight,
    compute_checksum,
    make_order_remark,
    parse_order_remark,
)


def test_delisted_stocks_must_be_kept() -> None:
    with pytest.raises(ValidationError):
        UniverseConfig(include_delisted=False)


def test_t_plus_1_cannot_be_disabled() -> None:
    with pytest.raises(ValidationError):
        RiskRulesConfig(enforce_t_plus_1=False)


def test_capital_over_10m_requires_reporting() -> None:
    from shared.schema.config import CapitalConfig

    with pytest.raises(ValidationError):
        CapitalConfig(total_capital=20_000_000, algo_report_required=False)


def test_allocation_weights_must_sum_to_one() -> None:
    s = StrategyConfig(name="only", frequency="daily", capital_weight=0.5)
    with pytest.raises(ValidationError):
        StrategyAllocation(strategies=[s])


def test_checksum_is_order_independent() -> None:
    a = [TargetWeight(symbol="600000.SH", target_weight=0.1),
         TargetWeight(symbol="000001.SZ", target_weight=0.2)]
    b = list(reversed(a))
    assert compute_checksum(a) == compute_checksum(b)


def test_order_remark_roundtrip_with_underscore_in_strategy() -> None:
    remark = make_order_remark("daily_topk", "20261201", "600000.SH", 1)
    assert parse_order_remark(remark) == ("daily_topk", "20261201", "600000.SH", 1)
