"""本地模拟撮合执行器 —— 全本机文件闭环，不依赖券商/网络/xtquant。

设计目标：
1. 与 MiniQMTTrader 同接口（connect / submit_order / _query_today_order_remarks），
   上层 Rebalancer 与主控无需分支即可在 macOS/Linux 跑通全链路。
2. 复用同一套幂等守卫与流水号，WAL 与对账逻辑保持口径一致。
3. A股真实摩擦：佣金（最低5元）、印花税（卖出）、滑点、T+1、涨跌停、停牌/ST 拒单。
4. 订单与成交落 JSONL 并 fsync；重启后从当日订单回填幂等集合，杜绝重复买入。

注意：这是**模拟撮合**，成交价用参考价±滑点，不接真实盘口；
不可用于实盘，实盘必须切换 MiniQMTTrader（Windows + 券商 SDK）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from loguru import logger

from execution.trading.trader import (
    IdempotencyGuard,
    OrderRequest,
    TraderConfig,
)
from execution.trading.wal import WALAction, WALRecord, WALStatus, WALStore
from shared.logger import log_order, log_risk_block


@dataclass
class PaperPosition:
    """本地持仓。"""

    symbol: str
    volume: int
    cost_price: float
    buy_date: str = ""


@dataclass
class PaperConfig:
    """本地撮合参数，默认与 configs/base.yaml 一致。"""

    capital: float = 1_000_000.0
    commission_rate: float = 0.0003
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    slippage_bps: float = 5.0
    lot_size: int = 100
    limit_up_pct: float = 9.8       # 参考价涨幅 >= 此值拒买（一字/封板简化判定）
    limit_down_pct: float = -9.8    # <= 此值拒卖


@dataclass
class MarketSnapshot:
    """当日行情快照，由主控从本地行情文件注入。"""

    prices: dict[str, float] = field(default_factory=dict)
    pct_chg: dict[str, float] = field(default_factory=dict)
    suspended: set[str] = field(default_factory=set)
    st_symbols: set[str] = field(default_factory=set)


class PaperBroker:
    """本机模拟撮合器：同 MiniQMTTrader 接口，全程本地文件。"""

    def __init__(self, config: TraderConfig, state_dir: Path, paper: PaperConfig | None = None) -> None:
        self.config = config
        self.paper = paper or PaperConfig()
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.guard = IdempotencyGuard()
        self.wal = WALStore(state_dir / "wal")
        self._connected = False
        self.market = MarketSnapshot()
        self.cash = self.paper.capital
        self.positions: dict[str, PaperPosition] = {}
        self._orders: list[dict[str, object]] = []
        self._fills: list[dict[str, object]] = []
        self._seq = 0

    def connect(self) -> None:
        """建立本地撮合会话；先回填当日已提交流水号（等价断线重连查委托）。"""
        self._orders = self._read_jsonl(self._orders_path())
        self._fills = self._read_jsonl(self._fills_path())
        existing_remarks = [str(o.get("remark", "")) for o in self._orders]
        if self.config.check_orders_before_reconnect:
            self.guard.load_from_existing_orders(existing_remarks)
        # 从成交回放持仓与现金，保证重启后状态连续
        self._replay_fills()
        self._connected = True
        logger.info(
            f"本地撮合器已连接：回填委托 {len(self._orders)} 笔 / 成交 {len(self._fills)} 笔，"
            f"现金 {self.cash:.2f}，持仓 {len(self.positions)} 只"
        )

    def recover_wal(self, trade_date: str):
        """重启后按 WAL 对账：已成交流水号标记 filled，其余撤销。

        借鉴 lite-qmt-executor：先写 WAL 再撮合，崩溃恢复时只认成交流水，
        未确认成交的委托一律撤销，杜绝重买/超买。
        """
        filled_remarks = {str(f.get("remark", "")) for f in self._fills}

        def cancel_fn(remark: str) -> bool:
            for order in self._orders:
                if str(order.get("remark", "")) == remark and order.get("status") not in (
                    "filled", "cancelled"
                ):
                    order["status"] = "cancelled"
                    self._write_jsonl(self._orders_path(), self._orders)
                    return True
            return False

        return self.wal.recover(
            trade_date, cancel_fn,
            lambda remarks: filled_remarks.intersection(remarks),
        )

    def update_market(self, snapshot: MarketSnapshot) -> None:
        """注入当日行情快照（价格/涨跌停/停牌/ST）。"""
        self.market = snapshot

    def submit_order(self, request: OrderRequest) -> str | None:
        """提交委托并立即撮合；重复流水号返回 None。"""
        if not self._connected:
            raise RuntimeError("本地撮合会话未建立")
        if self.guard.is_duplicate(request):
            log_order("duplicate_skipped", remark=request.remark, symbol=request.symbol)
            return None

        action = WALAction.BUY if request.side.value == "buy" else WALAction.SELL
        # 先写 WAL（fsync），再动账本与现金
        self.wal.append(self._wal_record(request, action, WALStatus.PENDING))

        reason = self._validate(request)
        if reason is not None:
            log_risk_block(reason, symbol=request.symbol, volume=request.quantity)
            order_id = self._record_order(request, status="rejected", reason=reason)
            self.wal.append(self._wal_record(request, action, WALStatus.REJECTED))
            return order_id  # 已落盘并被幂等守卫标记，杜绝当日重复尝试

        self.guard.mark_submitted(request)
        order_id = self._record_order(request, status="filled", reason="ok")
        self._execute_fill(request, order_id)
        self.wal.append(self._wal_record(request, action, WALStatus.FILLED))
        return order_id

    @staticmethod
    def _wal_record(request: OrderRequest, action: WALAction, status: WALStatus) -> WALRecord:
        return WALRecord(
            ts=datetime.now().isoformat(timespec="seconds"),
            trade_date=request.trade_date,
            remark=request.remark,
            symbol=request.symbol,
            action=action,
            quantity=request.quantity,
            price=request.price,
            status=status,
        )

    def cancel_order(self, order_id: str) -> bool:
        """本地撤单：仅未成交单可撤，简化实现中已撮合单不可撤。"""
        for order in self._orders:
            if order.get("order_id") == order_id:
                if order.get("status") != "filled":
                    order["status"] = "cancelled"
                    self._write_jsonl(self._orders_path(), self._orders)
                    log_order("cancel", remark=str(order.get("remark", "")), symbol=str(order.get("symbol", "")))
                    return True
                return False
        return False

    def _validate(self, request: OrderRequest) -> str | None:
        """返回拒绝原因；None 表示通过。"""
        symbol = request.symbol
        if symbol in self.market.suspended:
            return "suspended_reject"
        if symbol in self.market.st_symbols:
            return "st_reject"
        chg = self.market.pct_chg.get(symbol, 0.0)
        if request.side.value == "buy":
            if chg >= self.paper.limit_up_pct:
                return "limit_up_reject_buy"
            value = request.quantity * request.price
            fee = max(value * self.paper.commission_rate, self.paper.min_commission)
            if value + fee > self.cash:
                return "insufficient_cash"
        else:
            if chg <= self.paper.limit_down_pct:
                return "limit_down_reject_sell"
            pos = self.positions.get(symbol)
            if pos is None or pos.volume < request.quantity:
                return "insufficient_position"
            if pos.buy_date and pos.buy_date == request.trade_date:
                return "t_plus_1_sell"
        return None

    def _execute_fill(self, request: OrderRequest, order_id: str) -> None:
        """按参考价±滑点成交，更新现金与持仓，落盘成交。"""
        slip = self.paper.slippage_bps / 10000.0
        raw_price = (
            request.price * (1 + slip) if request.side.value == "buy" else request.price * (1 - slip)
        )
        # 必须先 round 到落盘精度再参与资金计算，否则重启重放时现金对不上账
        fill_price = round(raw_price, 4)
        value = request.quantity * fill_price
        commission = max(value * self.paper.commission_rate, self.paper.min_commission)
        stamp_duty = value * self.paper.stamp_duty_rate if request.side.value == "sell" else 0.0

        if request.side.value == "buy":
            self.cash -= value + commission
            pos = self.positions.get(request.symbol)
            if pos is None:
                pos = PaperPosition(symbol=request.symbol, volume=0, cost_price=fill_price, buy_date=request.trade_date)
                self.positions[request.symbol] = pos
            total = pos.volume * pos.cost_price + value
            pos.volume += request.quantity
            pos.cost_price = total / pos.volume
            pos.buy_date = request.trade_date
        else:
            self.cash += value - commission - stamp_duty
            pos = self.positions[request.symbol]
            pos.volume -= request.quantity
            if pos.volume == 0:
                del self.positions[request.symbol]

        fill = {
            "order_id": order_id,
            "remark": request.remark,
            "symbol": request.symbol,
            "side": request.side.value,
            "quantity": request.quantity,
            "price": fill_price,
            "commission": round(commission, 2),
            "stamp_duty": round(stamp_duty, 2),
            "trade_date": request.trade_date,
        }
        self._fills.append(fill)
        self._write_jsonl(self._fills_path(), self._fills)
        log_order("fill", remark=request.remark, symbol=request.symbol, side=request.side.value,
                  quantity=request.quantity, price=fill_price)

    def _record_order(self, request: OrderRequest, status: str, reason: str) -> str:
        """落盘委托并标记幂等（含拒单，防止当日反复提交）。"""
        self._seq += 1
        order_id = f"PAPER-{request.trade_date}-{self._seq:06d}"
        order = {
            "order_id": order_id,
            "remark": request.remark,
            "symbol": request.symbol,
            "side": request.side.value,
            "quantity": request.quantity,
            "price": request.price,
            "status": status,
            "reason": reason,
            "trade_date": request.trade_date,
        }
        self._orders.append(order)
        self._write_jsonl(self._orders_path(), self._orders)
        self.guard.mark_submitted(request)
        return order_id

    def _replay_fills(self) -> None:
        """从成交回放现金与持仓（重启后状态连续）。"""
        self.cash = self.paper.capital
        self.positions = {}
        for fill in self._fills:
            sym = str(fill.get("symbol", ""))
            qty = int(fill.get("quantity", 0))
            price = float(fill.get("price", 0))
            fee = float(fill.get("commission", 0)) + float(fill.get("stamp_duty", 0))
            if fill.get("side") == "buy":
                self.cash -= qty * price + fee
                pos = self.positions.get(sym)
                if pos is None:
                    pos = PaperPosition(symbol=sym, volume=0, cost_price=price,
                                        buy_date=str(fill.get("trade_date", "")))
                    self.positions[sym] = pos
                total = pos.volume * pos.cost_price + qty * price
                pos.volume += qty
                pos.cost_price = total / pos.volume
                pos.buy_date = str(fill.get("trade_date", ""))
            else:
                self.cash += qty * price - fee
                pos = self.positions.get(sym)
                if pos is not None:
                    pos.volume -= qty
                    if pos.volume <= 0:
                        self.positions.pop(sym, None)

    def account_snapshot(self) -> dict[str, object]:
        """返回账户快照（供对账与报告）。"""
        market_value = sum(
            p.volume * self.market.prices.get(p.symbol, p.cost_price)
            for p in self.positions.values()
        )
        return {
            "cash": round(self.cash, 2),
            "market_value": round(market_value, 2),
            "total_asset": round(self.cash + market_value, 2),
            "positions": [
                {"symbol": p.symbol, "volume": p.volume, "cost_price": round(p.cost_price, 4),
                 "buy_date": p.buy_date}
                for p in sorted(self.positions.values(), key=lambda x: x.symbol)
            ],
            "n_orders": len(self._orders),
            "n_fills": len(self._fills),
        }

    def fills_frame(self):
        """成交记录转 DataFrame（供一致性校验）。"""
        import pandas as pd

        cols = ["remark", "symbol", "side", "price", "volume"]
        if not self._fills:
            return pd.DataFrame(columns=cols)
        df = pd.DataFrame(self._fills)
        return df.rename(columns={"quantity": "volume"})[cols]

    def _query_today_order_remarks(self) -> list[str]:
        """从本地订单日志读取当日全部流水号（等价券商查当日委托）。"""
        return [str(o.get("remark", "")) for o in self._orders if o.get("remark")]

    def _orders_path(self) -> Path:
        return self.state_dir / "paper_orders.jsonl"

    def _fills_path(self) -> Path:
        return self.state_dir / "paper_fills.jsonl"

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, object]]:
        if not path.exists():
            return []
        rows: list[dict[str, object]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning(f"跳过损坏的 JSONL 行：{path.name}")
        return rows

    @staticmethod
    def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
        """全量重写并 fsync，保证崩溃后不丢委托/成交。"""
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        with path.open("w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            import os

            os.fsync(f.fileno())
