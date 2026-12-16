import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from app.config import DEFAULT_CRYPTO_UNIVERSE, DEFAULT_STOCK_UNIVERSE, settings

_DB_LOCK = threading.RLock()


class Database:
    """Thread-safe SQLite storage for TTL cache, scans, watchlists, paper trading, alerts, and vision history."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else settings.resolved_db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self):
        with _DB_LOCK:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cache_entries (
                    key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cache_expires ON cache_entries(expires_at);

                CREATE TABLE IF NOT EXISTS watchlist (
                    ticker TEXT PRIMARY KEY,
                    asset_type TEXT NOT NULL CHECK(asset_type IN ('stock', 'crypto')),
                    enabled INTEGER NOT NULL DEFAULT 1,
                    added_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scan_results (
                    ticker TEXT PRIMARY KEY,
                    asset_type TEXT NOT NULL,
                    score REAL NOT NULL,
                    stage2_passed INTEGER NOT NULL,
                    vcp_detected INTEGER NOT NULL,
                    breakout_signal INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    scanned_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_scan_score ON scan_results(score DESC);

                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    asset_type TEXT NOT NULL DEFAULT 'stock',
                    entry_price REAL NOT NULL,
                    quantity REAL NOT NULL,
                    capital_allocated REAL NOT NULL,
                    stop_loss_pct REAL NOT NULL,
                    stop_loss_price REAL NOT NULL,
                    target_2r REAL NOT NULL,
                    target_3r REAL NOT NULL,
                    current_price REAL NOT NULL,
                    exit_price REAL,
                    pnl_eur REAL NOT NULL DEFAULT 0.0,
                    pnl_pct REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    notes TEXT DEFAULT '',
                    opened_at REAL NOT NULL,
                    closed_at REAL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_paper_status ON paper_positions(status);

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    ticker TEXT,
                    message TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    read INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS vision_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT,
                    provider TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS price_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    condition TEXT NOT NULL CHECK(condition IN ('ABOVE', 'BELOW')),
                    target_price REAL NOT NULL,
                    notes TEXT DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    triggered INTEGER NOT NULL DEFAULT 0,
                    triggered_price REAL,
                    triggered_at REAL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_price_alerts_active ON price_alerts(active, triggered);

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_config (
                    bot_id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    initial_capital_eur REAL NOT NULL DEFAULT 500.0,
                    cash_eur REAL NOT NULL DEFAULT 500.0,
                    max_positions INTEGER NOT NULL DEFAULT 7,
                    max_stop_pct REAL NOT NULL DEFAULT 7.0,
                    slippage_fee_pct REAL NOT NULL DEFAULT 0.15,
                    trailing_ma_mode TEXT NOT NULL DEFAULT 'EMA10',
                    partial_exit_pct REAL NOT NULL DEFAULT 50.0,
                    cooldown_days INTEGER NOT NULL DEFAULT 5,
                    min_vcp_score REAL NOT NULL DEFAULT 65.0,
                    allow_red_macro_test_mode INTEGER NOT NULL DEFAULT 0,
                    max_positions_per_sector INTEGER NOT NULL DEFAULT 2,
                    max_crypto_positions INTEGER NOT NULL DEFAULT 3,
                    last_cycle_at REAL,
                    last_stock_cycle_at REAL,
                    last_crypto_cycle_at REAL,
                    last_monitor_at REAL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    ticker TEXT NOT NULL,
                    asset_type TEXT NOT NULL CHECK(asset_type IN ('stock', 'crypto')),
                    setup_type TEXT NOT NULL DEFAULT 'VCP',
                    currency TEXT NOT NULL DEFAULT 'USD',
                    fx_rate_eurusd REAL NOT NULL DEFAULT 1.0,
                    entry_price REAL NOT NULL,
                    raw_entry_price REAL NOT NULL,
                    entry_cost_eur REAL NOT NULL,
                    fees_eur REAL NOT NULL DEFAULT 0.0,
                    quantity REAL NOT NULL,
                    initial_quantity REAL NOT NULL,
                    allocated_eur REAL NOT NULL,
                    initial_stop_price REAL NOT NULL,
                    current_stop_price REAL NOT NULL,
                    initial_risk_pct REAL NOT NULL,
                    initial_risk_eur REAL NOT NULL,
                    target_2r_price REAL NOT NULL,
                    current_price REAL NOT NULL,
                    partial_2r_taken INTEGER NOT NULL DEFAULT 0,
                    partial_2r_price REAL,
                    partial_2r_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    partial_2r_proceeds_eur REAL NOT NULL DEFAULT 0.0,
                    partial_2r_at REAL,
                    breakeven_price REAL NOT NULL,
                    trailing_ma_value REAL,
                    hold_8w_rule_active INTEGER NOT NULL DEFAULT 0,
                    consecutive_ma_closes_below INTEGER NOT NULL DEFAULT 0,
                    last_trailing_check_date TEXT DEFAULT '',
                    unrealized_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    unrealized_pnl_pct REAL NOT NULL DEFAULT 0.0,
                    vcp_score REAL NOT NULL DEFAULT 0.0,
                    priority_score REAL NOT NULL DEFAULT 0.0,
                    sector TEXT NOT NULL DEFAULT 'Outro',
                    macro_regime TEXT NOT NULL DEFAULT '',
                    entry_reason TEXT NOT NULL DEFAULT '',
                    entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    opened_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(bot_id, ticker)
                );

                CREATE TABLE IF NOT EXISTS bot_trades_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    ticker TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    setup_type TEXT NOT NULL DEFAULT 'VCP',
                    currency TEXT NOT NULL DEFAULT 'USD',
                    fx_rate_eurusd REAL NOT NULL DEFAULT 1.0,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    initial_quantity REAL NOT NULL,
                    allocated_eur REAL NOT NULL,
                    initial_stop_price REAL NOT NULL,
                    initial_risk_pct REAL NOT NULL,
                    target_2r_price REAL NOT NULL,
                    partial_2r_taken INTEGER NOT NULL DEFAULT 0,
                    partial_2r_price REAL,
                    partial_2r_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    hold_8w_rule_active INTEGER NOT NULL DEFAULT 0,
                    net_pnl_eur REAL NOT NULL,
                    net_pnl_pct REAL NOT NULL,
                    fees_eur REAL NOT NULL DEFAULT 0.0,
                    r_multiple REAL NOT NULL DEFAULT 0.0,
                    exit_type TEXT NOT NULL,
                    exit_reason TEXT NOT NULL DEFAULT '',
                    duration_hours REAL NOT NULL DEFAULT 0.0,
                    vcp_score REAL NOT NULL DEFAULT 0.0,
                    priority_score REAL NOT NULL DEFAULT 0.0,
                    sector TEXT NOT NULL DEFAULT 'Outro',
                    macro_regime TEXT NOT NULL DEFAULT '',
                    entry_reason TEXT NOT NULL DEFAULT '',
                    entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    opened_at REAL NOT NULL,
                    closed_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bot_trades_closed ON bot_trades_history(closed_at DESC);

                CREATE TABLE IF NOT EXISTS bot_equity_history (
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    date TEXT NOT NULL,
                    equity_eur REAL NOT NULL,
                    cash_eur REAL NOT NULL,
                    invested_eur REAL NOT NULL,
                    open_positions INTEGER NOT NULL DEFAULT 0,
                    cumulative_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (bot_id, date)
                );

                CREATE TABLE IF NOT EXISTS bot_decision_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    ticker TEXT NOT NULL,
                    asset_type TEXT NOT NULL DEFAULT 'stock',
                    decision TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    macro_regime TEXT DEFAULT '',
                    price REAL,
                    pivot_price REAL,
                    technical_stop_pct REAL,
                    vcp_score REAL,
                    details_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bot_log_time ON bot_decision_log(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_bot_log_decision ON bot_decision_log(decision, created_at DESC);
                """
            )

            # --- Safe idempotent Multi-Bot SQLite Migrations (preserves 100% of legacy 'minervini' data!) ---
            self._migrate_bot_tables_to_multi_bot(conn)

            # Seed default bot_config rows for all 6 autonomous bots (4×500€ + 2×1.000€ High-Risk)
            now_seed = time.time()
            default_bots = [
                ("minervini", 0, 500.0, 500.0, 7, 7.0, 0.15, "EMA10", 50.0, 5, 65.0, 2, 3, 10.0, 0, 0, 2.0, 1, 7, "S1", now_seed),
                ("qullamaggie", 0, 500.0, 500.0, 7, 7.5, 0.15, "SMA10", 50.0, 5, 50.0, 2, 3, 10.0, 0, 0, 2.0, 1, 7, "S1", now_seed),
                ("institucional", 0, 500.0, 500.0, 7, 7.0, 0.15, "EMA10_2D", 50.0, 5, 55.0, 2, 3, 10.0, 0, 0, 2.0, 1, 7, "S1", now_seed),
                ("weinstein_squeeze", 0, 500.0, 500.0, 7, 7.0, 0.15, "SMA50", 50.0, 5, 55.0, 2, 3, 10.0, 0, 0, 2.0, 1, 7, "S1", now_seed),
                ("connors_rsi2", 0, 1000.0, 1000.0, 7, 12.0, 0.15, "SMA5", 100.0, 5, 40.0, 2, 3, 10.0, 0, 0, 2.0, 1, 7, "S1", now_seed),
                ("turtle_pyramid", 0, 1000.0, 1000.0, 6, 20.0, 0.15, "DONCHIAN10", 100.0, 5, 40.0, 2, 4, 10.0, 0, 0, 2.0, 4, 12, "S1", now_seed),
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO bot_config (
                    bot_id, enabled, initial_capital_eur, cash_eur, max_positions, max_stop_pct,
                    slippage_fee_pct, trailing_ma_mode, partial_exit_pct, cooldown_days,
                    min_vcp_score, max_positions_per_sector, max_crypto_positions,
                    rsi2_threshold, connors_pure_no_stop, max_hold_days,
                    risk_per_unit_pct, max_pyramid_units, max_total_units, turtle_system_mode,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                default_bots,
            )

            # Composite indexes for fast multi-bot queries
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bot_positions_bot ON bot_positions(bot_id, opened_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bot_trades_bot_closed ON bot_trades_history(bot_id, closed_at DESC)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bot_trades_bot_cooldown ON bot_trades_history(bot_id, ticker, exit_type, closed_at DESC)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_bot_log_bot_time ON bot_decision_log(bot_id, created_at DESC)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bot_log_bot_dedup ON bot_decision_log(bot_id, ticker, decision, created_at DESC)"
            )

            # Safe incremental migrations for paper_positions (FX, auto 2R/BE, trailing, journal)
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(paper_positions)").fetchall()
            }
            migrations = [
                ("currency", "TEXT NOT NULL DEFAULT 'USD'"),
                ("fx_rate_eurusd", "REAL NOT NULL DEFAULT 1.0"),
                ("initial_quantity", "REAL"),
                ("realized_partial_pnl_eur", "REAL NOT NULL DEFAULT 0.0"),
                ("partial_2r_taken", "INTEGER NOT NULL DEFAULT 0"),
                ("breakeven_moved", "INTEGER NOT NULL DEFAULT 0"),
                ("auto_manage_2r", "INTEGER NOT NULL DEFAULT 1"),
                ("trailing_stop_mode", "TEXT NOT NULL DEFAULT 'NONE'"),
                ("setup_tag", "TEXT NOT NULL DEFAULT 'VCP'"),
                ("journal_emotion", "TEXT NOT NULL DEFAULT 'DISCIPLINADO'"),
                ("journal_lesson", "TEXT NOT NULL DEFAULT ''"),
                ("owner_name", "TEXT NOT NULL DEFAULT 'default'"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE paper_positions ADD COLUMN {col_name} {col_def}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_paper_owner ON paper_positions(owner_name)")

            # Seed default watchlist if empty
            count = conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0]
            if count == 0:
                now = time.time()
                rows = [(t, "stock", 1, now) for t in DEFAULT_STOCK_UNIVERSE] + [
                    (t, "crypto", 1, now) for t in DEFAULT_CRYPTO_UNIVERSE
                ]
                conn.executemany(
                    "INSERT OR IGNORE INTO watchlist (ticker, asset_type, enabled, added_at) VALUES (?, ?, ?, ?)",
                    rows,
                )

    def _migrate_bot_tables_to_multi_bot(self, conn: sqlite3.Connection) -> None:
        """
        Idempotently upgrades legacy single-bot tables (where bot_config had id=1,
        bot_positions had ticker UNIQUE, and bot_equity_history had date PRIMARY KEY)
        to the 4-Bot Arena schema while preserving 100% of existing 'minervini' rows.
        """
        # 1. bot_config: rebuild if legacy `id` PK without `bot_id`
        cfg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_config)").fetchall()}
        if "bot_id" not in cfg_cols:
            legacy_rows = [dict(r) for r in conn.execute("SELECT * FROM bot_config").fetchall()]
            conn.execute("DROP TABLE bot_config")
            conn.execute(
                """
                CREATE TABLE bot_config (
                    bot_id TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    initial_capital_eur REAL NOT NULL DEFAULT 500.0,
                    cash_eur REAL NOT NULL DEFAULT 500.0,
                    max_positions INTEGER NOT NULL DEFAULT 7,
                    max_stop_pct REAL NOT NULL DEFAULT 7.0,
                    slippage_fee_pct REAL NOT NULL DEFAULT 0.15,
                    trailing_ma_mode TEXT NOT NULL DEFAULT 'EMA10',
                    partial_exit_pct REAL NOT NULL DEFAULT 50.0,
                    cooldown_days INTEGER NOT NULL DEFAULT 5,
                    min_vcp_score REAL NOT NULL DEFAULT 65.0,
                    allow_red_macro_test_mode INTEGER NOT NULL DEFAULT 0,
                    max_positions_per_sector INTEGER NOT NULL DEFAULT 2,
                    max_crypto_positions INTEGER NOT NULL DEFAULT 3,
                    last_cycle_at REAL,
                    last_stock_cycle_at REAL,
                    last_crypto_cycle_at REAL,
                    last_monitor_at REAL,
                    updated_at REAL NOT NULL
                )
                """
            )
            for row in legacy_rows:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO bot_config (
                        bot_id, enabled, initial_capital_eur, cash_eur, max_positions, max_stop_pct,
                        slippage_fee_pct, trailing_ma_mode, partial_exit_pct, cooldown_days,
                        min_vcp_score, allow_red_macro_test_mode, max_positions_per_sector,
                        max_crypto_positions, last_cycle_at, last_stock_cycle_at,
                        last_crypto_cycle_at, last_monitor_at, updated_at
                    ) VALUES ('minervini', ?, ?, ?, ?, ?, ?, ?, 50.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(row.get("enabled") or 0),
                        float(row.get("initial_capital_eur") or 500.0),
                        float(row.get("cash_eur") or 500.0),
                        int(row.get("max_positions") or 7),
                        float(row.get("max_stop_pct") or 7.0),
                        float(row.get("slippage_fee_pct") or 0.15),
                        str(row.get("trailing_ma_mode") or "EMA10"),
                        int(row.get("cooldown_days") or 5),
                        float(row.get("min_vcp_score") or 65.0),
                        int(row.get("allow_red_macro_test_mode") or 0),
                        int(row.get("max_positions_per_sector") or 2),
                        int(row.get("max_crypto_positions") or 3),
                        row.get("last_cycle_at"),
                        row.get("last_stock_cycle_at"),
                        row.get("last_crypto_cycle_at"),
                        row.get("last_monitor_at"),
                        float(row.get("updated_at") or time.time()),
                    ),
                )
        # Ensure all incremental bot_config columns exist (handles both legacy rebuilds and 4->6 upgrades)
        cfg_cols_now = {r["name"] for r in conn.execute("PRAGMA table_info(bot_config)").fetchall()}
        for col_name, col_def in [
            ("allow_red_macro_test_mode", "INTEGER NOT NULL DEFAULT 0"),
            ("max_positions_per_sector", "INTEGER NOT NULL DEFAULT 2"),
            ("max_crypto_positions", "INTEGER NOT NULL DEFAULT 3"),
            ("partial_exit_pct", "REAL NOT NULL DEFAULT 50.0"),
            ("rsi2_threshold", "REAL NOT NULL DEFAULT 10.0"),
            ("connors_pure_no_stop", "INTEGER NOT NULL DEFAULT 0"),
            ("max_hold_days", "INTEGER NOT NULL DEFAULT 0"),
            ("risk_per_unit_pct", "REAL NOT NULL DEFAULT 2.0"),
            ("max_pyramid_units", "INTEGER NOT NULL DEFAULT 4"),
            ("max_total_units", "INTEGER NOT NULL DEFAULT 12"),
            ("turtle_system_mode", "TEXT NOT NULL DEFAULT 'S1'"),
        ]:
            if col_name not in cfg_cols_now:
                conn.execute(f"ALTER TABLE bot_config ADD COLUMN {col_name} {col_def}")

        # 2. bot_positions: rebuild if legacy `ticker UNIQUE` without `bot_id`
        pos_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_positions)").fetchall()}
        if "bot_id" not in pos_cols:
            legacy_pos = [dict(r) for r in conn.execute("SELECT * FROM bot_positions").fetchall()]
            conn.execute("DROP TABLE bot_positions")
            conn.execute(
                """
                CREATE TABLE bot_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    ticker TEXT NOT NULL,
                    asset_type TEXT NOT NULL CHECK(asset_type IN ('stock', 'crypto')),
                    setup_type TEXT NOT NULL DEFAULT 'VCP',
                    currency TEXT NOT NULL DEFAULT 'USD',
                    fx_rate_eurusd REAL NOT NULL DEFAULT 1.0,
                    entry_price REAL NOT NULL,
                    raw_entry_price REAL NOT NULL,
                    entry_cost_eur REAL NOT NULL,
                    fees_eur REAL NOT NULL DEFAULT 0.0,
                    quantity REAL NOT NULL,
                    initial_quantity REAL NOT NULL,
                    allocated_eur REAL NOT NULL,
                    initial_stop_price REAL NOT NULL,
                    current_stop_price REAL NOT NULL,
                    initial_risk_pct REAL NOT NULL,
                    initial_risk_eur REAL NOT NULL,
                    target_2r_price REAL NOT NULL,
                    current_price REAL NOT NULL,
                    partial_2r_taken INTEGER NOT NULL DEFAULT 0,
                    partial_2r_price REAL,
                    partial_2r_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    partial_2r_proceeds_eur REAL NOT NULL DEFAULT 0.0,
                    partial_2r_at REAL,
                    breakeven_price REAL NOT NULL,
                    trailing_ma_value REAL,
                    hold_8w_rule_active INTEGER NOT NULL DEFAULT 0,
                    consecutive_ma_closes_below INTEGER NOT NULL DEFAULT 0,
                    last_trailing_check_date TEXT DEFAULT '',
                    unrealized_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    unrealized_pnl_pct REAL NOT NULL DEFAULT 0.0,
                    vcp_score REAL NOT NULL DEFAULT 0.0,
                    priority_score REAL NOT NULL DEFAULT 0.0,
                    sector TEXT NOT NULL DEFAULT 'Outro',
                    macro_regime TEXT NOT NULL DEFAULT '',
                    entry_reason TEXT NOT NULL DEFAULT '',
                    entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    opened_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(bot_id, ticker)
                )
                """
            )
            new_pos_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_positions)").fetchall()}
            for row in legacy_pos:
                row["bot_id"] = "minervini"
                row.setdefault("setup_type", "VCP")
                row.setdefault("sector", "Outro")
                row.setdefault("priority_score", 0.0)
                cols = [c for c in row.keys() if c in new_pos_cols]
                placeholders = ", ".join("?" for _ in cols)
                conn.execute(
                    f"INSERT INTO bot_positions ({', '.join(cols)}) VALUES ({placeholders})",
                    [row[c] for c in cols],
                )
        # Ensure all incremental bot_positions columns exist (incl. Turtle pyramiding)
        pos_cols_now = {r["name"] for r in conn.execute("PRAGMA table_info(bot_positions)").fetchall()}
        for col_name, col_def in [
            ("setup_type", "TEXT NOT NULL DEFAULT 'VCP'"),
            ("sector", "TEXT NOT NULL DEFAULT 'Outro'"),
            ("priority_score", "REAL NOT NULL DEFAULT 0.0"),
            ("hold_8w_rule_active", "INTEGER NOT NULL DEFAULT 0"),
            ("consecutive_ma_closes_below", "INTEGER NOT NULL DEFAULT 0"),
            ("last_trailing_check_date", "TEXT DEFAULT ''"),
            ("pyramid_units", "INTEGER NOT NULL DEFAULT 1"),
            ("max_pyramid_units", "INTEGER NOT NULL DEFAULT 1"),
            ("entry_atr", "REAL NOT NULL DEFAULT 0.0"),
            ("last_add_price", "REAL NOT NULL DEFAULT 0.0"),
            ("donchian_system", "INTEGER NOT NULL DEFAULT 1"),
        ]:
            if col_name not in pos_cols_now:
                conn.execute(f"ALTER TABLE bot_positions ADD COLUMN {col_name} {col_def}")

        # 3. bot_trades_history: safe ALTER TABLE additions
        hist_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_trades_history)").fetchall()}
        for col_name, col_def in [
            ("bot_id", "TEXT NOT NULL DEFAULT 'minervini'"),
            ("setup_type", "TEXT NOT NULL DEFAULT 'VCP'"),
            ("hold_8w_rule_active", "INTEGER NOT NULL DEFAULT 0"),
            ("sector", "TEXT NOT NULL DEFAULT 'Outro'"),
            ("priority_score", "REAL NOT NULL DEFAULT 0.0"),
            ("pyramid_units", "INTEGER NOT NULL DEFAULT 1"),
        ]:
            if col_name not in hist_cols:
                conn.execute(f"ALTER TABLE bot_trades_history ADD COLUMN {col_name} {col_def}")

        # 4. bot_equity_history: rebuild if legacy `date PRIMARY KEY` without `bot_id`
        eq_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_equity_history)").fetchall()}
        if "bot_id" not in eq_cols:
            legacy_eq = [dict(r) for r in conn.execute("SELECT * FROM bot_equity_history").fetchall()]
            conn.execute("DROP TABLE bot_equity_history")
            conn.execute(
                """
                CREATE TABLE bot_equity_history (
                    bot_id TEXT NOT NULL DEFAULT 'minervini',
                    date TEXT NOT NULL,
                    equity_eur REAL NOT NULL,
                    cash_eur REAL NOT NULL,
                    invested_eur REAL NOT NULL,
                    open_positions INTEGER NOT NULL DEFAULT 0,
                    cumulative_pnl_eur REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (bot_id, date)
                )
                """
            )
            for row in legacy_eq:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO bot_equity_history
                    (bot_id, date, equity_eur, cash_eur, invested_eur, open_positions, cumulative_pnl_eur, updated_at)
                    VALUES ('minervini', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["date"],
                        float(row["equity_eur"]),
                        float(row["cash_eur"]),
                        float(row["invested_eur"]),
                        int(row.get("open_positions") or 0),
                        float(row.get("cumulative_pnl_eur") or 0.0),
                        float(row.get("updated_at") or time.time()),
                    ),
                )

        # 5. bot_decision_log: safe ALTER TABLE addition
        log_cols = {r["name"] for r in conn.execute("PRAGMA table_info(bot_decision_log)").fetchall()}
        if "bot_id" not in log_cols:
            conn.execute("ALTER TABLE bot_decision_log ADD COLUMN bot_id TEXT NOT NULL DEFAULT 'minervini'")

        # 6. Normalize non-Turtle pyramid defaults (legacy 4->6 ALTER TABLE defaulted to 4/12)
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

    # --- Cache Operations ---
    def cache_get(self, key: str, allow_stale: bool = False) -> Optional[Any]:
        now = time.time()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT payload, expires_at FROM cache_entries WHERE key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            if not allow_stale and row["expires_at"] < now:
                return None
            try:
                return json.loads(row["payload"])
            except json.JSONDecodeError:
                return None

    def cache_get_with_meta(self, key: str) -> Optional[dict]:
        now = time.time()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT payload, fetched_at, expires_at FROM cache_entries WHERE key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            try:
                return {
                    "data": json.loads(row["payload"]),
                    "fetched_at": row["fetched_at"],
                    "expires_at": row["expires_at"],
                    "is_stale": row["expires_at"] < now,
                }
            except json.JSONDecodeError:
                return None

    def cache_set(self, key: str, category: str, value: Any, ttl_seconds: int) -> None:
        now = time.time()
        payload = json.dumps(value, default=str)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO cache_entries (key, category, payload, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    category = excluded.category,
                    payload = excluded.payload,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (key, category, payload, now, now + ttl_seconds),
            )

    def cache_purge_expired(self) -> int:
        now = time.time()
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM cache_entries WHERE expires_at < ?", (now - 86400,))
            return cur.rowcount

    def cache_clear(self, category: Optional[str] = None) -> int:
        with self.connect() as conn:
            if category and category != "all":
                if category == "scan":
                    cur = conn.execute("DELETE FROM scan_results")
                    return cur.rowcount
                cur = conn.execute("DELETE FROM cache_entries WHERE category = ?", (category,))
                return cur.rowcount
            c1 = conn.execute("DELETE FROM cache_entries").rowcount
            c2 = conn.execute("DELETE FROM scan_results").rowcount
            return c1 + c2

    def get_storage_stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT category, COUNT(*) as cnt FROM cache_entries GROUP BY category"
            ).fetchall()
            by_cat = {r["category"]: int(r["cnt"]) for r in rows}
            scan_cnt = int(conn.execute("SELECT COUNT(*) FROM scan_results").fetchone()[0])
            paper_cnt = int(conn.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0])
            alerts_cnt = int(conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])
            wl_cnt = int(conn.execute("SELECT COUNT(*) FROM watchlist WHERE enabled = 1").fetchone()[0])
        size_kb = round(self.db_path.stat().st_size / 1024.0, 1) if self.db_path.exists() else 0.0
        return {
            "db_path": str(self.db_path),
            "db_size_kb": size_kb,
            "cache_by_category": by_cat,
            "cache_total": sum(by_cat.values()),
            "scan_snapshots": scan_cnt,
            "paper_positions": paper_cnt,
            "alerts_count": alerts_cnt,
            "watchlist_active": wl_cnt,
        }

    # --- Watchlist Operations ---
    def get_watchlist(self, asset_type: Optional[str] = None, only_enabled: bool = True) -> list[dict]:
        query = "SELECT ticker, asset_type, enabled, added_at FROM watchlist WHERE 1=1"
        params: list[Any] = []
        if asset_type in ("stock", "crypto"):
            query += " AND asset_type = ?"
            params.append(asset_type)
        if only_enabled:
            query += " AND enabled = 1"
        query += " ORDER BY asset_type ASC, ticker ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def upsert_watchlist_ticker(self, ticker: str, asset_type: str, enabled: bool = True) -> None:
        t = ticker.strip().upper()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO watchlist (ticker, asset_type, enabled, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET asset_type = excluded.asset_type, enabled = excluded.enabled
                """,
                (t, asset_type, 1 if enabled else 0, time.time()),
            )

    def delete_watchlist_ticker(self, ticker: str) -> bool:
        t = ticker.strip().upper()
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM watchlist WHERE ticker = ?", (t,))
            return cur.rowcount > 0

    # --- Scan Results Operations ---
    def save_scan_results(self, items: list[dict], replace_asset_type: Optional[str] = None) -> None:
        now = time.time()
        with self.connect() as conn:
            if replace_asset_type in ("stock", "crypto"):
                conn.execute("DELETE FROM scan_results WHERE asset_type = ?", (replace_asset_type,))
            elif replace_asset_type == "all":
                conn.execute("DELETE FROM scan_results")

            for item in items:
                conn.execute(
                    """
                    INSERT INTO scan_results (
                        ticker, asset_type, score, stage2_passed, vcp_detected,
                        breakout_signal, status, payload, scanned_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        asset_type = excluded.asset_type,
                        score = excluded.score,
                        stage2_passed = excluded.stage2_passed,
                        vcp_detected = excluded.vcp_detected,
                        breakout_signal = excluded.breakout_signal,
                        status = excluded.status,
                        payload = excluded.payload,
                        scanned_at = excluded.scanned_at
                    """,
                    (
                        item["ticker"],
                        item["asset_type"],
                        float(item.get("score", 0.0)),
                        1 if item.get("trend_template", {}).get("passed") else 0,
                        1 if item.get("vcp", {}).get("detected") else 0,
                        1 if item.get("vcp", {}).get("breakout_signal") else 0,
                        item.get("status", "STAGE_OTHER"),
                        json.dumps(item, default=str),
                        now,
                    ),
                )

    def load_scan_results(self, asset_type: Optional[str] = None) -> tuple[list[dict], Optional[float]]:
        query = "SELECT payload, scanned_at FROM scan_results"
        params: list[Any] = []
        if asset_type in ("stock", "crypto"):
            query += " WHERE asset_type = ?"
            params.append(asset_type)
        query += " ORDER BY score DESC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            if not rows:
                return [], None
            items = [json.loads(r["payload"]) for r in rows]
            latest = max(r["scanned_at"] for r in rows)
            return items, latest

    # --- Alerts Operations ---
    def add_alert(self, level: str, category: str, message: str, ticker: Optional[str] = None) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO alerts (level, category, ticker, message, created_at, read) VALUES (?, ?, ?, ?, ?, 0)",
                (level, category, ticker, message, time.time()),
            )
            return int(cur.lastrowid)

    def list_alerts(self, limit: int = 30) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_unread_alerts(self) -> int:
        with self.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM alerts WHERE read = 0").fetchone()[0])

    def mark_all_alerts_read(self) -> int:
        with self.connect() as conn:
            cur = conn.execute("UPDATE alerts SET read = 1 WHERE read = 0")
            return cur.rowcount

    # --- Custom Price Alerts ---
    def create_price_alert(self, ticker: str, condition: str, target_price: float, notes: str = "") -> dict:
        now = time.time()
        t = ticker.strip().upper()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO price_alerts (ticker, condition, target_price, notes, active, triggered, created_at)
                VALUES (?, ?, ?, ?, 1, 0, ?)
                """,
                (t, condition, float(target_price), notes or "", now),
            )
            row = conn.execute("SELECT * FROM price_alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def list_price_alerts(self, only_active: bool = False) -> list[dict]:
        q = "SELECT * FROM price_alerts"
        if only_active:
            q += " WHERE active = 1 AND triggered = 0"
        q += " ORDER BY active DESC, triggered ASC, created_at DESC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(q).fetchall()]

    def trigger_price_alert(self, alert_id: int, live_price: float) -> Optional[dict]:
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE price_alerts
                SET active = 0, triggered = 1, triggered_price = ?, triggered_at = ?
                WHERE id = ?
                """,
                (float(live_price), now, alert_id),
            )
            row = conn.execute("SELECT * FROM price_alerts WHERE id = ?", (alert_id,)).fetchone()
            return dict(row) if row else None

    def delete_price_alert(self, alert_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM price_alerts WHERE id = ?", (alert_id,))
            return cur.rowcount > 0

    # --- Key-Value App State (Macro regime tracking, runtime alert channels) ---
    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, time.time()),
            )

    # --- Vision History ---
    def save_vision_report(self, ticker: Optional[str], provider: str, report: dict) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO vision_history (ticker, provider, report_json, created_at) VALUES (?, ?, ?, ?)",
                (ticker.upper() if ticker else None, provider, json.dumps(report, default=str), time.time()),
            )
            return int(cur.lastrowid)

    def list_vision_history(self, limit: int = 10) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, ticker, provider, report_json, created_at FROM vision_history ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for r in rows:
                result.append(
                    {
                        "id": r["id"],
                        "ticker": r["ticker"],
                        "provider": r["provider"],
                        "report": json.loads(r["report_json"]),
                        "created_at": r["created_at"],
                    }
                )
            return result


db = Database()
