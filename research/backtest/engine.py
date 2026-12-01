"""高保真回测引擎 —— TopkDropout 策略，A股 T+1 / 涨跌停 / 交易成本。

独立于 Qlib 的纯 pandas 实现，保证在无 Qlib 环境也能跑出真实回测结果。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from loguru import logger


def annualized_return(returns: pd.Series, periods_per_year: int = 252) -> float:
    """由日收益序列计算年化收益（几何复利）。"""
    if returns.empty:
        return 0.0
    total = float((1 + returns).prod())
    if total <= 0:
        return -1.0
    return float(total ** (periods_per_year / len(returns)) - 1)


@dataclass
class BacktestResult:
    """回测结果。"""

    daily_returns: pd.Series
    turnover: float
    annualized_return: float = 0.0
    sharpe: float = 0.0
    max_drawdown: float = 0.0
    calmar: float = 0.0
    yearly_returns: dict[int, float] = field(default_factory=dict)


class TopkDropoutBacktest:
    """模拟 TopkDropoutStrategy。"""

    def __init__(
        self,
        topk: int = 50,
        n_drop: int = 5,
        commission: float = 0.0003,
        stamp_duty: float = 0.0005,
        min_cost: float = 5.0,
        capital: float = 1_000_000.0,
        limit_up: float = 0.095,
        max_volume_participation: float = 0.01,
    ) -> None:
        self.topk = topk
        self.n_drop = n_drop
        self.commission = commission
        self.stamp_duty = stamp_duty
        self.min_cost = min_cost
        self.capital = capital
        self.limit_up = limit_up
        self.max_volume_participation = max_volume_participation

    def run(
        self,
        predictions: pd.DataFrame,
        price_raw: pd.DataFrame,
        benchmark: pd.Series | None = None,
    ) -> BacktestResult:
        """运行回测。

        predictions: index=(date,symbol)，名为 pred 的 Series 或含 pred 列的 DataFrame
        price_raw: 含 date/symbol/close/pct_chg 的原始价长表
        """
        if isinstance(predictions, pd.DataFrame):
            predictions = predictions["pred"]
        dates = sorted(predictions.index.get_level_values("date").unique())
        holdings: set[str] = set()
        bought_today: set[str] = set()
        cash = self.capital
        equity_curve: list[tuple[str, float]] = []
        turnover_list: list[float] = []

        # key 用 Timestamp，与 predictions 索引的 date 类型一致，避免查不到导致全 0
        price_map: dict[tuple[pd.Timestamp, str], tuple[float, float]] = {}
        volume_map: dict[tuple[pd.Timestamp, str], float] = {}
        for r in price_raw.itertuples():
            key = (pd.Timestamp(r.date), r.symbol)
            pct = getattr(r, "pct_chg", None)
            if pct is not None and not pd.isna(pct):
                price_map[key] = (float(r.close), float(pct))
            volume = getattr(r, "volume", None)
            if volume is not None and not pd.isna(volume):
                volume_map[key] = float(volume)

        # 严格时序（杜绝前视）：
        #   T-1 日收盘生成信号 -> T 日收盘按信号调仓 -> 调仓后的持仓吃 T+1 日收益。
        # 实现上：循环 date，先用「昨日持仓」计算 date 当日收益，再用 date 信号更新持仓供明日使用。
        date_to_pred = {
            d: predictions.loc[predictions.index.get_level_values("date") == d]
            for d in dates
        }
        for idx, date in enumerate(dates):
            if idx == 0:
                continue  # 首个交易日无持仓，跳过

            # 1) 用昨日持仓吃今日收益（等权）
            day_ret = 0.0
            valid = [s for s in holdings if (date, s) in price_map]
            if valid:
                day_ret = float(np.mean([price_map[(date, s)][1] / 100 for s in valid]))

            # 2) 用今日信号决定明日持仓
            day_pred = date_to_pred[date]
            if day_pred.empty:
                equity_curve.append((date, day_ret))
                continue
            # day_pred 是多索引 Series(date,symbol)，排序后取 symbol 层
            ranked = day_pred.sort_values(ascending=False).index.get_level_values("symbol").tolist()
            rank_map = {s: i for i, s in enumerate(ranked)}

            # TopkDropout 缓冲：持仓只要还在 topk+n_drop 内就继续持有，
            # 避免每日把整个组合换一遍，显著降低换手与交易成本。
            keep = {s for s in holdings if rank_map.get(s, 10**9) < self.topk + self.n_drop}
            if len(keep) > self.topk:
                keep = set(sorted(keep, key=lambda s: rank_map[s])[: self.topk])
            need = self.topk - len(keep)
            fill = set([s for s in ranked if s not in keep][:need]) if need > 0 else set()
            target = keep | fill

            sellable = holdings - bought_today  # T+1：昨日买入今日不可卖
            to_sell = sellable - target
            to_buy = target - holdings

            # 涨跌停过滤：涨停不买、一字跌停不卖（简化用 pct_chg 判定）
            to_buy = {
                s for s in to_buy
                if (date, s) in price_map and price_map[(date, s)][1] < self.limit_up * 100
            }
            to_sell = {
                s for s in to_sell
                if (date, s) in price_map and price_map[(date, s)][1] > -self.limit_up * 100
            }

            per_stock = self.capital / self.topk
            # 成交量参与率限制（Qlib Exchange 同口径）：单票委托金额不得超过
            # 当日成交额的 participation。缺成交量数据的行不限制，避免误杀。
            if self.max_volume_participation > 0:
                liquid_buys = set()
                for s in to_buy:
                    day_value = volume_map.get((date, s), 0.0) * price_map[(date, s)][0]
                    if day_value > 0 and per_stock > day_value * self.max_volume_participation:
                        continue
                    liquid_buys.add(s)
                to_buy = liquid_buys

            trade_value = (len(to_sell) + len(to_buy)) * per_stock
            cost = max(trade_value * self.commission, self.min_cost * (len(to_sell) + len(to_buy)))
            cost += len(to_sell) * per_stock * self.stamp_duty

            holdings = (holdings - to_sell) | to_buy
            bought_today = set(to_buy)
            turnover_list.append((len(to_sell) + len(to_buy)) / max(self.topk, 1))

            day_ret -= cost / max(self.capital, 1)
            equity_curve.append((date, day_ret))

        returns = pd.Series(
            [r for _, r in equity_curve],
            index=pd.to_datetime([d for d, _ in equity_curve]),
            name="return",
        )
        if returns.empty:
            return BacktestResult(returns, 0.0)

        cum = (1 + returns).cumprod()
        ann_return = annualized_return(returns)
        sharpe = float(returns.mean() / (returns.std() + 1e-8) * np.sqrt(252))
        drawdown = cum / cum.cummax() - 1
        max_dd = float(drawdown.min())
        calmar = float(ann_return / abs(max_dd)) if max_dd < 0 else 0.0
        yearly = returns.groupby(returns.index.year).apply(lambda s: float((1 + s).prod() - 1)).to_dict()

        result = BacktestResult(
            daily_returns=returns,
            turnover=float(np.mean(turnover_list)) if turnover_list else 0.0,
            annualized_return=ann_return,
            sharpe=sharpe,
            max_drawdown=max_dd,
            calmar=calmar,
            yearly_returns={int(k): v for k, v in yearly.items()},
        )
        logger.info(
            f"回测完成：年化 {ann_return:.2%}，夏普 {sharpe:.2f}，"
            f"最大回撤 {max_dd:.2%}，卡玛 {calmar:.2f}，换手 {result.turnover:.2%}"
        )
        return result

    def report(self, result: BacktestResult, benchmark: pd.Series | None = None) -> str:
        """生成标准回测报告文本。

        benchmark: 与 daily_returns 同索引的基准日收益序列，用于计算分年度超额。
        """
        lines = [
            "=== 回测报告 ===",
            f"年化收益率: {result.annualized_return:.2%}",
            f"夏普比率:   {result.sharpe:.2f}",
            f"最大回撤:   {result.max_drawdown:.2%}",
            f"卡玛比率:   {result.calmar:.2f}",
            f"日均换手率: {result.turnover:.2%}",
        ]
        if benchmark is not None and not benchmark.empty:
            aligned = benchmark.reindex(result.daily_returns.index).dropna()
            # 指数首日无收益，允许少量差异；覆盖率 ≥95% 才计算超额
            if not aligned.empty and len(aligned) / len(result.daily_returns) >= 0.95:
                bm_year = aligned.groupby(aligned.index.year).apply(lambda s: float((1 + s).prod() - 1))
                bm_annual = annualized_return(aligned)
                lines.append("基准对比（沪深300）:")
                lines.append(f"  基准年化: {bm_annual:.2%} | 策略超额年化: {result.annualized_return - bm_annual:.2%}")
                lines.append("分年度超额收益:")
                for year, ret in sorted(result.yearly_returns.items()):
                    b = float(bm_year.get(year, 0.0))
                    lines.append(f"  {year}: 策略 {ret:.2%} | 基准 {b:.2%} | 超额 {ret - b:.2%}")
                return "\n".join(lines)
        lines.append("分年度收益:")
        for year, ret in sorted(result.yearly_returns.items()):
            lines.append(f"  {year}: {ret:.2%}")
        return "\n".join(lines)
