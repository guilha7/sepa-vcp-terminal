import base64
import hashlib
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.config import settings
from app.database import Database, db as default_db

logger = logging.getLogger(__name__)

# Tables persisted across Render Free ephemeral container restarts / redeploys
BACKUP_TABLES = (
    "bot_config",
    "bot_positions",
    "bot_trades_history",
    "bot_equity_history",
    "bot_decision_log",
    "paper_positions",
    "price_alerts",
    "watchlist",
    "app_state",
)

# Never store API keys / tokens / passwords inside the backup JSON (those stay in Render env vars)
SENSITIVE_APP_STATE_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "api_key",
    "webhook",
)


def _is_sensitive_state_key(key: str) -> bool:
    low = (key or "").lower()
    return any(frag in low for frag in SENSITIVE_APP_STATE_FRAGMENTS)


def _sanitize_app_state_row(row: dict[str, Any]) -> dict[str, Any]:
    """Strip any nested secret keys (e.g. legacy gemini_api_key inside user_settings_json) before backup/restore."""
    out = dict(row)
    if str(out.get("key") or "") == "user_settings_json" and isinstance(out.get("value"), str):
        try:
            parsed = json.loads(out["value"])
            if isinstance(parsed, dict):
                cleaned = {k: v for k, v in parsed.items() if not _is_sensitive_state_key(str(k))}
                out["value"] = json.dumps(cleaned)
        except Exception:
            pass
    return out


def _is_pytest_running() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)


