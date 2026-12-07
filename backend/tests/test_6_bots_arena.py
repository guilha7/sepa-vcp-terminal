import json
import sqlite3
import time

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from app.config import settings
from app.database import Database
from app.main import app
from app.services.bot_strategies import BOT_IDS, compute_connors_indicators, compute_turtle_channels
from app.services.bot_trader import AutonomousBotTraderService
from app.services.cloud_backup import GitHubCloudBackupService


class _CapturingNotifier:
    def __init__(self, database: Database):
        self.db = database
        self.sent: list[dict] = []

    def get_channel_status(self):
        return {"telegram_configured": True, "discord_configured": False, "any_configured": True}

    def dispatch(self, title, message, level="info", category="SYSTEM", ticker=None, persist_alert=True):
        self.sent.append({"title": title, "message": message, "level": level, "category": category, "ticker": ticker})
        return {"telegram": True, "discord": False, "errors": []}


def _make_arena(tmp_path):
    db = Database(db_path=tmp_path / "arena6.db")
    notifier = _CapturingNotifier(db)
    svc = AutonomousBotTraderService(database=db, notifier=notifier)
    return svc, notifier, db


def _make_connors_panic_df(n: int = 230, below_sma200: bool = False) -> pd.DataFrame:
    """
    Generates 230 daily bars:
    - If below_sma200=False: steady uptrend from 60 -> 120 (SMA200 ~ 90), followed by 3 sharp panic red bars
      down to ~109 (still well above SMA200, well below SMA5, Wilder RSI(2) < 5!).
    - If below_sma200=True: downtrend from 140 -> 80 with 3 red panic bars at the end (price < SMA200).
    """
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    if not below_sma200:
        base = list(np.linspace(60.0, 120.0, n - 3))
        closes = base + [116.0, 112.0, 108.5]
    else:
        base = list(np.linspace(140.0, 85.0, n - 3))
        closes = base + [81.0, 78.0, 75.0]
    opens = [c * 1.005 for c in closes]
    highs = [max(o, c) * 1.01 for o, c in zip(opens, closes)]
    lows = [min(o, c) * 0.99 for o, c in zip(opens, closes)]
    vols = [2_000_000.0] * n
    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def _make_turtle_breakout_df(n: int = 120, break_55d: bool = False) -> pd.DataFrame:
    """
    Generates 120 daily bars with clean ATR(20) ~ 4.0 and controlled range:
    - If break_55d=False: prior 55d high = 120 (at bar -35), prior 20d high = 100, final bar closes at 101.8
      (breaks Donchian High 20 by +1.8%, does NOT break 55d high).
    - If break_55d=True: prior 55d high = 100, final bar closes at 102.0 (breaks BOTH 20d and 55d!).
    """
    dates = pd.date_range("2025-06-01", periods=n, freq="B")
    opens, highs, lows, closes, vols = [], [], [], [], []
    for i in range(n - 1):
        c = 96.0 + (2.0 * np.sin(i * 0.25))
        h = c + 2.0
        l = c - 2.0
        if not break_55d and i == n - 35:
            h = 120.0
            c = 115.0
        opens.append(c - 0.3)
        highs.append(min(h, 100.0) if (i >= n - 21 or break_55d) else h)
        lows.append(l)
        closes.append(min(c, 99.0) if (i >= n - 21 or break_55d) else c)
        vols.append(1_500_000.0)

    # Breakout bar: breaks 100.0 by +1.8%
    bo_px = 101.8 if not break_55d else 102.0
    opens.append(100.2)
    highs.append(bo_px + 0.5)
    lows.append(99.8)
    closes.append(bo_px)
    vols.append(3_200_000.0)

    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def _clean_fund(days_to_earnings=40, sector="Technology"):
    return {
        "name": "Test Corp",
        "sector": sector,
        "days_to_earnings": days_to_earnings,
        "earnings_within_14d": days_to_earnings is not None and 0 <= days_to_earnings <= 14,
        "next_earnings_date": "2099-12-01",
    }


