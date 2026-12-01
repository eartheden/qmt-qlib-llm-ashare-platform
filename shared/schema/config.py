"""全局配置 Schema —— 所有 YAML 配置的唯一强类型入口。

设计原则：
1. 所有策略参数、风控阈值、LLM 输出必须经 Pydantic 校验，禁止裸 dict 流转。
2. 密钥/账号绝不写入 YAML，统一由 .env 注入 EnvSettings。
3. 本模块为纯数据模型，不依赖 Qlib / xtquant，可在研究端与执行端同时导入。
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Frequency(str, Enum):
    """调仓频率。"""

    DAILY = "daily"
    WEEKLY = "weekly"


class Board(str, Enum):
    """A股板块，决定涨跌停阈值。"""

    MAIN = "main"          # 主板 0.095
    GEM_STAR = "gem_star"  # 创业板/科创板 0.195
    BSE = "bse"            # 北交所 0.295（预留）


class UniverseConfig(BaseModel):
    """标的池配置。全A股需保留退市股票并标记 ST/停牌。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(default="all_a", description="标的池标识")
    include_delisted: bool = Field(
        default=True, description="是否保留已退市股票（防幸存者偏差，必须为真）"
    )
    exclude_st: bool = Field(default=True, description="调仓池是否剔除 ST/*ST")
    exclude_suspended: bool = Field(default=True, description="调仓池是否剔除停牌")
    exclude_limit_up_down: bool = Field(default=True, description="调仓池是否剔除一字涨跌停")
    min_avg_turnover_20d: float = Field(
        default=20_000_000.0, ge=0, description="近20日日均成交额下限（元）"
    )

    @field_validator("include_delisted")
    @classmethod
    def _must_keep_delisted(cls, v: bool) -> bool:
        if not v:
            raise ValueError("include_delisted=False 会引入幸存者偏差，研究数据层禁止关闭")
        return v


class CapitalConfig(BaseModel):
    """资金与合规参数。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    total_capital: float = Field(default=1_000_000.0, gt=0, description="账户总资金（元）")
    max_position_pct: float = Field(default=0.95, gt=0, le=1, description="总仓位上限")
    single_stock_max_pct: float = Field(default=0.05, gt=0, le=1, description="单票最大权重")
    min_commission: float = Field(default=5.0, ge=0, description="最低佣金（元）")
    commission_rate: float = Field(default=0.0003, ge=0, description="佣金费率")
    stamp_duty_rate: float = Field(default=0.0005, ge=0, description="卖出印花税")
    slippage_bps: float = Field(default=5.0, ge=0, description="滑点（基点）")
    max_volume_participation: float = Field(
        default=0.01, gt=0, le=1, description="单票委托量占当日成交量上限"
    )
    algo_report_required: bool = Field(
        default=False, description="是否触发程序化交易报备（资金>1000万时应开启）"
    )

    @model_validator(mode="after")
    def _check_constraints(self) -> CapitalConfig:
        if self.single_stock_max_pct > self.max_position_pct:
            raise ValueError("单票权重上限不能超过总仓位上限")
        if self.total_capital > 10_000_000 and not self.algo_report_required:
            raise ValueError("资金超过1000万必须开启程序化交易报备开关")
        return self


class StrategyConfig(BaseModel):
    """单策略配置。日频/周频各一份。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    frequency: Frequency
    enabled: bool = True
    benchmark: str = Field(default="SH000300", description="回测基准：日频沪深300 / 周频中证500")
    capital_weight: float = Field(gt=0, le=1, description="该策略占账户资金比例")
    topk: int = Field(default=50, ge=1)
    dropout: int = Field(default=5, ge=0)
    hold_threshold: int = Field(default=3, ge=1, description="Qlib TopkDropout 持仓保护阈值")
    lookback_window: int = Field(default=20, ge=5, description="滚动训练窗口（交易日）")
    label_expr: str = Field(
        default="Ref($close, -2) / Ref($close, -1) - 1",
        description="预测标签：T+1 收盘买入、T+2 收盘卖出",
    )
    model: Literal["lightgbm", "catboost", "gru"] = "lightgbm"
    llm_filter_enabled: bool = Field(default=True, description="是否启用 LLM 舆情负面过滤")
    llm_negative_score_threshold: float = Field(
        default=-0.6, ge=-1, le=1, description="舆情分低于此值则拦截买入"
    )

    @model_validator(mode="after")
    def _check_dropout(self) -> StrategyConfig:
        if self.dropout >= self.topk:
            raise ValueError("dropout 必须小于 topk")
        return self


