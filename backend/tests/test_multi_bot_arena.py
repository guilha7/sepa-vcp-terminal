import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import Database
from app.main import app
from app.services.bot_strategies import BOT_IDS, qualify_for_bot
from app.services.bot_trader import AutonomousBotTraderService
from app.services.cloud_backup import GitHubCloudBackupService
from app.services.notifications import NotificationService


class _CapturingNotifier(NotificationService):
    def __init__(self, database: Database):
        super().__init__(database=database)
        self.sent: list[dict] = []

    def dispatch(self, title, message, level="info", category="SYSTEM", ticker=None, persist_alert=True):
        if persist_alert:
            self.db.add_alert(level=level, category=category, message=f"{title}: {message}", ticker=ticker)
        self.sent.append({"title": title, "message": message, "level": level, "category": category, "ticker": ticker})
        return {"telegram": True, "discord": False, "errors": []}


def _make_arena(tmp_path: Path) -> tuple[AutonomousBotTraderService, _CapturingNotifier, Database]:
    test_db = Database(db_path=tmp_path / "arena_test.db")
    test_db.init_schema()
    notifier = _CapturingNotifier(test_db)
    svc = AutonomousBotTraderService(database=test_db, notifier=notifier)
    return svc, notifier, test_db


def _clean_news() -> dict:
    return {
        "sentiment_summary": {"overall": "Positivo", "average_score": 0.30, "negative": 0, "positive": 3},
        "items": [{"title": "Strong momentum and institutional demand"}],
    }


def _clean_fund(days_to_earnings: int = 45, sector: str = "Technology") -> dict:
    return {
        "name": "Leader Corp",
        "sector": sector,
        "earnings_within_14d": 0 <= days_to_earnings <= 14,
        "days_to_earnings": days_to_earnings,
        "next_earnings_date": "2026-09-01",
    }


def _make_benchmark_df(n: int = 260, drift: float = 0.0002) -> pd.DataFrame:
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    closes = [400.0 * ((1.0 + drift) ** i) for i in range(n)]
    return pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": closes,
            "high": [c * 1.004 for c in closes],
            "low": [c * 0.996 for c in closes],
            "close": closes,
            "volume": [40_000_000.0] * n,
        }
    )