def _clean_news(score=0.1, overall="Neutro", neg=0):
    return {
        "sentiment_summary": {"overall": overall, "average_score": score, "negative": neg},
        "items": [
            {"title": "Headline 1"},
            {"title": "Headline 2"},
            {"title": "Headline 3"},
        ],
    }


# ------------------------------------------------------------------
# 1. Safe 4-Bot -> 6-Bot Migration & Cloud Backup Restore (Zero Data Loss!)
# ------------------------------------------------------------------
def test_safe_4_to_6_bot_migration_preserves_existing_open_positions(tmp_path):
    """Simulates upgrading a live 4-bot DB that already has 2 open entries -> verifies 100% preservation!"""
    db_file = tmp_path / "live_4bot.db"
    conn = sqlite3.connect(str(db_file))
    now = time.time()
    conn.executescript(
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
        );
        CREATE TABLE bot_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_id TEXT NOT NULL DEFAULT 'minervini',
            ticker TEXT NOT NULL,
            asset_type TEXT NOT NULL,
            setup_type TEXT NOT NULL DEFAULT 'VCP',
            currency TEXT NOT NULL DEFAULT 'USD',
            fx_rate_eurusd REAL NOT NULL DEFAULT 1.08,
            entry_price REAL NOT NULL,
            raw_entry_price REAL NOT NULL,
            entry_cost_eur REAL NOT NULL,
            fees_eur REAL NOT NULL DEFAULT 0.1,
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
            vcp_score REAL NOT NULL DEFAULT 80.0,
            priority_score REAL NOT NULL DEFAULT 80.0,
            sector TEXT NOT NULL DEFAULT 'Tecnologia',
            macro_regime TEXT NOT NULL DEFAULT 'VERDE',
            entry_reason TEXT NOT NULL DEFAULT 'Live open trade',
            entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
            opened_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            UNIQUE(bot_id, ticker)
        );
        CREATE TABLE bot_trades_history (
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
            duration_hours REAL NOT NULL DEFAULT 1.0,
            vcp_score REAL NOT NULL DEFAULT 80.0,
            priority_score REAL NOT NULL DEFAULT 80.0,
            sector TEXT NOT NULL DEFAULT 'Tecnologia',
            macro_regime TEXT NOT NULL DEFAULT '',
            entry_reason TEXT NOT NULL DEFAULT '',
            entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
            opened_at REAL NOT NULL,
            closed_at REAL NOT NULL
        );
        """
    )
    conn.executemany(
        "INSERT INTO bot_config (bot_id, enabled, initial_capital_eur, cash_eur, updated_at) VALUES (?, ?, 500.0, ?, ?)",
        [
            ("minervini", 1, 428.57, now),
            ("qullamaggie", 1, 428.57, now),
            ("institucional", 1, 500.0, now),
            ("weinstein_squeeze", 0, 500.0, now),
        ],
    )
    conn.executemany(
        """
        INSERT INTO bot_positions (
            bot_id, ticker, asset_type, entry_price, raw_entry_price, entry_cost_eur,
            quantity, initial_quantity, allocated_eur, initial_stop_price, current_stop_price,
            initial_risk_pct, initial_risk_eur, target_2r_price, current_price, breakeven_price,
            opened_at, updated_at
        ) VALUES (?, ?, 'stock', 100.0, 99.85, 71.43, 0.77, 0.77, 71.43, 95.0, 95.0, 5.0, 3.57, 110.0, 102.0, 100.15, ?, ?)
        """,
        [("minervini", "NVDA", now, now), ("qullamaggie", "PLTR", now, now)],
    )
    conn.commit()
    conn.close()

    # Run upgrade!
    db = Database(db_path=db_file)
    svc = AutonomousBotTraderService(database=db, notifier=_CapturingNotifier(db))

    # 1. Existing 2 open entries & 4 bots untouched!
    min_dash = svc.get_dashboard("minervini")
    qul_dash = svc.get_dashboard("qullamaggie")
    assert len(min_dash["open_positions"]) == 1
    assert min_dash["open_positions"][0]["ticker"] == "NVDA"
    assert min_dash["open_positions"][0]["pyramid_units"] == 1
    assert min_dash["config"]["cash_eur"] == 428.57
    assert min_dash["config"]["enabled"] is True
    assert len(qul_dash["open_positions"]) == 1
    assert qul_dash["open_positions"][0]["ticker"] == "PLTR"

    # 2. New high-risk bots seeded cleanly at 1.000€!
    con_cfg = svc.get_config("connors_rsi2")
    tur_cfg = svc.get_config("turtle_pyramid")
    assert con_cfg["initial_capital_eur"] == 1000.0
    assert con_cfg["cash_eur"] == 1000.0
    assert con_cfg["max_positions"] == 7
    assert con_cfg["max_stop_pct"] == 12.0
    assert tur_cfg["initial_capital_eur"] == 1000.0
    assert tur_cfg["cash_eur"] == 1000.0
    assert tur_cfg["max_positions"] == 6
    assert tur_cfg["max_crypto_positions"] == 4
    assert tur_cfg["max_pyramid_units"] == 4
    assert tur_cfg["max_total_units"] == 12

    # 3. Cloud Backup roundtrip from 4-bot snapshot into fresh 6-bot DB preserves open entries AND seeds all 6 bots!
    cb_src = GitHubCloudBackupService(database=db, token="ghp_test", repo="owner/repo")
    snap, _ = cb_src.export_state_snapshot()
    # Simulate an older 4-bot backup snapshot (strip new bots from bot_config)
    snap["tables"]["bot_config"] = [r for r in snap["tables"]["bot_config"] if r["bot_id"] not in ("connors_rsi2", "turtle_pyramid")]

    db_fresh = Database(db_path=tmp_path / "fresh_render.db")
    cb_dst = GitHubCloudBackupService(database=db_fresh, token="ghp_test", repo="owner/repo")
    cb_dst.import_state_snapshot(snap)
    svc_dst = AutonomousBotTraderService(database=db_fresh, notifier=_CapturingNotifier(db_fresh))
    assert len(svc_dst.get_dashboard("minervini")["open_positions"]) == 1
    assert len(svc_dst.get_dashboard("qullamaggie")["open_positions"]) == 1
    assert svc_dst.get_config("connors_rsi2")["initial_capital_eur"] == 1000.0
    assert svc_dst.get_config("turtle_pyramid")["initial_capital_eur"] == 1000.0


# ------------------------------------------------------------------
# 2. Bot 5: Larry Connors RSI(2) Mean Reversion (1.000€)
# ------------------------------------------------------------------
def test_connors_rsi2_filters_panic_entry_and_sma5_exit(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)

    # A) Below SMA 200 MUST be blocked (Stage 4 guard!)
    df_bear = _make_connors_panic_df(below_sma200=True)
    ind_bear = compute_connors_indicators(df_bear)
    assert ind_bear["rsi2"] < 10.0
    assert float(df_bear["close"].iloc[-1]) < ind_bear["sma200"]

    cand_bear = {"ticker": "BEAR", "asset_type": "stock", "price": float(df_bear["close"].iloc[-1]), "score": 30}
    r_bear = svc.evaluate_and_execute_candidate(
        cand_bear, {}, 1.0, ohlcv_df=df_bear,
        fundamentals_override=_clean_fund(days_to_earnings=30),
        news_override=_clean_news(score=-0.6, overall="Negativo", neg=4),
        bot_id="connors_rsi2",
    )
    assert r_bear["status"] == "rejected"
    assert "SMA 200" in r_bear["reason"]

    # B) Above SMA 200 + panic RSI(2) < 10 + Earnings in 5 days -> blocked (<= 7d!)
    df_panic = _make_connors_panic_df(below_sma200=False)
    ind_ok = compute_connors_indicators(df_panic)
    assert ind_ok["rsi2"] < 10.0
    assert float(df_panic["close"].iloc[-1]) > ind_ok["sma200"]
    assert float(df_panic["close"].iloc[-1]) < ind_ok["sma5"]

    cand_ok = {
        "ticker": "MSFT",
        "asset_type": "stock",
        "price": float(df_panic["close"].iloc[-1]),
        "score": 55,
        "trend_template": {"relative_strength": {"rs_rating": 82}},
    }
    r_earn5 = svc.evaluate_and_execute_candidate(
        cand_ok, {}, 1.0, ohlcv_df=df_panic,
        fundamentals_override=_clean_fund(days_to_earnings=5),
        news_override=_clean_news(score=-0.65, overall="Negativo", neg=5),
        bot_id="connors_rsi2",
    )
    assert r_earn5["status"] == "rejected"
    assert "Earnings" in r_earn5["reason"]

    # C) Earnings in 10 days (> 7d) + STRONGLY NEGATIVE VADER NEWS -> ALLOWED! (Connors buys panic!)
    r_buy = svc.evaluate_and_execute_candidate(
        cand_ok, {}, 1.0, ohlcv_df=df_panic,
        fundamentals_override=_clean_fund(days_to_earnings=10),
        news_override=_clean_news(score=-0.72, overall="Negativo", neg=5),
        bot_id="connors_rsi2",
    )
    assert r_buy["status"] == "opened"
    pos = r_buy["position"]
    assert pos["bot_id"] == "connors_rsi2"
    assert pos["setup_type"] == "RSI2_PANIC"
    assert abs(pos["allocated_eur"] - (1000.0 / 7.0)) < 0.05  # ~142.86€
    assert abs(pos["initial_risk_pct"] - 12.0) < 0.05          # Default -12% catastrophe stop
    snap = json.loads(pos["entry_snapshot_json"])
    assert snap["rsi2"] < 10.0
    assert snap["vader_score"] == -0.72
    assert len(snap["top_headlines"]) == 3
    assert any("🩸 [CONNORS RSI2] COMPRA (PÂNICO): MSFT" in n["title"] for n in notifier.sent)

    # D) Completed daily close > SMA 5 -> Closes 100% as CONNORS_SMA5_EXIT (NO 2R partial!)
    mon_exit = svc.monitor_open_positions(
        bot_id="connors_rsi2",
        market_overrides={
            "MSFT": {
                "open": 115.0,
                "high": 117.0,
                "low": 114.5,
                "close": 116.5,
                "bar_date": "2099-03-10",
                "completed_close": 116.5,
                "completed_date": "2099-03-10",
                "completed_ma_map": {"SMA5": 114.0},
                "latest_ma_map": {"SMA5": 114.0},
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_exit["partials"]) == 0
    assert len(mon_exit["closed"]) == 1
    assert mon_exit["closed"][0]["exit_type"] == "CONNORS_SMA5_EXIT"
    assert mon_exit["closed"][0]["net_pnl_eur"] > 0
    assert any("✅ [CONNORS RSI2] FECHO (SMA 5): MSFT" in n["title"] for n in notifier.sent)


def test_connors_pure_no_stop_and_time_stop(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)
    svc.update_config({"connors_pure_no_stop": True, "max_hold_days": 10}, bot_id="connors_rsi2")

    df_panic = _make_connors_panic_df(below_sma200=False)
    cand = {"ticker": "AAPL", "asset_type": "stock", "price": float(df_panic["close"].iloc[-1]), "score": 60}
    r_buy = svc.evaluate_and_execute_candidate(
        cand, {}, 1.0, ohlcv_df=df_panic,
        fundamentals_override=_clean_fund(days_to_earnings=30),
        news_override=_clean_news(),
        bot_id="connors_rsi2",
    )
    assert r_buy["status"] == "opened"
    pos = r_buy["position"]
    assert pos["current_stop_price"] == 0.0

    # Deep -18% dip after entry -> MUST NOT stop out in Pure No-Stop mode!
    crash_px = pos["entry_price"] * 0.82
    mon_dip = svc.monitor_open_positions(
        bot_id="connors_rsi2",
        market_overrides={
            "AAPL": {
                "open": crash_px,
                "high": crash_px * 1.01,
                "low": crash_px * 0.98,
                "close": crash_px,
                "bar_date": "2099-03-10",
                "completed_close": crash_px,
                "completed_date": "2099-03-10",
                "completed_ma_map": {"SMA5": pos["entry_price"] * 0.98},
                "latest_ma_map": {"SMA5": pos["entry_price"] * 0.98},
                "elapsed_days_override": 3.0,
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_dip["closed"]) == 0
    assert len(svc.get_dashboard("connors_rsi2")["open_positions"]) == 1

    # After 10 business days without recovering SMA 5 -> triggers CONNORS_TIME_STOP!
    mon_ts = svc.monitor_open_positions(
        bot_id="connors_rsi2",
        market_overrides={
            "AAPL": {
                "open": crash_px,
                "high": crash_px * 1.01,
                "low": crash_px * 0.99,
                "close": crash_px,
                "bar_date": "2099-03-25",
                "completed_close": crash_px,
                "completed_date": "2099-03-25",
                "completed_ma_map": {"SMA5": pos["entry_price"] * 0.96},
                "latest_ma_map": {"SMA5": pos["entry_price"] * 0.96},
                "elapsed_biz_days_override": 10.0,
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_ts["closed"]) == 1
    assert mon_ts["closed"][0]["exit_type"] == "CONNORS_TIME_STOP"


# ------------------------------------------------------------------
# 3. Bot 6: Turtle Trading with Automatic Pyramiding (1.000€)
# ------------------------------------------------------------------
def test_turtle_volatility_sizing_auto_pyramiding_4_units_and_donchian_exit(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)
    df_bo = _make_turtle_breakout_df(n=120, break_55d=False)
    tc = compute_turtle_channels(df_bo)
    assert tc["donchian_high_20"] is not None
    assert float(df_bo["close"].iloc[-1]) > tc["donchian_high_20"]

    cand = {
        "ticker": "SOL-USD",
        "asset_type": "crypto",
        "price": float(df_bo["close"].iloc[-1]),
        "score": 78,
        "trend_template": {"relative_strength": {"rs_rating": 90}},
    }
    r_buy = svc.evaluate_and_execute_candidate(
        cand, {}, 1.0, ohlcv_df=df_bo,
        fundamentals_override=None,
        news_override=_clean_news(),
        projected_vol_override=2.1,
        bot_id="turtle_pyramid",
    )
    assert r_buy["status"] == "opened"
    pos = r_buy["position"]
    assert pos["bot_id"] == "turtle_pyramid"
    assert pos["setup_type"] == "DONCHIAN_20"
    assert pos["pyramid_units"] == 1
    assert pos["max_pyramid_units"] == 4
    assert pos["donchian_system"] == 1
    # Safety cap: Unit 1 <= 15% of 1.000€ (150€) and >= 10€!
    assert 10.0 <= pos["allocated_eur"] <= 150.0
    assert any("🐢 [TURTLE] COMPRA (1/4): SOL-USD" in n["title"] for n in notifier.sent)

    atr_n = float(pos["entry_atr"])
    assert atr_n > 0

    # Pyramid Units 2, 3, and 4 at each +0.5N step!
    prev_stop = float(pos["current_stop_price"])
    prev_avg = float(pos["entry_price"])
    prev_alloc = float(pos["allocated_eur"])
    last_add = float(pos["last_add_price"])

    for expected_unit in (2, 3, 4):
        step_px = round(last_add + 0.55 * atr_n, 4)
        mon_pyr = svc.monitor_open_positions(
            bot_id="turtle_pyramid",
            market_overrides={
                "SOL-USD": {
                    "open": step_px * 0.99,
                    "high": step_px * 1.01,
                    "low": step_px * 0.985,
                    "close": step_px,
                    "bar_date": f"2099-04-0{expected_unit}",
                    "completed_close": step_px,
                    "completed_date": f"2099-04-0{expected_unit}",
                    "completed_ma_map": {"DONCHIAN10": prev_stop * 0.95},
                    "latest_ma_map": {"DONCHIAN10": prev_stop * 0.95},
                }
            },
        )
        assert len(mon_pyr["partials"]) == 0  # Turtle NEVER takes 2R partial!
        assert len(mon_pyr["pyramids"]) == 1
        assert mon_pyr["pyramids"][0]["unit"] == expected_unit

        cur_pos = svc.get_dashboard("turtle_pyramid")["open_positions"][0]
        assert cur_pos["pyramid_units"] == expected_unit
        assert cur_pos["allocated_eur"] > prev_alloc
        assert cur_pos["entry_price"] > prev_avg          # Weighted avg moved up
        assert cur_pos["current_stop_price"] > prev_stop  # Joint Stop 2N ratcheted UP!
        assert len(cur_pos["entry_snapshot"]["pyramid_history"]) == expected_unit
        assert any(f"🐢 [TURTLE] PIRAMIDAÇÃO ({expected_unit}/4): SOL-USD" in n["title"] for n in notifier.sent)

        prev_stop = float(cur_pos["current_stop_price"])
        prev_avg = float(cur_pos["entry_price"])
        prev_alloc = float(cur_pos["allocated_eur"])
        last_add = float(cur_pos["last_add_price"])

    # Price rallies ANOTHER +1.0N -> MUST NOT add a 5th unit (max_pyramid_units == 4)!
    no_5th_px = round(last_add + 1.0 * atr_n, 4)
    mon_5 = svc.monitor_open_positions(
        bot_id="turtle_pyramid",
        market_overrides={
            "SOL-USD": {
                "open": no_5th_px,
                "high": no_5th_px,
                "low": no_5th_px * 0.99,
                "close": no_5th_px,
                "bar_date": "2099-04-10",
                "completed_close": no_5th_px,
                "completed_date": "2099-04-10",
                "completed_ma_map": {"DONCHIAN10": prev_stop * 1.02},
                "latest_ma_map": {"DONCHIAN10": prev_stop * 1.02},
            }
        },
    )
    assert len(mon_5["pyramids"]) == 0
    assert svc.get_dashboard("turtle_pyramid")["open_positions"][0]["pyramid_units"] == 4
    assert svc.get_dashboard("turtle_pyramid")["metrics"]["open_units_count"] == 4

    # Completed daily close below Donchian Low 10 (while still above 2N stop) -> closes 100% of ALL 4 units!
    exit_px = round(prev_stop + 0.3 * atr_n, 4)
    mon_exit = svc.monitor_open_positions(
        bot_id="turtle_pyramid",
        market_overrides={
            "SOL-USD": {
                "open": exit_px + 0.5,
                "high": exit_px + 0.8,
                "low": exit_px,
                "close": exit_px,
                "bar_date": "2099-04-15",
                "completed_close": exit_px,
                "completed_date": "2099-04-15",
                "completed_ma_map": {"DONCHIAN10": exit_px + 1.5},
                "latest_ma_map": {"DONCHIAN10": exit_px + 1.5},
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_exit["closed"]) == 1
    closed = mon_exit["closed"][0]
    assert closed["exit_type"] == "TURTLE_DONCHIAN_EXIT"
    assert closed["pyramid_units"] == 4
    assert any("🏁 [TURTLE] FECHO (DONCHIAN 10D): SOL-USD" in n["title"] for n in notifier.sent)


# ------------------------------------------------------------------
# 4. 1-Fetch -> 6-Brains, Normalized % Arena Comparison & API Routes
# ------------------------------------------------------------------
def test_arena_6_bots_1_fetch_normalized_pct_ranking_and_api(tmp_path, monkeypatch):
    svc, _, db = _make_arena(tmp_path)
    svc.toggle_all_bots(True)

    # Verify 1 shared scan feeds all 6 active bots!
    scan_calls = 0

    def _fake_scan(asset_type=None, force_refresh=False):
        nonlocal scan_calls
        scan_calls += 1
        return {"opportunities": []}

    monkeypatch.setattr("app.services.bot_trader.compute_macro_and_rotation", lambda force_refresh=False: {"us_rotation": {"sectors": []}, "crypto_rotation": {"sectors": []}})
    monkeypatch.setattr("app.services.bot_trader.get_eurusd_rate", lambda force_refresh=False: (1.0, []))
    monkeypatch.setattr("app.services.bot_trader.run_sepa_vcp_scan", _fake_scan)
    monkeypatch.setattr("app.services.bot_trader.get_batch_ohlcv", lambda *a, **k: ({}, {}, []))

    res = svc.run_arena_cycle(asset_type="crypto", respect_market_hours=False, force_when_paused=False)
    assert res["status"] == "ok"
    assert set(res["active_bots"]) == set(BOT_IDS)
    assert len(res["active_bots"]) == 6
    assert scan_calls == 1

    # Verify fair P&L % Leaderboard ranking: 500€ bot with +10% (550€) beats 1.000€ bot with +2% (1.020€)!
    with db.connect() as conn:
        conn.execute("UPDATE bot_config SET cash_eur = 550.0 WHERE bot_id = 'minervini'")
        conn.execute("UPDATE bot_config SET cash_eur = 1020.0 WHERE bot_id = 'turtle_pyramid'")

    arena = svc.get_arena_dashboard()
    assert len(arena["leaderboard"]) == 6
    assert arena["leaderboard"][0]["bot_id"] == "minervini"
    assert arena["leaderboard"][0]["total_pnl_pct"] == 10.0
    assert arena["leaderboard"][1]["bot_id"] == "turtle_pyramid"
    assert arena["leaderboard"][1]["total_pnl_pct"] == 2.0
    assert arena["leaderboard"][1]["initial_capital_eur"] == 1000.0
    assert arena["leaderboard"][1]["risk_tier"] == "ALTO_RISCO"

    # Normalized % curves all start at 0.0 on "Início"
    curves = arena["overlay_equity_curves"]
    assert set(curves["series_pct"].keys()) == set(BOT_IDS)
    for bid in BOT_IDS:
        assert curves["series_pct"][bid][0] == 0.0
    assert curves["series_pct"]["minervini"][-1] == 10.0
    assert curves["series_pct"]["turtle_pyramid"][-1] == 2.0

    # Native reset capital: connors_rsi2 -> 1000€, minervini -> 500€
    assert svc.reset_portfolio(None, bot_id="connors_rsi2")["metrics"]["initial_capital_eur"] == 1000.0
    assert svc.reset_portfolio(None, bot_id="minervini")["metrics"]["initial_capital_eur"] == 500.0

    # FastAPI endpoints for Connors & Turtle config updates
    client = TestClient(app)
    monkeypatch.setattr(settings, "admin_password", "arena6-admin")
    monkeypatch.setattr(settings, "app_access_password", "")
    r_login = client.post("/api/auth/admin-login", json={"password": "arena6-admin"})
    hdrs = {"X-Admin-Token": r_login.json()["admin_token"]}

    r_con = client.put(
        "/api/bot/config?bot_id=connors_rsi2",
        json={"rsi2_threshold": 6.5, "connors_pure_no_stop": True, "max_stop_pct": 15.0, "max_hold_days": 8},
        headers=hdrs,
    )
    assert r_con.status_code == 200
    assert r_con.json()["dashboard"]["config"]["rsi2_threshold"] == 6.5
    assert r_con.json()["dashboard"]["config"]["connors_pure_no_stop"] is True

    r_tur = client.put(
        "/api/bot/config?bot_id=turtle_pyramid",
        json={"turtle_system_mode": "S1_S2", "risk_per_unit_pct": 1.5, "max_pyramid_units": 4, "max_total_units": 12},
        headers=hdrs,
    )
    assert r_tur.status_code == 200
    assert r_tur.json()["dashboard"]["config"]["turtle_system_mode"] == "S1_S2"
    assert r_tur.json()["dashboard"]["config"]["risk_per_unit_pct"] == 1.5

    # Restore clean defaults on default DB
    client.put(
        "/api/bot/config?bot_id=connors_rsi2",
        json={"rsi2_threshold": 10.0, "connors_pure_no_stop": False, "max_stop_pct": 12.0, "max_hold_days": 0},
        headers=hdrs,
    )
    client.put(
        "/api/bot/config?bot_id=turtle_pyramid",
        json={"turtle_system_mode": "S1", "risk_per_unit_pct": 2.0, "max_pyramid_units": 4, "max_total_units": 12},
        headers=hdrs,
    )
