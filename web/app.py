"""本地 Web 仪表盘后端 —— 只监听 127.0.0.1，不对外暴露。

读取真实产物：reports/*.parquet|json|txt、data/processed/*.parquet、
data/local_state/*.jsonl、shared/signal/inbox/*.json。
一键运行调用 scripts.local_run，后台线程执行并记录日志，前端轮询状态。

启动：
    .venv311/bin/python -m uvicorn web.app:app --host 127.0.0.1 --port 8765
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
DATA = ROOT / "data" / "processed"
LOCAL_STATE = ROOT / "data" / "local_state"
SIGNALS = ROOT / "shared" / "signal" / "inbox"
STATIC = Path(__file__).resolve().parent / "static"
PYTHON = ROOT / ".venv311" / "bin" / "python"

app = FastAPI(title="A股量化平台 · 本地控制台", version="1.0")

# 一键运行状态（内存态，仅本地单进程使用）
_run_state: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "returncode": None,
    "command": "",
    "log": [],
}
_run_lock = threading.Lock()


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def _equity_series() -> dict[str, Any]:
    """净值曲线 + 回撤序列（策略与基准对齐到共同交易日）。"""
    empty = {"dates": [], "strategy": [], "benchmark": [], "drawdown": []}
    dr_path = REPORTS / "daily_returns.parquet"
    bm_path = REPORTS / "benchmark_returns.parquet"
    if not dr_path.exists():
        return empty
    dr = pd.read_parquet(dr_path)["return"].astype(float)
    if not bm_path.exists():
        # 基准缺失时退化为纯策略曲线（基准恒为 1），不再 500
        aligned = pd.DataFrame({"return": dr, "benchmark": 0.0})
    else:
        bm = pd.read_parquet(bm_path)["benchmark"].astype(float)
        aligned = pd.concat([dr, bm.reindex(dr.index)], axis=1).dropna()
    if aligned.empty:
        return empty

    strat_eq = (1 + aligned["return"]).cumprod()
    bm_eq = (1 + aligned["benchmark"]).cumprod()
    drawdown = strat_eq / strat_eq.cummax() - 1

    # 抽稀到约 250 点，前端绘图轻量
    step = max(1, len(aligned) // 250)
    sl = aligned.iloc[::step]
    se = strat_eq.iloc[::step]
    be = bm_eq.iloc[::step]
    dd = drawdown.iloc[::step]
    return {
        "dates": [d.strftime("%Y-%m-%d") for d in sl.index],
        "strategy": [round(float(v), 6) for v in se],
        "benchmark": [round(float(v), 6) for v in be],
        "drawdown": [round(float(v), 6) for v in dd],
    }


def _benchmark_yearly_from_report() -> dict[str, float]:
    """从回测报告文本解析分年度基准收益（报告是唯一权威来源）。"""
    text = _read_text(REPORTS / "backtest_report.txt")
    found = re.findall(r"(\d{4}): 策略 [-\d.]+% \| 基准 ([-\d.]+)%", text)
    return {year: float(val) / 100 for year, val in found}


def _positions_with_market_value() -> list[dict[str, Any]]:
    """持仓补充最新价与浮动盈亏（来自本地行情，非真实盘口）。"""
    account = _read_json(REPORTS / "local_account.json", {}) or {}
    positions = account.get("positions", [])
    if not positions or not (DATA / "price_raw.parquet").exists():
        return positions
    raw = pd.read_parquet(DATA / "price_raw.parquet")
    last = raw.sort_values("date").groupby("symbol").tail(1).set_index("symbol")
    out: list[dict[str, Any]] = []
    for p in positions:
        row = last.loc[p["symbol"]] if p["symbol"] in last.index else None
        price = float(row["close"]) if row is not None else float(p["cost_price"])
        cost = float(p["cost_price"])
        qty = int(p["volume"])
        pnl = (price - cost) * qty
        out.append({
            **p,
            "last_price": round(price, 4),
            "market_value": round(price * qty, 2),
            "pnl": round(pnl, 2),
            "pnl_pct": round((price / cost - 1) * 100, 2) if cost > 0 else 0.0,
        })
    return out


@app.get("/api/overview")
def overview() -> JSONResponse:
    metrics = _read_json(REPORTS / "metrics.json", {}) or {}
    account = _read_json(REPORTS / "local_account.json", {}) or {}
    signals = sorted(SIGNALS.glob("*.json")) if SIGNALS.exists() else []
    equity = _equity_series()
    return JSONResponse({
        "metrics": {
            "ic": metrics.get("ic"),
            "rank_ic": metrics.get("rank_ic"),
            "n_windows": metrics.get("n_windows"),
            "annualized_return": metrics.get("annualized_return"),
            "benchmark_annual_return": metrics.get("benchmark_annual_return"),
            "excess_annual_return": metrics.get("excess_annual_return"),
            "sharpe": metrics.get("sharpe"),
            "max_drawdown": metrics.get("max_drawdown"),
            "calmar": metrics.get("calmar"),
            "turnover": metrics.get("turnover"),
            "yearly_returns": metrics.get("yearly_returns", {}),
            "yearly_benchmark": _benchmark_yearly_from_report(),
            "data_note": metrics.get("data_note", ""),
        },
        "account": {
            "cash": account.get("cash"),
            "market_value": account.get("market_value"),
            "total_asset": account.get("total_asset"),
            "n_orders": account.get("n_orders", 0),
            "n_fills": account.get("n_fills", 0),
            "n_positions": len(account.get("positions", [])),
        },
        "equity": equity,
        "system": {
            "signals": len(signals),
            "orders": len(_read_jsonl(LOCAL_STATE / "paper_orders.jsonl")),
            "fills": len(_read_jsonl(LOCAL_STATE / "paper_fills.jsonl")),
            "data_rows": 0,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "mode": "本地模拟（PaperBroker）",
        },
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    })


@app.get("/api/backtest")
def backtest() -> JSONResponse:
    return JSONResponse({
        "report": _read_text(REPORTS / "backtest_report.txt"),
        "metrics": {
            **(_read_json(REPORTS / "metrics.json", {}) or {}),
            "yearly_benchmark": _benchmark_yearly_from_report(),
        },
        "equity": _equity_series(),
    })


@app.get("/api/account")
def account() -> JSONResponse:
    return JSONResponse({
        "snapshot": _read_json(REPORTS / "local_account.json", {}),
        "positions": _positions_with_market_value(),
        "report": _read_text(REPORTS / "local_execution_report.txt"),
    })


@app.get("/api/ledger")
def ledger() -> JSONResponse:
    return JSONResponse({
        "orders": _read_jsonl(LOCAL_STATE / "paper_orders.jsonl"),
        "fills": _read_jsonl(LOCAL_STATE / "paper_fills.jsonl"),
    })


@app.get("/api/signals")
def signals() -> JSONResponse:
    items: list[dict[str, Any]] = []
    files = sorted(SIGNALS.glob("*.json")) if SIGNALS.exists() else []
    for f in files:
        data = _read_json(f, {}) or {}
        items.append({
            "file": f.name,
            "strategy": data.get("strategy_name"),
            "frequency": data.get("frequency"),
            "trade_date": data.get("trade_date"),
            "count": len(data.get("payload", [])),
            "checksum": (data.get("checksum") or "")[:12],
            "updated": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
        })
    return JSONResponse({"items": items})


@app.get("/api/health")
def health() -> JSONResponse:
    return JSONResponse({"ok": True, "host": "127.0.0.1", "root": str(ROOT)})


@app.get("/api/run/status")
def run_status() -> JSONResponse:
    with _run_lock:
        return JSONResponse(dict(_run_state))


def _run_worker(command: list[str], reset_state: bool) -> None:
    """后台执行 local_run，逐行收集日志。"""
    with _run_lock:
        _run_state.update({
            "running": True,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
            "returncode": None,
            "command": " ".join(command) + (" --reset-state" if reset_state else ""),
            "log": [],
        })
    try:
        cmd = command + (["--reset-state"] if reset_state else [])
        proc = subprocess.Popen(
            [str(PYTHON), "-u", "-m", *cmd],
            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            with _run_lock:
                _run_state["log"].append(line)
                if len(_run_state["log"]) > 500:
                    _run_state["log"] = _run_state["log"][-500:]
        rc = proc.wait()
        with _run_lock:
            _run_state["returncode"] = rc
    except Exception as exc:  # noqa: BLE001
        with _run_lock:
            _run_state["log"].append(f"[ERROR] {type(exc).__name__}: {exc}")
            _run_state["returncode"] = 1
    finally:
        with _run_lock:
            _run_state["running"] = False
            _run_state["finished_at"] = datetime.now().isoformat(timespec="seconds")


@app.post("/api/run")
async def trigger_run(payload: dict[str, Any] | None = None) -> JSONResponse:
    """触发本地一键运行。白名单命令，杜绝任意指令注入。"""
    body = payload or {}
    action = body.get("action", "local_run")
    allowed = {"local_run": ["scripts.local_run"]}
    if action not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的动作：{action}")
    with _run_lock:
        if _run_state["running"]:
            raise HTTPException(status_code=409, detail="已有任务运行中，请等待完成")
    reset_state = bool(body.get("reset_state", False))
    threading.Thread(
        target=_run_worker, args=(allowed[action], reset_state), daemon=True
    ).start()
    return JSONResponse({"ok": True, "action": action, "reset_state": reset_state})


# 静态资源与首页（放最后，避免覆盖 API 路由）
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")
