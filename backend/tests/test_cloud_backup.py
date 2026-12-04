import base64
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import Database
from app.main import app
from app.services.bot_trader import AutonomousBotTraderService
from app.services.cloud_backup import GitHubCloudBackupService
from app.services.notifications import NotificationService


class _SilentNotifier(NotificationService):
    def dispatch(self, title, message, level="info", category="SYSTEM", ticker=None, persist_alert=True):
        return {"telegram": False, "discord": False, "errors": []}


def test_export_strips_secrets_and_restores_across_fresh_deploy_db(tmp_path: Path):
    # 1. Source DB (before Render redeploy)
    db1 = Database(db_path=tmp_path / "before_deploy.db")
    db1.init_schema()
    bot1 = AutonomousBotTraderService(database=db1, notifier=_SilentNotifier(db1))
    bot1.update_config({"enabled": True, "trailing_ma_mode": "SMA20", "slippage_fee_pct": 0.2})

    # Open a Bot position
    cand = {
        "ticker": "NVDA",
        "asset_type": "stock",
        "price": 101.0,
        "score": 84.0,
        "status": "BREAKOUT",
        "trend_template": {"passed": True, "passed_count": 8, "relative_strength": {"rs_rating": 95}},
        "vcp": {
            "detected": True,
            "breakout_signal": True,
            "pivot_price": 100.0,
            "distance_to_pivot_pct": 1.0,
            "last_contraction_low": 96.0,
            "tight_low": 96.0,
            "contraction_count": 3,
            "contractions_pct": [20.0, 9.5, 4.0],
            "breakout_volume_ratio": 2.3,
        },
        "trade_plan": {"entry_pivot": 100.0, "technical_stop_price": 95.52, "technical_stop_pct": 4.48},
    }
    res = bot1.evaluate_and_execute_candidate(
        cand,
        {"color": "green", "regime": "RISK_ON", "label": "Verde"},
        1.10,
        fundamentals_override={"earnings_within_14d": False},
        news_override={"sentiment_summary": {"overall": "Positivo", "average_score": 0.3, "negative": 0}, "items": []},
        projected_vol_override=2.3,
    )
    assert res["status"] == "opened"

    # Store both sensitive & non-sensitive keys in app_state + a custom price alert
    db1.set_state("telegram_bot_token", "SUPER-SECRET-TG-TOKEN")
    db1.set_state("gemini_api_key", "SUPER-SECRET-GEMINI-KEY")
    db1.set_state("discord_webhook_url", "https://discord.com/api/webhooks/secret")
    db1.set_state("last_macro_regime", "RISK_ON")
    db1.create_price_alert("BTC-USD", "ABOVE", 105000.0, "Rompimento histórico")

    svc1 = GitHubCloudBackupService(database=db1, token="ghp_test", repo="owner/repo")
    snap, h1 = svc1.export_state_snapshot()
    raw_json = json.dumps(snap)

    # Secrets MUST NEVER appear in exported JSON!
    assert "SUPER-SECRET-TG-TOKEN" not in raw_json
    assert "SUPER-SECRET-GEMINI-KEY" not in raw_json
    assert "discord.com/api/webhooks/secret" not in raw_json
    assert "RISK_ON" in raw_json

    # 2. Simulate brand-new ephemeral Render container DB (empty SQLite)
    db2 = Database(db_path=tmp_path / "after_deploy.db")
    db2.init_schema()
    svc2 = GitHubCloudBackupService(database=db2, token="ghp_test", repo="owner/repo")
    assert svc2._is_local_db_fresh() is True

    counts = svc2.import_state_snapshot(snap)
    assert counts["bot_positions"] == 1
    assert counts["price_alerts"] == 1
    assert svc2._is_local_db_fresh() is False

    bot2 = AutonomousBotTraderService(database=db2, notifier=_SilentNotifier(db2))
    dash2 = bot2.get_dashboard()
    assert dash2["config"]["enabled"] is True
    assert dash2["config"]["trailing_ma_mode"] == "SMA20"
    assert dash2["config"]["slippage_fee_pct"] == pytest.approx(0.2, rel=1e-4)
    assert len(dash2["open_positions"]) == 1
    assert dash2["open_positions"][0]["ticker"] == "NVDA"
    assert db2.get_state("last_macro_regime") == "RISK_ON"
    assert len(db2.list_price_alerts(only_active=True)) == 1


