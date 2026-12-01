"""本地 Web 控制台不变量测试：数据真实性 / 白名单 / 运行状态结构。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web.app as web_app
from web.app import app


@pytest.fixture(scope="module")
def client() -> TestClient:
    with TestClient(app) as c:
        yield c


def test_health_is_local_only(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["host"] == "127.0.0.1"


ROOT = Path(__file__).resolve().parents[1]


def _account_snapshot() -> dict:
    return json.loads((ROOT / "reports/local_account.json").read_text(encoding="utf-8"))


def test_overview_returns_real_metrics(client: TestClient) -> None:
    d = client.get("/api/overview").json()
    m = d["metrics"]
    # 与落盘报告实时比对，避免改进策略后测试因硬编码旧指标而失效
    expected = json.loads((ROOT / "reports/metrics.json").read_text(encoding="utf-8"))
    assert m["n_windows"] == expected["n_windows"]
    assert abs(m["annualized_return"] - expected["annualized_return"]) < 1e-9
    assert abs(m["rank_ic"] - expected["rank_ic"]) < 1e-9
    assert len(d["equity"]["dates"]) > 100
    assert d["account"]["n_positions"] == len(_account_snapshot()["positions"])
    assert d["system"]["mode"] == "本地模拟（PaperBroker）"


def test_backtest_report_and_benchmark_yearly(client: TestClient) -> None:
    d = client.get("/api/backtest").json()
    assert "回测报告" in d["report"]
    assert d["metrics"]["yearly_benchmark"]["2024"] == pytest.approx(0.2186)


def test_account_positions_have_market_values(client: TestClient) -> None:
    d = client.get("/api/account").json()
    positions = d["positions"]
    assert len(positions) == len(_account_snapshot()["positions"])
    assert all("last_price" in p and "pnl" in p for p in positions)
    assert d["snapshot"]["total_asset"] > 0


def test_ledger_and_signals_are_real(client: TestClient) -> None:
    ledger = client.get("/api/ledger").json()
    assert len(ledger["orders"]) == _account_snapshot()["n_orders"]
    assert all(o["status"] == "filled" for o in ledger["orders"])
    signals = client.get("/api/signals").json()["items"]
    assert len(signals) >= 1
    assert all(len(s["checksum"]) == 12 for s in signals)


def test_run_status_has_required_keys(client: TestClient) -> None:
    d = client.get("/api/run/status").json()
    for key in ("running", "started_at", "finished_at", "returncode", "command", "log"):
        assert key in d


def test_run_rejects_unknown_action(client: TestClient) -> None:
    r = client.post("/api/run", json={"action": "rm -rf /"})
    assert r.status_code == 400
    assert "不支持" in r.json()["detail"]


def test_missing_optional_artifacts_degrade_gracefully(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """基准文件或信号目录缺失时接口必须降级，不能 500。"""
    monkeypatch.setattr(web_app, "SIGNALS", tmp_path / "no_signals")
    r = client.get("/api/signals")
    assert r.status_code == 200
    assert r.json()["items"] == []

    reports = tmp_path / "reports"
    reports.mkdir()
    shutil.copy(web_app.REPORTS / "daily_returns.parquet", reports / "daily_returns.parquet")
    monkeypatch.setattr(web_app, "REPORTS", reports)
    eq = web_app._equity_series()
    assert eq["dates"]
    assert len(eq["strategy"]) == len(eq["benchmark"])


def test_index_page_served(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "本地控制台" in r.text
    assert "/static/app.js" in r.text