class StrategyAllocation(BaseModel):
    """多策略资金分配与冲突仲裁。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    strategies: list[StrategyConfig]
    overlap_policy: Literal["intersection", "union", "priority"] = Field(
        default="intersection", description="多策略同时选中同一标的时的处理方式"
    )
    priority_order: list[str] = Field(default_factory=list, description="priority 模式下的优先级")

    @model_validator(mode="after")
    def _validate_allocation(self) -> StrategyAllocation:
        total = sum(s.capital_weight for s in self.strategies if s.enabled)
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"启用策略的资金权重之和必须为 1.0，当前为 {total:.4f}")
        names = [s.name for s in self.strategies]
        if len(names) != len(set(names)):
            raise ValueError("策略名称不可重复")
        if self.overlap_policy == "priority" and not self.priority_order:
            raise ValueError("priority 模式必须提供 priority_order")
        return self


class LimitThresholdConfig(BaseModel):
    """涨跌停阈值，按板块区分。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    main: float = Field(default=0.095, gt=0, lt=1)
    gem_star: float = Field(default=0.195, gt=0, lt=1)
    bse: float = Field(default=0.295, gt=0, lt=1)

    def for_board(self, board: Board) -> float:
        return {Board.MAIN: self.main, Board.GEM_STAR: self.gem_star, Board.BSE: self.bse}[board]


class RiskRulesConfig(BaseModel):
    """EARS 四类风控规则 + 可选 LLM 择时。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Ubiquitous: T+1 强制
    enforce_t_plus_1: bool = Field(default=True, frozen=True)
    # Event-driven
    block_limit_up_buy: bool = Field(default=True)
    block_major_negative_news: bool = Field(default=True)
    # Unwanted: 熔断
    daily_drawdown_circuit_breaker: float = Field(default=0.03, gt=0, le=1, description="单日净值回撤熔断阈值")
    max_consecutive_order_failures: int = Field(default=3, ge=1)
    # State-driven
    liquidity_min_avg_turnover: float = Field(default=20_000_000.0, ge=0)
    # Optional: LLM 大盘择时
    llm_macro_timing_enabled: bool = Field(default=False)
    max_gross_exposure_on_high_risk: float = Field(default=0.5, gt=0, le=1)

    @field_validator("enforce_t_plus_1")
    @classmethod
    def _must_enforce_t1(cls, v: bool) -> bool:
        if not v:
            raise ValueError("A股 T+1 为强制规则，不可关闭")
        return v


class TargetWeight(BaseModel):
    """单标的目标权重。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    symbol: str = Field(pattern=r"^\d{6}\.(SH|SZ|BJ)$")
    target_weight: float = Field(ge=0, le=1)
    reason: str = Field(default="model", description="信号来源，便于归因")


class SignalConfig(BaseModel):
    """跨端信号文件契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy_name: str
    frequency: Frequency
    trade_date: str = Field(pattern=r"^\d{8}$", description="交易日 YYYYMMDD")
    generated_at: str = Field(description="生成时间 ISO8601")
    checksum: str = Field(description="payload 的 sha256，防传输损坏")
    version: str = Field(default="1.0")
    payload: list[TargetWeight] = Field(default_factory=list)


class LLMConfig(BaseModel):
    """LLM 接口与结构化输出配置。密钥由 .env 注入，不落 YAML。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = Field(default="https://api.deepseek.com/v1")
    model: str = Field(default="deepseek-chat")
    temperature: float = Field(default=0.0, ge=0, le=2)
    max_tokens: int = Field(default=512, gt=0)
    timeout_seconds: int = Field(default=30, gt=0)
    max_retries: int = Field(default=3, ge=0)
    negative_threshold: float = Field(default=-0.6, ge=-1, le=1)


class EnvSettings(BaseSettings):
    """所有敏感信息仅从 .env / 环境变量读取。"""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    TUSHARE_TOKEN: str = ""
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.deepseek.com/v1"
    QLIB_DATA_DIR: Path = Field(default=Path("./.qlib"))
    SIGNAL_DIR: Path = Field(default=Path("./shared/signal/inbox"))
    PAPER_STATE_DIR: Path = Field(default=Path("./data/local_state"))
    QMT_DATA_DIR: Path = Field(default=Path(""))
    WEBHOOK_URL: str = ""
    QMT_ACCOUNT_ID: str = ""
    LOG_LEVEL: str = "INFO"

    @field_validator("SIGNAL_DIR", "QLIB_DATA_DIR", "PAPER_STATE_DIR", mode="before")
    @classmethod
    def _to_path(cls, v: object) -> Path:
        return Path(str(v))


def load_yaml_config(path: str | Path, model: type[BaseModel]) -> BaseModel:
    """通用 YAML -> Pydantic 校验加载器。"""
    import yaml

    with Path(path).open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} 顶层必须是映射结构")
    return model.model_validate(raw)