def test_github_api_orphan_branch_sync_dedup_and_restore(tmp_path: Path, monkeypatch):
    """Mocks GitHub REST API in-memory to verify orphan branch creation, SHA dedup, updates & fresh restore."""
    remote_store: dict = {"branch_exists": False, "content": None, "sha": None, "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()
        remote_store["calls"].append((method, path))

        if method == "GET" and path == "/repos/owner/repo/contents/state_backup.json":
            if not remote_store["branch_exists"] or remote_store["content"] is None:
                return httpx.Response(404, json={"message": "Not Found"})
            b64 = base64.b64encode(remote_store["content"].encode("utf-8")).decode("ascii")
            return httpx.Response(200, json={"sha": remote_store["sha"], "content": b64})

        if method == "GET" and path == "/repos/owner/repo/git/ref/heads/state-backup":
            if not remote_store["branch_exists"]:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"ref": "refs/heads/state-backup", "object": {"sha": "commit-1"}})

        if method == "POST" and path == "/repos/owner/repo/git/blobs":
            body = json.loads(request.content.decode("utf-8"))
            remote_store["content"] = body["content"]
            remote_store["sha"] = "blob-sha-1"
            return httpx.Response(201, json={"sha": "blob-sha-1"})

        if method == "POST" and path == "/repos/owner/repo/git/trees":
            return httpx.Response(201, json={"sha": "tree-sha-1"})

        if method == "POST" and path == "/repos/owner/repo/git/commits":
            body = json.loads(request.content.decode("utf-8"))
            assert body["parents"] == []  # MUST be an orphan commit!
            return httpx.Response(201, json={"sha": "commit-sha-1"})

        if method == "POST" and path == "/repos/owner/repo/git/refs":
            body = json.loads(request.content.decode("utf-8"))
            assert body["ref"] == "refs/heads/state-backup"
            remote_store["branch_exists"] = True
            return httpx.Response(201, json={"ref": body["ref"]})

        if method == "PUT" and path == "/repos/owner/repo/contents/state_backup.json":
            body = json.loads(request.content.decode("utf-8"))
            assert body["branch"] == "state-backup"
            remote_store["content"] = base64.b64decode(body["content"]).decode("utf-8")
            remote_store["sha"] = "blob-sha-2"
            return httpx.Response(200, json={"content": {"sha": "blob-sha-2"}})

        return httpx.Response(500, json={"error": f"Unexpected {method} {path}"})

    transport = httpx.MockTransport(handler)
    orig_client = httpx.Client

    def _patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("app.services.cloud_backup.httpx.Client", _patched_client)

    # DB 1: mutate config -> sync creates orphan branch!
    db1 = Database(db_path=tmp_path / "node1.db")
    db1.init_schema()
    bot1 = AutonomousBotTraderService(database=db1, notifier=_SilentNotifier(db1))
    bot1.update_config({"enabled": True, "cooldown_days": 7})

    svc1 = GitHubCloudBackupService(database=db1, token="ghp_fake", repo="owner/repo", branch="state-backup")
    r1 = svc1.sync_to_cloud(reason="initial", force=False, allow_in_test=True)
    assert r1["status"] == "ok"
    assert r1["synced"] is True
    assert remote_store["branch_exists"] is True

    # Calling sync again with NO changes -> 0 HTTP requests!
    calls_before = len(remote_store["calls"])
    r2 = svc1.sync_to_cloud(reason="noop", force=False, allow_in_test=True)
    assert r2["status"] == "unchanged"
    assert len(remote_store["calls"]) == calls_before

    # Mutate again -> PUT update on existing branch!
    bot1.update_config({"trailing_ma_mode": "SMA20"})
    r3 = svc1.sync_to_cloud(reason="update_ma", force=False, allow_in_test=True)
    assert r3["status"] == "ok"
    assert ("PUT", "/repos/owner/repo/contents/state_backup.json") in remote_store["calls"]

    # DB 2 (fresh container after deploy) -> auto restores EVERYTHING from GitHub!
    db2 = Database(db_path=tmp_path / "node2.db")
    db2.init_schema()
    svc2 = GitHubCloudBackupService(database=db2, token="ghp_fake", repo="owner/repo", branch="state-backup")
    r_rest = svc2.restore_from_cloud(force=False, allow_in_test=True)
    assert r_rest["status"] == "ok"
    assert r_rest["restored"] is True

    bot2 = AutonomousBotTraderService(database=db2, notifier=_SilentNotifier(db2))
    cfg2 = bot2.get_config()
    assert cfg2["enabled"] == 1
    assert cfg2["cooldown_days"] == 7
    assert cfg2["trailing_ma_mode"] == "SMA20"


def test_backup_endpoints_require_admin_password(monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr(settings, "admin_password", "top-secret")
    monkeypatch.setattr(settings, "app_access_password", "")

    assert client.post("/api/bot/backup/sync").status_code == 403
    assert client.post("/api/bot/backup/restore").status_code == 403