class GitHubCloudBackupService:
    """
    Zero-cost SQLite state persistence across Render Free deploys using an isolated
    orphan branch (`state-backup`) in the user's own GitHub repository via REST API.

    - Zero extra accounts or paid databases
    - Never touches `main` -> never triggers Render redeploy loops or git merge conflicts
    - Automatically strips secret keys/tokens from `app_state`
    - Debounced non-blocking background saves + synchronous flush on graceful shutdown
    - Automatic startup restore when running on a freshly booted ephemeral container
    """

    def __init__(
        self,
        database: Database = default_db,
        token: Optional[str] = None,
        repo: Optional[str] = None,
        branch: Optional[str] = None,
        file_path: Optional[str] = None,
        api_base: str = "https://api.github.com",
    ):
        self.db = database
        self._token_override = token
        self._repo_override = repo
        self._branch_override = branch
        self._path_override = file_path
        self.api_base = api_base.rstrip("/")

        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._pending_reason: Optional[str] = None
        self._last_payload_hash: Optional[str] = None
        self._last_remote_sha: Optional[str] = None
        self._last_backup_at: Optional[float] = None
        self._last_restore_at: Optional[float] = None
        self._last_status: str = "idle"
        self._last_error: str = ""

    # ------------------------------------------------------------------
    # Dynamic configuration helpers (read env/settings at call time)
    # ------------------------------------------------------------------
    @property
    def token(self) -> str:
        val = self._token_override if self._token_override is not None else settings.github_backup_token
        return (val or "").strip()

    @property
    def repo(self) -> str:
        val = self._repo_override if self._repo_override is not None else settings.github_backup_repo
        return (val or "").strip().strip("/")

    @property
    def branch(self) -> str:
        val = self._branch_override if self._branch_override is not None else settings.github_backup_branch
        return (val or "state-backup").strip()

    @property
    def file_path(self) -> str:
        val = self._path_override if self._path_override is not None else settings.github_backup_path
        return (val or "state_backup.json").strip().lstrip("/")

    def is_configured(self) -> bool:
        return bool(self.token and self.repo and "/" in self.repo)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "sepa-vcp-terminal-cloud-backup",
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "configured": self.is_configured(),
                "repo": self.repo if self.is_configured() else "",
                "branch": self.branch,
                "path": self.file_path,
                "last_backup_at": self._last_backup_at,
                "last_restore_at": self._last_restore_at,
                "last_status": self._last_status,
                "last_error": self._last_error,
                "pending_sync": self._timer is not None,
            }

    # ------------------------------------------------------------------
    # SQLite Snapshot Export / Atomic Restore
    # ------------------------------------------------------------------
    def _is_local_db_fresh(self) -> bool:
        """Returns True if local SQLite looks like a freshly booted ephemeral container with no user/bot activity."""
        with self.db.connect() as conn:
            bot_pos = conn.execute("SELECT COUNT(*) FROM bot_positions").fetchone()[0]
            bot_hist = conn.execute("SELECT COUNT(*) FROM bot_trades_history").fetchone()[0]
            paper_cnt = conn.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0]
            alerts_cnt = conn.execute("SELECT COUNT(*) FROM price_alerts").fetchone()[0]
            cfg_rows = [dict(r) for r in conn.execute("SELECT * FROM bot_config").fetchall()]

        if bot_pos > 0 or bot_hist > 0 or paper_cnt > 0 or alerts_cnt > 0:
            return False
        for cfg in cfg_rows:
            if cfg.get("last_cycle_at") is not None or int(cfg.get("enabled") or 0) == 1:
                return False
            if abs(float(cfg.get("cash_eur", 500.0)) - float(cfg.get("initial_capital_eur", 500.0))) > 0.01:
                return False
        return True

    def export_state_snapshot(self) -> tuple[dict[str, Any], str]:
        """Exports all persistent tables as a JSON-serializable dict + deterministic SHA256 hash of table contents."""
        tables_data: dict[str, list[dict[str, Any]]] = {}
        with self.db.connect() as conn:
            for tbl in BACKUP_TABLES:
                if tbl == "bot_decision_log":
                    rows = conn.execute(
                        "SELECT * FROM bot_decision_log ORDER BY created_at DESC LIMIT 800"
                    ).fetchall()
                    tables_data[tbl] = [dict(r) for r in reversed(rows)]
                elif tbl == "app_state":
                    rows = conn.execute("SELECT * FROM app_state ORDER BY key ASC").fetchall()
                    tables_data[tbl] = [
                        _sanitize_app_state_row(dict(r))
                        for r in rows
                        if not _is_sensitive_state_key(str(r["key"]))
                    ]
                else:
                    rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
                    tables_data[tbl] = [dict(r) for r in rows]

        canonical_tables_json = json.dumps(tables_data, sort_keys=True, separators=(",", ":"), default=str)
        content_hash = hashlib.sha256(canonical_tables_json.encode("utf-8")).hexdigest()

        snapshot = {
            "schema_version": 1,
            "exported_at_utc": datetime.now(timezone.utc).isoformat(),
            "content_hash": content_hash,
            "tables": tables_data,
        }
        return snapshot, content_hash

    def import_state_snapshot(self, snapshot: dict[str, Any]) -> dict[str, int]:
        """Atomically restores tables from a snapshot dict using live PRAGMA table_info column intersection."""
        tables = snapshot.get("tables")
        if not isinstance(tables, dict):
            raise ValueError("Snapshot inválido: chave 'tables' em falta.")

        restored_counts: dict[str, int] = {}
        with self.db.connect() as conn:
            for tbl in BACKUP_TABLES:
                rows = tables.get(tbl)
                if rows is None or not isinstance(rows, list):
                    continue

                live_cols = [
                    r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                ]
                if not live_cols:
                    continue
                live_col_set = set(live_cols)

                if tbl == "app_state":
                    # Upsert non-secret keys only (never wipe local/env runtime secrets)
                    cnt = 0
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        k = str(row.get("key") or "")
                        if not k or _is_sensitive_state_key(k):
                            continue
                        safe_row = _sanitize_app_state_row(row)
                        cols = [c for c in safe_row.keys() if c in live_col_set]
                        if not cols:
                            continue
                        placeholders = ", ".join("?" for _ in cols)
                        col_sql = ", ".join(cols)
                        conn.execute(
                            f"INSERT OR REPLACE INTO {tbl} ({col_sql}) VALUES ({placeholders})",
                            [safe_row[c] for c in cols],
                        )
                        cnt += 1
                    restored_counts[tbl] = cnt
                    continue

                # Protect default watchlist from being wiped if an older/empty snapshot carries watchlist=[]
                if tbl == "watchlist" and len(rows) == 0:
                    restored_counts[tbl] = 0
                    continue

                # Replace table contents transactionally (upgrade legacy single-bot rows seamlessly to 'minervini')
                conn.execute(f"DELETE FROM {tbl}")
                cnt = 0
                is_bot_tbl = tbl in (
                    "bot_config",
                    "bot_positions",
                    "bot_trades_history",
                    "bot_equity_history",
                    "bot_decision_log",
                )
                for raw_row in rows:
                    if not isinstance(raw_row, dict):
                        continue
                    row = dict(raw_row)
                    if is_bot_tbl and "bot_id" in live_col_set and not row.get("bot_id"):
                        row["bot_id"] = "minervini"
                    cols = [c for c in row.keys() if c in live_col_set]
                    if not cols:
                        continue
                    placeholders = ", ".join("?" for _ in cols)
                    col_sql = ", ".join(cols)
                    conn.execute(
                        f"INSERT OR REPLACE INTO {tbl} ({col_sql}) VALUES ({placeholders})",
                        [row[c] for c in cols],
                    )
                    cnt += 1
                restored_counts[tbl] = cnt

            # Guarantee all 6 bot_config rows exist even if restoring a legacy 1-bot or 4-bot snapshot
            now_seed = time.time()
            for bid, cap, max_p, max_st, tr_ma, part_pct, min_sc, max_cr, max_pu, max_tu in (
                ("minervini", 500.0, 7, 7.0, "EMA10", 50.0, 65.0, 3, 1, 7),
                ("qullamaggie", 500.0, 7, 7.5, "SMA10", 50.0, 50.0, 3, 1, 7),
                ("institucional", 500.0, 7, 7.0, "EMA10_2D", 50.0, 55.0, 3, 1, 7),
                ("weinstein_squeeze", 500.0, 7, 7.0, "SMA50", 50.0, 55.0, 3, 1, 7),
                ("connors_rsi2", 1000.0, 7, 12.0, "SMA5", 100.0, 40.0, 3, 1, 7),
                ("turtle_pyramid", 1000.0, 6, 20.0, "DONCHIAN10", 100.0, 40.0, 4, 4, 12),
            ):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO bot_config (
                        bot_id, enabled, initial_capital_eur, cash_eur, max_positions, max_stop_pct,
                        slippage_fee_pct, trailing_ma_mode, partial_exit_pct, cooldown_days,
                        min_vcp_score, max_positions_per_sector, max_crypto_positions,
                        rsi2_threshold, connors_pure_no_stop, max_hold_days,
                        risk_per_unit_pct, max_pyramid_units, max_total_units, turtle_system_mode,
                        updated_at
                    ) VALUES (?, 0, ?, ?, ?, ?, 0.15, ?, ?, 5, ?, 2, ?, 10.0, 0, 0, 2.0, ?, ?, 'S1', ?)
                    """,
                    (bid, cap, cap, max_p, max_st, tr_ma, part_pct, min_sc, max_cr, max_pu, max_tu, now_seed),
                )

            # Normalize non-Turtle pyramid defaults even when restoring an older backup snapshot
            conn.execute(
                """
                UPDATE bot_config
                SET max_pyramid_units = 1, max_total_units = max_positions
                WHERE bot_id != 'turtle_pyramid'
                  AND (max_pyramid_units != 1 OR max_total_units != max_positions)
                """
            )
            conn.execute(
                """
                UPDATE bot_positions
                SET max_pyramid_units = 1
                WHERE bot_id != 'turtle_pyramid' AND max_pyramid_units != 1
                """
            )

        return restored_counts

    # ------------------------------------------------------------------
    # GitHub REST API I/O (Isolated Orphan Branch `state-backup`)
    # ------------------------------------------------------------------
    def _fetch_remote_snapshot(self, client: httpx.Client) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        """Fetches (snapshot_dict, file_sha) from GitHub Contents API, or (None, None) if missing."""
        url = f"{self.api_base}/repos/{self.repo}/contents/{self.file_path}"
        resp = client.get(url, headers=self._headers(), params={"ref": self.branch})
        if resp.status_code == 404:
            return None, None
        resp.raise_for_status()
        data = resp.json()
        sha = data.get("sha")
        raw_b64 = data.get("content") or ""
        if raw_b64:
            decoded = base64.b64decode(raw_b64).decode("utf-8")
            return json.loads(decoded), sha
        # Handle files >1MB where GitHub omits inline `content` and returns `download_url`
        dl_url = data.get("download_url")
        if dl_url:
            raw_resp = client.get(dl_url, headers=self._headers())
            raw_resp.raise_for_status()
            return raw_resp.json(), sha
        return None, sha

    def _create_orphan_branch_with_file(self, client: httpx.Client, json_str: str, message: str) -> Optional[str]:
        """Creates an orphan branch containing ONLY `state_backup.json` so `main` is never touched."""
        headers = self._headers()
        base = f"{self.api_base}/repos/{self.repo}/git"

        r_blob = client.post(f"{base}/blobs", headers=headers, json={"content": json_str, "encoding": "utf-8"})
        r_blob.raise_for_status()
        blob_sha = r_blob.json()["sha"]

        r_tree = client.post(
            f"{base}/trees",
            headers=headers,
            json={"tree": [{"path": self.file_path, "mode": "100644", "type": "blob", "sha": blob_sha}]},
        )
        r_tree.raise_for_status()
        tree_sha = r_tree.json()["sha"]

        r_commit = client.post(
            f"{base}/commits",
            headers=headers,
            json={"message": message, "tree": tree_sha, "parents": []},
        )
        r_commit.raise_for_status()
        commit_sha = r_commit.json()["sha"]

        r_ref = client.post(
            f"{base}/refs",
            headers=headers,
            json={"ref": f"refs/heads/{self.branch}", "sha": commit_sha},
        )
        r_ref.raise_for_status()
        return blob_sha

    def _push_json_to_github(self, client: httpx.Client, json_str: str, message: str) -> str:
        """Uploads `json_str` to the dedicated backup branch, creating the orphan branch automatically if needed."""
        headers = self._headers()
        contents_url = f"{self.api_base}/repos/{self.repo}/contents/{self.file_path}"
        b64_content = base64.b64encode(json_str.encode("utf-8")).decode("ascii")

        # 1. Determine current file SHA (and whether branch exists)
        remote_sha = self._last_remote_sha
        if not remote_sha:
            r_get = client.get(contents_url, headers=headers, params={"ref": self.branch})
            if r_get.status_code == 200:
                remote_sha = r_get.json().get("sha")
            elif r_get.status_code == 404:
                # Check if branch itself exists
                r_ref = client.get(f"{self.api_base}/repos/{self.repo}/git/ref/heads/{self.branch}", headers=headers)
                if r_ref.status_code == 404:
                    new_sha = self._create_orphan_branch_with_file(client, json_str, message)
                    return new_sha or ""
                if r_ref.status_code != 200:
                    r_ref.raise_for_status()
            else:
                r_get.raise_for_status()

        # 2. PUT update (retry once on 409/422 SHA mismatch)
        for attempt in range(2):
            payload: dict[str, Any] = {
                "message": message,
                "content": b64_content,
                "branch": self.branch,
            }
            if remote_sha:
                payload["sha"] = remote_sha

            r_put = client.put(contents_url, headers=headers, json=payload)
            if r_put.status_code in (200, 201):
                return (r_put.json().get("content") or {}).get("sha") or ""
            if r_put.status_code in (409, 422) and attempt == 0:
                # Refresh remote SHA and retry cleanly
                r_refresh = client.get(contents_url, headers=headers, params={"ref": self.branch})
                if r_refresh.status_code == 200:
                    remote_sha = r_refresh.json().get("sha")
                    continue
            r_put.raise_for_status()

        return remote_sha or ""

    # ------------------------------------------------------------------
    # Public Lifecycle Methods
    # ------------------------------------------------------------------
    def restore_from_cloud(self, force: bool = False, allow_in_test: bool = False) -> dict[str, Any]:
        """Restores SQLite state from GitHub backup branch (on startup only when DB is fresh, or always if force=True)."""
        if not self.is_configured():
            return {"status": "not_configured", "restored": False}
        if _is_pytest_running() and not allow_in_test:
            return {"status": "skipped_test", "restored": False}
        if not force and not self._is_local_db_fresh():
            logger.info("[CloudBackup] Base local já contém dados ativos; restauro automático ignorado.")
            return {"status": "skipped_non_empty", "restored": False}

        try:
            with httpx.Client(timeout=15.0) as client:
                snap, sha = self._fetch_remote_snapshot(client)
            if not snap:
                logger.info("[CloudBackup] Nenhum backup anterior encontrado em %s (%s).", self.repo, self.branch)
                with self._lock:
                    self._last_status = "no_remote_backup"
                    self._last_error = ""
                return {"status": "empty_remote", "restored": False}

            counts = self.import_state_snapshot(snap)
            _, new_hash = self.export_state_snapshot()
            now = time.time()
            with self._lock:
                self._last_remote_sha = sha
                self._last_payload_hash = new_hash
                self._last_restore_at = now
                self._last_status = "restored"
                self._last_error = ""

            logger.info(
                "[CloudBackup] Estado restaurado de %s@%s: %d posições bot, %d trades bot, %d trades paper, %d alertas.",
                self.repo,
                self.branch,
                counts.get("bot_positions", 0),
                counts.get("bot_trades_history", 0),
                counts.get("paper_positions", 0),
                counts.get("price_alerts", 0),
            )
            return {
                "status": "ok",
                "restored": True,
                "counts": counts,
                "exported_at_utc": snap.get("exported_at_utc"),
            }
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.warning("[CloudBackup] Falha no restauro cloud: %s", err_msg)
            with self._lock:
                self._last_status = "restore_error"
                self._last_error = err_msg[:220]
            return {"status": "error", "restored": False, "error": err_msg}

    def restore_on_startup(self) -> dict[str, Any]:
        return self.restore_from_cloud(force=False, allow_in_test=False)

    def sync_to_cloud(
        self,
        reason: str = "auto",
        force: bool = False,
        allow_in_test: bool = False,
    ) -> dict[str, Any]:
        """Exports current SQLite state and pushes it to GitHub ONLY if contents changed (or force=True)."""
        if not self.is_configured():
            return {"status": "not_configured", "synced": False}
        if _is_pytest_running() and not allow_in_test:
            return {"status": "skipped_test", "synced": False}

        try:
            snapshot, content_hash = self.export_state_snapshot()
            with self._lock:
                if not force and self._last_payload_hash == content_hash:
                    return {"status": "unchanged", "synced": False, "content_hash": content_hash}

            json_str = json.dumps(snapshot, indent=2, ensure_ascii=False, default=str)
            commit_msg = f"chore(backup): sync state [{reason}]"

            with httpx.Client(timeout=15.0) as client:
                new_sha = self._push_json_to_github(client, json_str, commit_msg)

            now = time.time()
            with self._lock:
                self._last_payload_hash = content_hash
                if new_sha:
                    self._last_remote_sha = new_sha
                self._last_backup_at = now
                self._last_status = "synced"
                self._last_error = ""

            logger.info("[CloudBackup] Backup cloud guardado em %s@%s (%s).", self.repo, self.branch, reason)
            return {"status": "ok", "synced": True, "content_hash": content_hash, "backup_at": now}
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.warning("[CloudBackup] Falha ao guardar backup cloud (%s): %s", reason, err_msg)
            with self._lock:
                self._last_status = "sync_error"
                self._last_error = err_msg[:220]
            return {"status": "error", "synced": False, "error": err_msg}

    def schedule_sync(self, reason: str = "mutation", delay_seconds: float = 6.0) -> None:
        """Schedules a debounced non-blocking background backup to GitHub."""
        if not self.is_configured() or _is_pytest_running():
            return

        def _run():
            with self._lock:
                self._timer = None
                run_reason = self._pending_reason or reason
                self._pending_reason = None
            self.sync_to_cloud(reason=run_reason, force=False)

        with self._lock:
            self._pending_reason = reason
            if self._timer is not None:
                self._timer.cancel()
            t = threading.Timer(delay_seconds, _run)
            t.daemon = True
            self._timer = t
            t.start()

    def flush_pending_sync(self) -> None:
        """Synchronously flushes any pending backup during graceful server shutdown (e.g. Render deploy SIGTERM)."""
        if not self.is_configured() or _is_pytest_running():
            return
        with self._lock:
            had_timer = self._timer is not None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            reason = self._pending_reason or "shutdown"
            self._pending_reason = None
        if had_timer:
            self.sync_to_cloud(reason=f"{reason}_shutdown", force=False)


cloud_backup_service = GitHubCloudBackupService()