# ------------------------------------------------------------------
# 1. Idempotent Legacy Single-Bot -> 4-Bot SQLite Migration & Isolation
# ------------------------------------------------------------------
def test_legacy_single_bot_sqlite_migrates_losslessly_to_4_bots(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    # Create an authentic pre-Arena legacy SQLite DB (id=1, ticker UNIQUE, date PRIMARY KEY)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE bot_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            initial_capital_eur REAL NOT NULL DEFAULT 500.0,
            cash_eur REAL NOT NULL DEFAULT 500.0,
            max_positions INTEGER NOT NULL DEFAULT 7,
            max_stop_pct REAL NOT NULL DEFAULT 7.0,
            slippage_fee_pct REAL NOT NULL DEFAULT 0.15,
            trailing_ma_mode TEXT NOT NULL DEFAULT 'EMA10',
            cooldown_days INTEGER NOT NULL DEFAULT 5,
            min_vcp_score REAL NOT NULL DEFAULT 65.0,
            updated_at REAL NOT NULL
        );
        INSERT INTO bot_config VALUES (1, 1, 500.0, 428.57, 7, 7.0, 0.15, 'EMA10', 5, 65.0, 1700000000.0);

        CREATE TABLE bot_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker TEXT NOT NULL UNIQUE,
            asset_type TEXT NOT NULL,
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
            unrealized_pnl_eur REAL NOT NULL DEFAULT 0.0,
            unrealized_pnl_pct REAL NOT NULL DEFAULT 0.0,
            vcp_score REAL NOT NULL DEFAULT 82.0,
            macro_regime TEXT NOT NULL DEFAULT '',
            entry_reason TEXT NOT NULL DEFAULT 'Legacy VCP',
            entry_snapshot_json TEXT NOT NULL DEFAULT '{}',
            opened_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        INSERT INTO bot_positions (
            ticker, asset_type, currency, fx_rate_eurusd, entry_price, raw_entry_price,
            entry_cost_eur, quantity, initial_quantity, allocated_eur,
            initial_stop_price, current_stop_price, initial_risk_pct, initial_risk_eur,
            target_2r_price, current_price, breakeven_price, opened_at, updated_at
        ) VALUES ('NVDA', 'stock', 'USD', 1.0, 100.15, 100.0, 71.43, 0.713, 0.713, 71.43,
                  95.5, 95.5, 4.64, 3.31, 109.45, 103.0, 100.3, 1700000000.0, 1700000100.0);

        CREATE TABLE bot_equity_history (
            date TEXT PRIMARY KEY,
            equity_eur REAL NOT NULL,
            cash_eur REAL NOT NULL,
            invested_eur REAL NOT NULL,
            open_positions INTEGER NOT NULL DEFAULT 0,
            cumulative_pnl_eur REAL NOT NULL DEFAULT 0.0,
            updated_at REAL NOT NULL
        );
        INSERT INTO bot_equity_history VALUES ('2026-12-01', 502.0, 428.57, 73.43, 1, 2.0, 1700000100.0);
        """
    )
    conn.commit()
    conn.close()

    # Run init_schema TWICE to prove 100% idempotency!
    migrated_db = Database(db_path=db_path)
    migrated_db.init_schema()

    svc = AutonomousBotTraderService(database=migrated_db, notifier=_CapturingNotifier(migrated_db))
    all_cfgs = svc.get_all_configs()
    assert set(all_cfgs.keys()) == set(BOT_IDS)
    # Legacy minervini state preserved!
    assert all_cfgs["minervini"]["enabled"] == 1
    assert all_cfgs["minervini"]["cash_eur"] == pytest.approx(428.57, abs=0.01)
    # Other 3 bots seeded cleanly at 500€ paused!
    for other in ("qullamaggie", "institucional", "weinstein_squeeze"):
        assert all_cfgs[other]["cash_eur"] == 500.0
        assert all_cfgs[other]["enabled"] == 0

    min_dash = svc.get_dashboard("minervini")
    assert len(min_dash["open_positions"]) == 1
    assert min_dash["open_positions"][0]["ticker"] == "NVDA"
    assert any(pt["label"] == "2026-12-01" for pt in min_dash["equity_curve"])

    # Two DIFFERENT bots can hold the exact same ticker ('NVDA') simultaneously!
    with migrated_db.connect() as c2:
        c2.execute(
            """
            INSERT INTO bot_positions (
                bot_id, ticker, asset_type, setup_type, currency, fx_rate_eurusd,
                entry_price, raw_entry_price, entry_cost_eur, quantity, initial_quantity, allocated_eur,
                initial_stop_price, current_stop_price, initial_risk_pct, initial_risk_eur,
                target_2r_price, current_price, breakeven_price, opened_at, updated_at
            ) VALUES ('qullamaggie', 'NVDA', 'stock', 'EP', 'USD', 1.0,
                      110.16, 110.0, 71.43, 0.648, 0.648, 71.43,
                      104.0, 104.0, 5.59, 4.0, 122.48, 110.0, 110.33, 1700001000.0, 1700001000.0)
            """
        )
    assert len(svc.get_dashboard("qullamaggie")["open_positions"]) == 1


# ------------------------------------------------------------------
# 2. Bot 2: Qullamaggie (ADR% filter, EP day-0 earnings exemption, LOD <= 1x ADR, 4-day >= 1.5R partial + SMA10)
# ------------------------------------------------------------------
def _make_ep_df(n: int = 80, adr_half_range: float = 0.032, gap_mult: float = 1.10, vol_mult: float = 4.0) -> pd.DataFrame:
    dates = pd.date_range("2026-01-01", periods=n, freq="B")
    opens, highs, lows, closes, vols = [], [], [], [], []
    for i in range(n - 1):
        base = 50.0 + (i * 0.08)
        opens.append(base)
        closes.append(base * 1.002)
        highs.append(base * (1.0 + adr_half_range))
        lows.append(base * (1.0 - adr_half_range))
        vols.append(1_000_000.0)
    prev_c = closes[-1]
    ep_open = prev_c * gap_mult
    ep_low = ep_open * 0.992
    ep_high = ep_open * 1.045
    ep_close = ep_open * 1.038  # Strong close in upper half, tight LOD ~4.4% (< ADR ~6.4%)
    opens.append(ep_open)
    lows.append(ep_low)
    highs.append(ep_high)
    closes.append(ep_close)
    vols.append(1_000_000.0 * vol_mult)
    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def test_qullamaggie_ep_day0_earnings_allowed_adr_filter_and_4day_partial_exit(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)
    cfg = svc.get_config("qullamaggie")

    # A. Slow stock (ADR ~1.2% < 4%) -> MUST REJECT!
    slow_df = _make_ep_df(adr_half_range=0.006, gap_mult=1.10, vol_mult=4.0)
    slow_cand = {"ticker": "SLOW", "asset_type": "stock", "price": float(slow_df["close"].iloc[-1]), "score": 70, "liquidity": {"passed": True}}
    q_slow = qualify_for_bot("qullamaggie", slow_cand, cfg, slow_df, None, _clean_fund(0), _clean_news(), 4.0, {}, {})
    assert q_slow["status"] == "rejected"
    assert "ADR%" in q_slow["reason"]

    # B. Authentic EP on Day-0 Earnings (days_to_earnings=0 -> ALLOWED!)
    ep_df = _make_ep_df(adr_half_range=0.032, gap_mult=1.10, vol_mult=4.0)
    ep_price = float(ep_df["close"].iloc[-1])
    ep_cand = {
        "ticker": "CRWD",
        "asset_type": "stock",
        "price": ep_price,
        "score": 80,
        "liquidity": {"passed": True},
        "trend_template": {"passed": True, "relative_strength": {"rs_rating": 90}},
        "vcp": {"pivot_price": ep_price * 0.99},
    }
    res_open = svc.evaluate_and_execute_candidate(
        candidate=ep_cand,
        macro_light={},
        fx_rate_eurusd=1.0,
        ohlcv_df=ep_df,
        fundamentals_override=_clean_fund(days_to_earnings=0),  # Day-0 Earnings catalyst!
        news_override=_clean_news(),
        projected_vol_override=4.0,
        bot_id="qullamaggie",
    )
    assert res_open["status"] == "opened"
    pos = res_open["position"]
    assert pos["bot_id"] == "qullamaggie"
    assert pos["setup_type"] == "EP"
    assert any("[QULLAMAGGIE]" in n["title"] and "EP" in n["title"] for n in notifier.sent)

    # C. Qullamaggie 4-Session Partial Exit (>= 1.5R after 4 days, BEFORE hitting 2.0R!) + SMA 10 trailing
    svc.update_config({"partial_exit_pct": 40.0}, bot_id="qullamaggie")
    # Backdate opened_at by 4.5 days to simulate 4 sessions elapsed
    with svc.db.connect() as conn:
        conn.execute("UPDATE bot_positions SET opened_at = ? WHERE id = ?", (time.time() - 4.5 * 86400, pos["id"]))

    entry_px = pos["entry_price"]
    risk_1r = entry_px - pos["initial_stop_price"]
    px_16r = entry_px + 1.6 * risk_1r  # >= 1.5R and < 2.0R!

    mon1 = svc.monitor_open_positions(
        bot_id="qullamaggie",
        market_overrides={
            "CRWD": {
                "open": px_16r * 0.99,
                "high": px_16r * 1.005,
                "low": px_16r * 0.985,
                "close": px_16r,
                "bar_date": "2099-02-10",
                "completed_close": px_16r,
                "completed_date": "2099-02-10",
                "completed_ma_map": {"SMA10": entry_px, "SMA20": entry_px * 0.98},
                "latest_ma_map": {"SMA10": entry_px, "SMA20": entry_px * 0.98},
            }
        },
    )
    assert len(mon1["partials"]) == 1
    assert len(mon1["closed"]) == 0
    # Verify 40% was sold -> 60% remains + stop moved to breakeven!
    p_after = svc.get_dashboard("qullamaggie")["open_positions"][0]
    assert p_after["quantity"] == pytest.approx(pos["initial_quantity"] * 0.60, rel=1e-2)
    assert p_after["current_stop_price"] == pytest.approx(pos["breakeven_price"], rel=1e-4)

    # Remaining 60% closes on completed daily close below SMA 10!
    mon2 = svc.monitor_open_positions(
        bot_id="qullamaggie",
        market_overrides={
            "CRWD": {
                "open": px_16r * 1.05,
                "high": px_16r * 1.06,
                "low": px_16r * 1.01,
                "close": px_16r * 1.02,
                "bar_date": "2099-02-20",
                "completed_close": px_16r * 1.02,
                "completed_date": "2099-02-20",
                "completed_ma_map": {"SMA10": px_16r * 1.04, "SMA20": px_16r * 0.99},
                "latest_ma_map": {"SMA10": px_16r * 1.04, "SMA20": px_16r * 0.99},
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon2["closed"]) == 1
    assert mon2["closed"][0]["exit_type"] == "TRAILING_SMA10"


# ------------------------------------------------------------------
# 3. Bot 3: Institucional (Vol Rating A/B, Pocket Pivot, 8-Week Hold Rule & 2 Closes < EMA10)
# ------------------------------------------------------------------
def _make_pocket_pivot_df(n: int = 210, bullish_vol: bool = True) -> pd.DataFrame:
    dates = pd.date_range("2025-05-01", periods=n, freq="B")
    closes = []
    opens = []
    highs = []
    lows = []
    vols = []
    cur = 50.0
    for i in range(n - 11):
        # Gentle uptrend with genuine down-close pullback days every 3rd bar
        is_pullback = (i % 3 == 2)
        nxt = cur - 0.25 if is_pullback else cur + 0.45
        opens.append(cur)
        closes.append(nxt)
        highs.append(max(cur, nxt) * 1.012)
        lows.append(min(cur, nxt) * 0.988)
        if bullish_vol:
            vols.append(900_000.0 if is_pullback else 2_500_000.0)
        else:
            vols.append(4_500_000.0 if is_pullback else 600_000.0)
        cur = nxt

    # 10 sessions of quiet base right near EMA10 (down days have low volume ~900k in bullish case)
    anchor = closes[-1]
    for k in range(10):
        delta = -0.35 if k % 2 == 0 else 0.40
        c = anchor + delta
        opens.append(anchor)
        closes.append(c)
        highs.append(max(anchor, c) * 1.006)
        lows.append(min(anchor, c) * 0.994)
        if bullish_vol:
            vols.append(900_000.0 if delta < 0 else 1_800_000.0)
        else:
            vols.append(4_500_000.0 if delta < 0 else 500_000.0)

    # Final bar: Pocket Pivot launching right off EMA10 on 2.8M vol (> 900k max down vol!)
    prev_c = closes[-1]
    pp_c = prev_c * 1.018
    opens.append(prev_c * 1.001)
    closes.append(pp_c)
    lows.append(prev_c * 0.997)
    highs.append(pp_c * 1.005)
    vols.append(2_800_000.0)

    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def test_institucional_volume_rating_pocket_pivot_8w_hold_and_2day_ema10_exit(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)

    # A. Distribution Volume Rating D/E -> REJECTED!
    bad_df = _make_pocket_pivot_df(bullish_vol=False)
    bad_cand = {"ticker": "DIST", "asset_type": "stock", "price": float(bad_df["close"].iloc[-1]), "score": 70, "trend_template": {"relative_strength": {"rs_rating": 80, "outperforms_benchmark": True}}}
    r_bad = svc.evaluate_and_execute_candidate(
        bad_cand, {}, 1.0, ohlcv_df=bad_df, fundamentals_override=_clean_fund(), news_override=_clean_news(),
        projected_vol_override=2.5, institutional_override={"available": False}, bot_id="institucional",
    )
    assert r_bad["status"] == "rejected"
    assert "Volume Rating insuficiente" in r_bad["reason"]

    # B. Valid Pocket Pivot with Grade A + Code 33 + Insiders Buy
    pp_df = _make_pocket_pivot_df(bullish_vol=True)
    pp_px = float(pp_df["close"].iloc[-1])
    pp_cand = {
        "ticker": "PLTR",
        "asset_type": "stock",
        "price": pp_px,
        "score": 85,
        "trend_template": {"passed": True, "relative_strength": {"rs_rating": 92, "outperforms_benchmark": True}},
        "vcp": {"pivot_price": pp_px * 1.01},
    }
    inst_data = {"available": True, "code_33_acceleration": True, "beats_last_4": 4, "insiders": {"signal": "COMPRA_INSIDERS"}, "short_interest": {"institutional_held_pct": 65.0}}
    r_open = svc.evaluate_and_execute_candidate(
        pp_cand, {}, 1.0, ohlcv_df=pp_df, fundamentals_override=_clean_fund(), news_override=_clean_news(),
        projected_vol_override=2.8, institutional_override=inst_data, bot_id="institucional",
    )
    assert r_open["status"] == "opened"
    pos = r_open["position"]
    assert pos["setup_type"] == "PP"
    assert any("[INSTITUCIONAL]" in n["title"] and "PP" in n["title"] for n in notifier.sent)

    # C. Trigger O'Neil 8-Week Hold Rule (+22% gain within 5 days -> NO early partial, badge active, stop->BE!)
    px_up22 = pos["entry_price"] * 1.22
    mon_8w = svc.monitor_open_positions(
        bot_id="institucional",
        market_overrides={
            "PLTR": {
                "open": px_up22 * 0.98,
                "high": px_up22 * 1.01,
                "low": px_up22 * 0.97,
                "close": px_up22,
                "bar_date": "2099-03-05",
                "completed_close": px_up22,
                "completed_date": "2099-03-05",
                "completed_ma_map": {"EMA10": px_up22 * 0.95, "SMA50": pos["entry_price"] * 1.05},
                "latest_ma_map": {"EMA10": px_up22 * 0.95, "SMA50": pos["entry_price"] * 1.05},
            }
        },
    )
    assert len(mon_8w["partials"]) == 0  # NO early partial sold!
    assert len(mon_8w["closed"]) == 0
    p_8w = svc.get_dashboard("institucional")["open_positions"][0]
    assert p_8w["hold_8w_rule_active"] == 1
    assert p_8w["quantity"] == pytest.approx(pos["initial_quantity"], rel=1e-4)  # Still 100% held!
    assert p_8w["current_stop_price"] == pytest.approx(pos["breakeven_price"], rel=1e-4)

    # D. Test Morales 2 Consecutive Daily Closes Below EMA 10 (after 8 weeks expire)
    with svc.db.connect() as conn:
        conn.execute("UPDATE bot_positions SET opened_at = ?, partial_2r_taken = 1 WHERE id = ?", (time.time() - 60 * 86400, pos["id"]))

    # Day 1 below EMA10 -> counter becomes 1, stays OPEN!
    mon_d1 = svc.monitor_open_positions(
        bot_id="institucional",
        market_overrides={
            "PLTR": {
                "open": px_up22,
                "high": px_up22,
                "low": px_up22 * 0.97,
                "close": px_up22 * 0.98,
                "bar_date": "2099-05-01",
                "completed_close": px_up22 * 0.98,
                "completed_date": "2099-05-01",
                "completed_ma_map": {"EMA10": px_up22 * 0.99, "SMA50": pos["entry_price"] * 1.05},
                "latest_ma_map": {"EMA10": px_up22 * 0.99, "SMA50": pos["entry_price"] * 1.05},
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_d1["closed"]) == 0
    assert svc.get_dashboard("institucional")["open_positions"][0]["consecutive_ma_closes_below"] == 1

    # Day 2 consecutive close below EMA10 -> CLOSES as TRAILING_EMA10_2D!
    mon_d2 = svc.monitor_open_positions(
        bot_id="institucional",
        market_overrides={
            "PLTR": {
                "open": px_up22 * 0.97,
                "high": px_up22 * 0.98,
                "low": px_up22 * 0.96,
                "close": px_up22 * 0.97,
                "bar_date": "2099-05-02",
                "completed_close": px_up22 * 0.97,
                "completed_date": "2099-05-02",
                "completed_ma_map": {"EMA10": px_up22 * 0.99, "SMA50": pos["entry_price"] * 1.05},
                "latest_ma_map": {"EMA10": px_up22 * 0.99, "SMA50": pos["entry_price"] * 1.05},
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_d2["closed"]) == 1
    assert mon_d2["closed"][0]["exit_type"] == "TRAILING_EMA10_2D"


# ------------------------------------------------------------------
# 4. Bot 4: Weinstein & TTM Squeeze (Stage 2 + MRS > 0 + AVWAP + 4-bar Squeeze Fire + Stage 3/4 exit)
# ------------------------------------------------------------------
def _make_weinstein_squeeze_fire_df(n: int = 230) -> pd.DataFrame:
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    opens, highs, lows, closes, vols = [], [], [], [], []
    # Steady Stage 2 uptrend outperforming benchmark (40 -> 100)
    for i in range(n - 12):
        c = 40.0 + (60.0 * i / (n - 13))
        opens.append(c * 0.995)
        closes.append(c)
        highs.append(c * 1.022)
        lows.append(c * 0.978)
        vols.append(1_200_000.0)

    # 11 ultra-tight bars -> BB(20, 2) compresses INSIDE KC(20, 1.5*ATR20) for >= 6 consecutive bars!
    base = closes[-1]
    for k in range(11):
        c = base + (0.04 if k % 2 == 0 else -0.02)
        opens.append(base)
        closes.append(c)
        highs.append(c + 0.15)
        lows.append(c - 0.15)
        vols.append(900_000.0)

    # Final bar: Squeeze Fire breakout with rising positive momentum + 2.2x volume!
    fire_c = base * 1.032
    opens.append(base * 1.002)
    closes.append(fire_c)
    lows.append(base * 0.998)
    highs.append(fire_c * 1.005)
    vols.append(2_600_000.0)

    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def test_weinstein_squeeze_fire_entry_and_stage34_exit(tmp_path):
    svc, notifier, _ = _make_arena(tmp_path)
    bench = _make_benchmark_df(n=240, drift=0.0001)
    sq_df = _make_weinstein_squeeze_fire_df(n=230)
    px = float(sq_df["close"].iloc[-1])

    cand = {
        "ticker": "ANET",
        "asset_type": "stock",
        "price": px,
        "score": 82,
        "trend_template": {"passed": True, "relative_strength": {"rs_rating": 88}},
        "vcp": {"pivot_price": px * 0.99},
    }
    res = svc.evaluate_and_execute_candidate(
        cand, {}, 1.0, ohlcv_df=sq_df, benchmark_df=bench,
        fundamentals_override=_clean_fund(), news_override=_clean_news(),
        projected_vol_override=2.2, bot_id="weinstein_squeeze",
    )
    assert res["status"] == "opened"
    pos = res["position"]
    assert pos["bot_id"] == "weinstein_squeeze"
    assert pos["setup_type"] in ("SQUEEZE_FIRE", "STAGE_1_2")
    assert any("[WEINSTEIN]" in n["title"] for n in notifier.sent)

    # Simulate partial 2R taken, then Weinstein Stage 3/4 transition (close < SMA150 with negative slope) -> closes!
    with svc.db.connect() as conn:
        conn.execute("UPDATE bot_positions SET partial_2r_taken = 1, current_stop_price = breakeven_price WHERE id = ?", (pos["id"],))

    mon_exit = svc.monitor_open_positions(
        bot_id="weinstein_squeeze",
        market_overrides={
            "ANET": {
                "open": pos["entry_price"] * 1.15,
                "high": pos["entry_price"] * 1.16,
                "low": pos["entry_price"] * 1.12,
                "close": pos["entry_price"] * 1.13,
                "bar_date": "2099-06-01",
                "completed_close": pos["entry_price"] * 1.13,
                "completed_date": "2099-06-01",
                "completed_ma_map": {
                    "SMA50": pos["entry_price"] * 1.10,   # Above SMA50...
                    "SMA150": pos["entry_price"] * 1.15,  # ...but BELOW declining SMA150 -> Stage 3/4!
                },
                "latest_ma_map": {"SMA50": pos["entry_price"] * 1.10, "SMA150": pos["entry_price"] * 1.15},
                "sma150_slope_pct": -0.8,
                "force_daily_close_check": True,
            }
        },
    )
    assert len(mon_exit["closed"]) == 1
    assert mon_exit["closed"][0]["exit_type"] == "TRAILING_STAGE3_4"


# ------------------------------------------------------------------
# 5. 1-Fetch -> 4-Brains Shared Collector & Multi-Bot Cloud Backup + Arena API
# ------------------------------------------------------------------
def test_arena_1_fetch_feeds_all_4_active_bots_without_duplicate_downloads(tmp_path, monkeypatch):
    svc, _, _ = _make_arena(tmp_path)
    svc.toggle_all_bots(True)

    scan_calls = 0
    batch_calls = 0

    def _fake_scan(asset_type=None, force_refresh=False):
        nonlocal scan_calls
        scan_calls += 1
        return {"opportunities": []}

    def _fake_batch(tickers, period="15mo", force_refresh=False, **kwargs):
        nonlocal batch_calls
        batch_calls += 1
        return {}, {}, []

    monkeypatch.setattr("app.services.bot_trader.compute_macro_and_rotation", lambda force_refresh=False: {"us_rotation": {"sectors": []}, "crypto_rotation": {"sectors": []}})
    monkeypatch.setattr("app.services.bot_trader.get_eurusd_rate", lambda force_refresh=False: (1.0, []))
    monkeypatch.setattr("app.services.bot_trader.get_ohlcv", lambda tk, period="15mo", force_refresh=False: (_make_benchmark_df(60), "yfinance", []))
    monkeypatch.setattr("app.services.bot_trader.run_sepa_vcp_scan", _fake_scan)
    monkeypatch.setattr("app.services.bot_trader.get_batch_ohlcv", _fake_batch)

    res = svc.run_arena_cycle(asset_type="crypto", respect_market_hours=False, force_when_paused=False)
    assert res["status"] == "ok"
    assert set(res["active_bots"]) == set(BOT_IDS)
    # CRITICAL FOR RENDER FREE TIER: scan fetched ONCE for all 4 bots!
    assert scan_calls == 1


def test_arena_api_and_cloud_backup_roundtrip_all_4_bots(tmp_path, monkeypatch):
    # Cloud Backup roundtrip with multiple bots active
    db1 = Database(db_path=tmp_path / "b1.db")
    svc1 = AutonomousBotTraderService(database=db1, notifier=_CapturingNotifier(db1))
    svc1.update_config({"enabled": True, "trailing_ma_mode": "SMA20", "partial_exit_pct": 40.0}, bot_id="qullamaggie")
    svc1.update_config({"enabled": True, "trailing_ma_mode": "SMA150"}, bot_id="weinstein_squeeze")

    cb1 = GitHubCloudBackupService(database=db1, token="ghp_test", repo="owner/repo")
    snap, _ = cb1.export_state_snapshot()

    db2 = Database(db_path=tmp_path / "b2.db")
    cb2 = GitHubCloudBackupService(database=db2, token="ghp_test", repo="owner/repo")
    cb2.import_state_snapshot(snap)
    svc2 = AutonomousBotTraderService(database=db2, notifier=_CapturingNotifier(db2))
    assert svc2.get_config("qullamaggie")["enabled"] == 1
    assert svc2.get_config("qullamaggie")["partial_exit_pct"] == 40.0
    assert svc2.get_config("weinstein_squeeze")["trailing_ma_mode"] == "SMA150"

    # Arena FastAPI routes + Admin gate
    client = TestClient(app)
    monkeypatch.setattr(settings, "admin_password", "arena-admin")
    monkeypatch.setattr(settings, "app_access_password", "")

    r_arena = client.get("/api/bot/arena")
    assert r_arena.status_code == 200
    body = r_arena.json()
    assert len(body["leaderboard"]) == len(BOT_IDS)
    assert set(body["overlay_equity_curves"]["series"].keys()) == set(BOT_IDS)

    # Non-admin blocked from toggle-all
    assert client.post("/api/bot/toggle-all", json={"enabled": True}).status_code == 403

    r_login = client.post("/api/auth/admin-login", json={"password": "arena-admin"})
    hdrs = {"X-Admin-Token": r_login.json()["admin_token"]}

    # Invalid trailing mode for Minervini rejected cleanly (400)
    r_bad_ma = client.put("/api/bot/config?bot_id=minervini", json={"trailing_ma_mode": "AVWAP"}, headers=hdrs)
    assert r_bad_ma.status_code == 400

    # Valid trailing mode for Weinstein accepted (200)
    r_good_ma = client.put("/api/bot/config?bot_id=weinstein_squeeze", json={"trailing_ma_mode": "AVWAP"}, headers=hdrs)
    assert r_good_ma.status_code == 200
    assert r_good_ma.json()["config"]["trailing_ma_mode"] == "AVWAP"
    client.put("/api/bot/config?bot_id=weinstein_squeeze", json={"trailing_ma_mode": "SMA50"}, headers=hdrs)
