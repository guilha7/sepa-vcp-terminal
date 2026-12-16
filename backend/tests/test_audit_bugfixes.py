"""
Regression tests for the 4 production audit bug fixes & calibrations:
1. Staggered APScheduler heavy jobs (no _HEAVY_JOB_LOCK collisions starving Crypto 24/7)
2. RS Rating preservation in pre-filtered US Discovery leader pools (no single-digit RS crushing)
3. 100% lazy fundamentals/news/institutional fetches (ZERO wasted HTTP calls when technicals fail)
4. Sector mapping (TradingView -> PT + Outro fallback), Institutional PP (>= 1.0x vol & 3d low stop),
   Connors RSI(2) minimum panic depth (>= 1.0% below SMA 5), DB pyramid normalization & rejection log fields.
"""

import sqlite3
import time

import numpy as np
import pandas as pd
import pytest

from app.database import Database
from app.services import scheduler as sched_mod
from app.services.bot_strategies import (
    BOT_IDS,
    qualify_candidate_for_bot,
    qualify_for_bot,
    resolve_asset_sector,
)
from app.services.bot_trader import AutonomousBotTraderService
from app.services.minervini_vcp import assign_cross_sectional_rs_ratings


class _SilentNotifier:
    def dispatch(self, *args, **kwargs):
        return {"sent": False}

    def get_channel_status(self):
        return {"telegram_configured": False}


def _clean_fund(days_to_earnings=45, sector="Technology"):
    return {
        "name": "Audit Test Inc",
        "sector": sector,
        "days_to_earnings": days_to_earnings,
        "earnings_within_14d": days_to_earnings is not None and 0 <= days_to_earnings <= 14,
        "next_earnings_date": "2099-12-15",
    }


def _clean_news(score=0.1, overall="Neutro", neg=0):
    return {
        "sentiment_summary": {"overall": overall, "average_score": score, "negative": neg},
        "items": [{"title": "Headline A"}, {"title": "Headline B"}],
    }


def _extract_cron_minutes(trigger) -> set[int]:
    """Extracts the exact set of integer minutes (0..59) from an APScheduler CronTrigger."""
    minute_field = next(f for f in trigger.fields if f.name == "minute")
    return {int(x.strip()) for x in str(minute_field).split(",")}


# ------------------------------------------------------------------
# 1. Bug #1: Staggered Heavy Scheduler Jobs (Zero Minute Overlap)
# ------------------------------------------------------------------
def test_scheduler_heavy_jobs_staggered_no_minute_collision(monkeypatch):
    monkeypatch.setattr(sched_mod.settings, "scheduler_enabled", True)
    monkeypatch.setattr(sched_mod.settings, "scheduler_macro_minutes", 15)
    sched_mod.stop_scheduler()
    try:
        sched_mod.start_scheduler()
        s = sched_mod._scheduler
        assert s is not None

        stocks_job = s.get_job("bot_scan_stocks")
        crypto_job = s.get_job("bot_scan_crypto")
        macro_job = s.get_job("macro_refresh")
        monitor_job = s.get_job("bot_monitor_positions")
        assert all(j is not None for j in (stocks_job, crypto_job, macro_job, monitor_job))

        m_stocks = _extract_cron_minutes(stocks_job.trigger)
        m_crypto = _extract_cron_minutes(crypto_job.trigger)
        m_macro = _extract_cron_minutes(macro_job.trigger)
        m_monitor = _extract_cron_minutes(monitor_job.trigger)

        assert m_stocks == {0, 15, 30, 45}
        assert m_crypto == {5, 20, 35, 50}
        assert m_macro == {9, 24, 39, 54}
        assert m_monitor == {2, 7, 12, 17, 22, 27, 32, 37, 42, 47, 52, 57}

        # Every heavy job runs on strictly disjoint minutes -> zero lock starvation!
        all_sets = [m_stocks, m_crypto, m_macro, m_monitor]
        for i in range(len(all_sets)):
            for j in range(i + 1, len(all_sets)):
                assert all_sets[i].isdisjoint(all_sets[j])
    finally:
        sched_mod.stop_scheduler()


# ------------------------------------------------------------------
# 2. Bug #2: RS Rating Never Crushes Genuine Benchmark Outperformers
# ------------------------------------------------------------------
def test_cross_sectional_rs_rating_never_crushes_outperformers():
    # Simulate a pre-filtered pool of 20 elite stocks ALL beating SPY (rs_ratio 1.05..1.43)
    pool = [
        {
            "ticker": f"WIN{i}",
            "asset_type": "stock",
            "trend_template": {
                "relative_strength": {
                    "rs_ratio": round(1.05 + i * 0.02, 4),
                    "rs_rating": 60,
                }
            },
        }
        for i in range(20)
    ]
    out = assign_cross_sectional_rs_ratings(pool)
    weakest_winner = out[0]["trend_template"]["relative_strength"]["rs_rating"]
    strongest_winner = out[-1]["trend_template"]["relative_strength"]["rs_rating"]

    # Previously, weakest_winner was crushed to RS=6 despite beating SPY by +5%!
    assert weakest_winner >= 55
    assert strongest_winner >= 95

    # Underperformers (rs_ratio < 1.0) still stay weak
    mixed = pool[:5] + [
        {
            "ticker": "LAG1",
            "asset_type": "stock",
            "trend_template": {"relative_strength": {"rs_ratio": 0.80, "rs_rating": 50}},
        }
    ]
    out_mixed = assign_cross_sectional_rs_ratings(mixed)
    laggard_rs = next(x for x in out_mixed if x["ticker"] == "LAG1")["trend_template"]["relative_strength"]["rs_rating"]
    assert laggard_rs <= 30


# ------------------------------------------------------------------
# 3. Bug #3: ZERO Wasted External Calls When Technicals Fail (All 6 Bots)
# ------------------------------------------------------------------
def test_lazy_external_fetches_zero_calls_when_technicals_fail_all_6_bots(tmp_path):
    db = Database(db_path=tmp_path / "lazy.db")
    svc = AutonomousBotTraderService(database=db, notifier=_SilentNotifier())

    # Flat sideways stock (no VCP breakout, no EP/HTF, no PP/3WT, no Squeeze, no RSI2 panic, no Donchian breakout)
    n = 220
    dates = pd.date_range("2025-04-01", periods=n, freq="B")
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(n)]
    df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": closes,
            "high": [c + 0.3 for c in closes],
            "low": [c - 0.3 for c in closes],
            "close": closes,
            "volume": [1_000_000.0] * n,
        }
    )
    bench_df = df.copy()
    cand = {
        "ticker": "FLAT",
        "asset_type": "stock",
        "price": float(df["close"].iloc[-1]),
        "score": 45.0,
        "liquidity": {"passed": True},
        "trend_template": {
            "passed": False,
            "passed_count": 3,
            "metrics": {"sma200": 100.0},
            "relative_strength": {"rs_rating": 50, "outperforms_benchmark": False},
        },
        "vcp": {"detected": False, "pivot_price": 105.0},
        "trade_plan": {"entry_pivot": 105.0},
    }

    calls = {"fund": 0, "news": 0, "inst": 0}

    def _spy_fund(tk):
        calls["fund"] += 1
        return _clean_fund()

    def _spy_news(tk, cname):
        calls["news"] += 1
        return _clean_news()

    def _spy_inst(tk):
        calls["inst"] += 1
        return {}

    for bid in BOT_IDS:
        cfg = svc.get_config(bid)
        res = qualify_candidate_for_bot(
            bot_id=bid,
            candidate=cand,
            cfg=cfg,
            ohlcv_df=df,
            benchmark_df=bench_df,
            projected_vol_val=0.9,
            get_fundamentals_fn=_spy_fund,
            get_news_fn=_spy_news,
            get_institutional_fn=_spy_inst,
            us_sector_ranks={},
            crypto_sector_ranks={},
            macro_regime_audit="VERMELHO",
        )
        assert res["status"] in ("skipped", "rejected"), f"Unexpected status on {bid}: {res}"

    # CRITICAL: ZERO external HTTP calls across all 6 bots!
    assert calls["fund"] == 0, f"Wasted fundamentals calls: {calls}"
    assert calls["news"] == 0, f"Wasted news calls: {calls}"
    assert calls["inst"] == 0, f"Wasted institutional calls: {calls}"


# ------------------------------------------------------------------
# 4A. Bug #4: TradingView Sector Mapping & "Outro" Fallback
# ------------------------------------------------------------------
def test_tradingview_sectors_mapped_and_outro_falls_back_to_fundamentals():
    assert resolve_asset_sector("ZS", "stock", candidate={"sector": "Technology Services"}) == "Tecnologia"
    assert resolve_asset_sector("NVDA", "stock", candidate={"sector": "Electronic Technology"}) == "Tecnologia"
    assert resolve_asset_sector("SLN", "stock", candidate={"sector": "Health Technology"}) == "Saúde"
    assert resolve_asset_sector("CHYM", "stock", candidate={"sector": "Finance"}) == "Financeiro"
    assert resolve_asset_sector("FIGS", "stock", candidate={"sector": "Retail Trade"}) == "Consumo Discricionário"
    assert resolve_asset_sector("CAT", "stock", candidate={"sector": "Producer Manufacturing"}) == "Indústria"
    assert resolve_asset_sector("XOM", "stock", candidate={"sector": "Energy Minerals"}) == "Energia"

    # Generic "Outro" / "Miscellaneous" on candidate MUST fall back to fundamentals sector!
    assert resolve_asset_sector(
        "ABC",
        "stock",
        fundamentals={"sector": "Healthcare"},
        candidate={"sector": "Outro"},
    ) == "Saúde"
    assert resolve_asset_sector(
        "XYZ",
        "stock",
        fundamentals={"sector": "Technology"},
        candidate={"sector": "Miscellaneous"},
    ) == "Tecnologia"


# ------------------------------------------------------------------
# 4B. Bug #4: Institucional Pocket Pivot (>= 1.0x Vol & 3-Day Low Stop)
# ------------------------------------------------------------------
def _make_institucional_pp_df(n: int = 210) -> pd.DataFrame:
    dates = pd.date_range("2025-05-01", periods=n, freq="B")
    opens, highs, lows, closes, vols = [], [], [], [], []
    px = 55.0
    for i in range(n - 1):
        if i % 3 == 0:
            px *= 0.996
            v = 650_000.0  # light down days -> Volume Rating A/B
        else:
            px *= 1.0055
            v = 1_550_000.0  # strong up days -> high Up/Down vol ratio
        opens.append(px * 0.998)
        closes.append(px)
        highs.append(px * 1.008)
        # Put a clear 3-day pullback swing low ~3.2% below close on day n-3
        if i == n - 3:
            lows.append(px * 0.968)
        else:
            lows.append(px * 0.992)
        vols.append(v)

    ema10_prev = pd.Series(closes).ewm(span=10, adjust=False).mean().iloc[-1]
    pp_open = ema10_prev * 0.998
    pp_low = ema10_prev * 0.997  # Very tight intraday low (~1.0% below close)
    pp_close = ema10_prev * 1.012
    pp_high = ema10_prev * 1.014
    opens.append(pp_open)
    lows.append(pp_low)
    highs.append(pp_high)
    closes.append(pp_close)
    vols.append(1_800_000.0)
    return pd.DataFrame(
        {"date": [d.strftime("%Y-%m-%d") for d in dates], "open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}
    )


def test_institucional_pp_rejects_low_volume_and_uses_3day_low_stop(tmp_path):
    db = Database(db_path=tmp_path / "inst.db")
    svc = AutonomousBotTraderService(database=db, notifier=_SilentNotifier())
    cfg = svc.get_config("institucional")
    df = _make_institucional_pp_df()
    px = float(df["close"].iloc[-1])
    low_3d = float(df["low"].iloc[-3:].min())
    bar_low = float(df["low"].iloc[-1])
    assert low_3d < bar_low * 0.985  # confirm 3-day low is meaningfully deeper than today's bar_low

    cand = {
        "ticker": "SPOT",
        "asset_type": "stock",
        "price": px,
        "score": 78.0,
        "liquidity": {"passed": True},
        "trend_template": {
            "passed": True,
            "relative_strength": {"rs_rating": 88, "outperforms_benchmark": True},
        },
        "vcp": {"pivot_price": px * 1.02},
    }

    # Case A: Dead volume day (0.75x < 1.0x), even though > max_down_vol_10d -> MUST NOT qualify!
    q_low_vol = qualify_for_bot(
        "institucional",
        cand,
        cfg,
        df,
        None,
        _clean_fund(),
        _clean_news(),
        0.75,
        {},
        {},
        institutional_override={"code_33_acceleration": False, "beats_last_4": 3, "insiders": {"signal": "NEUTRO"}},
    )
    assert q_low_vol["status"] == "skipped"

    # Case B: Healthy volume day (1.45x >= 1.0x) -> qualifies AND stop uses 3-day swing low buffer!
    q_ok = qualify_for_bot(
        "institucional",
        cand,
        cfg,
        df,
        None,
        _clean_fund(),
        _clean_news(),
        1.45,
        {},
        {},
        institutional_override={"code_33_acceleration": True, "beats_last_4": 4, "insiders": {"signal": "COMPRA_INSIDERS"}},
    )
    assert q_ok["status"] == "qualified"
    assert q_ok["setup_type"] == "PP"
    assert q_ok["real_stop_price"] <= round(low_3d * 0.995, 6) + 1e-5
    assert q_ok["real_risk_pct"] >= 2.5  # Not an ultra-tight ~1% noise stop!
    assert q_ok["real_risk_pct"] <= 7.0


# ------------------------------------------------------------------
# 4C. Bug #4: Connors RSI(2) Skips Flat Sideways Stock (< 1.0% below SMA 5)
# ------------------------------------------------------------------
def _make_connors_df(drop_pct: float = 4.0, steps: int = 3) -> pd.DataFrame:
    n = 225
    dates = pd.date_range("2025-04-01", periods=n, freq="B")
    # Uptrend well above SMA 200
    closes = [80.0 + i * 0.20 for i in range(n - steps)]
    base = closes[-1]
    step = drop_pct / 100.0
    for k in range(1, steps + 1):
        closes.append(base * (1.0 - step * (k / steps)))
    return pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": closes,
            "high": [c * 1.005 for c in closes],
            "low": [c * 0.995 for c in closes],
            "close": closes,
            "volume": [1_500_000.0] * n,
        }
    )


def test_connors_rsi2_skips_flat_sideways_stock_and_accepts_real_panic(tmp_path):
    db = Database(db_path=tmp_path / "connors.db")
    svc = AutonomousBotTraderService(database=db, notifier=_SilentNotifier())
    cfg = svc.get_config("connors_rsi2")

    # Case A: 7 tiny -0.1% ticks (total -0.7%, ~-0.3% below SMA5, like SLN!) -> RSI(2) < 5 but NO real panic!
    flat_df = _make_connors_df(drop_pct=0.7, steps=7)
    flat_cand = {
        "ticker": "SLN",
        "asset_type": "stock",
        "price": float(flat_df["close"].iloc[-1]),
        "score": 60.0,
        "liquidity": {"passed": True},
        "trend_template": {"relative_strength": {"rs_rating": 70}},
    }
    q_flat = qualify_for_bot("connors_rsi2", flat_cand, cfg, flat_df, None, _clean_fund(), _clean_news(), None, {}, {})
    assert q_flat["status"] == "skipped"
    assert "Pânico insuficiente" in q_flat["reason"]

    # Case B: Real -4.5% pullback below SMA 5 -> MUST qualify!
    panic_df = _make_connors_df(drop_pct=4.5)
    panic_cand = {
        "ticker": "MSFT",
        "asset_type": "stock",
        "price": float(panic_df["close"].iloc[-1]),
        "score": 72.0,
        "liquidity": {"passed": True},
        "trend_template": {"relative_strength": {"rs_rating": 82}},
    }
    q_panic = qualify_for_bot("connors_rsi2", panic_cand, cfg, panic_df, None, _clean_fund(), _clean_news(), None, {}, {})
    assert q_panic["status"] == "qualified"
    assert q_panic["setup_type"] == "RSI2_PANIC"


# ------------------------------------------------------------------
# 4D. Bug #4: DB Normalization (max_pyramid_units=1 on non-Turtle) & Rejection Logs
# ------------------------------------------------------------------
def test_database_normalizes_non_turtle_pyramid_units_and_rejection_log_fields(tmp_path):
    db_file = tmp_path / "norm.db"
    db = Database(db_path=db_file)
    # Simulate legacy 4->6 ALTER TABLE leftover values on non-Turtle bots
    with db.connect() as conn:
        conn.execute("UPDATE bot_config SET max_pyramid_units = 4, max_total_units = 12 WHERE bot_id = 'minervini'")
        conn.execute(
            """
            INSERT INTO bot_positions (
                bot_id, ticker, asset_type, setup_type, currency, fx_rate_eurusd,
                entry_price, raw_entry_price, entry_cost_eur, quantity, initial_quantity, allocated_eur,
                initial_stop_price, current_stop_price, initial_risk_pct, initial_risk_eur,
                target_2r_price, current_price, breakeven_price, max_pyramid_units, opened_at, updated_at
            ) VALUES ('minervini', 'NVDA', 'stock', 'VCP', 'USD', 1.0,
                      100.0, 99.85, 71.43, 0.71, 0.71, 71.43,
                      95.0, 95.0, 5.0, 3.57, 110.0, 100.0, 100.15, 4, ?, ?)
            """,
            (time.time(), time.time()),
        )

    # Re-run schema init (happens on every Render boot)
    db.init_schema()
    svc = AutonomousBotTraderService(database=db, notifier=_SilentNotifier())
    cfgs = svc.get_all_configs()

    for bid in BOT_IDS:
        if bid == "turtle_pyramid":
            assert cfgs[bid]["max_pyramid_units"] == 4
            assert cfgs[bid]["max_total_units"] == 12
        else:
            assert cfgs[bid]["max_pyramid_units"] == 1
            assert cfgs[bid]["max_total_units"] == cfgs[bid]["max_positions"]

    pos = svc.get_dashboard("minervini")["open_positions"][0]
    assert pos["max_pyramid_units"] == 1

    # Verify rejection logs capture pivot_price & technical_stop_pct (not None!)
    cand = {
        "ticker": "WIDE",
        "asset_type": "stock",
        "price": 102.0,
        "score": 82.0,
        "liquidity": {"passed": True},
        "trend_template": {"passed": True, "passed_count": 8, "relative_strength": {"rs_rating": 90}},
        "vcp": {"detected": True, "pivot_price": 100.0, "last_contraction_low": 88.0, "contraction_count": 3},
        "trade_plan": {"entry_pivot": 100.0, "technical_stop_pct": 14.0},
    }
    res = svc.evaluate_and_execute_candidate(
        candidate=cand,
        macro_light={"color": "red"},
        fx_rate_eurusd=1.0,
        ohlcv_df=None,
        projected_vol_override=2.0,
        bot_id="minervini",
    )
    assert res["status"] == "rejected"
    with db.connect() as conn:
        log = dict(conn.execute("SELECT * FROM bot_decision_log WHERE bot_id='minervini' AND ticker='WIDE'").fetchone())
    assert log["pivot_price"] == 100.0
    assert log["technical_stop_pct"] is not None and log["technical_stop_pct"] > 7.0
    assert log["vcp_score"] == 82.0


# ------------------------------------------------------------------
# 5. Bug #5 (Found on Live Crypto Audit): Micro-Priced Crypto (PEPE-USD ~0.000004)
#    Previously rounded AVWAP to 0.0 -> ZeroDivisionError crashed entire crypto cycle!
# ------------------------------------------------------------------
def test_micro_priced_crypto_avwap_and_all_6_bots_never_divide_by_zero(tmp_path):
    from app.services.bot_strategies import compute_connors_indicators, compute_turtle_channels
    from app.services.cloud_backup import GitHubCloudBackupService
    from app.services.quant_signals import compute_anchored_vwaps

    db = Database(db_path=tmp_path / "pepe.db")
    svc = AutonomousBotTraderService(database=db, notifier=_SilentNotifier())

    n = 210
    dates = pd.date_range("2025-05-01", periods=n, freq="D")
    # Simulate PEPE-USD rallying from 0.0000025 -> 0.0000045 (beats BTC benchmark -> passes Stage 2 & MRS > 0!)
    closes = [0.0000025 + i * 0.00000001 for i in range(n)]
    pepe_df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": [c * 0.99 for c in closes],
            "high": [c * 1.03 for c in closes],
            "low": [c * 0.97 for c in closes],
            "close": closes,
            "volume": [1e11] * n,
        }
    )
    btc_df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": [90000.0] * n,
            "high": [91000.0] * n,
            "low": [89000.0] * n,
            "close": [90000.0] * n,
            "volume": [1e9] * n,
        }
    )

    # 1. AVWAP MUST NOT round to 0.0!
    av = compute_anchored_vwaps(pepe_df)
    assert av["swing_low"] and av["swing_low"][-1]["value"] > 0.0
    assert av["ytd"] and av["ytd"][-1]["value"] > 0.0

    # 2. Connors & Turtle indicators MUST preserve micro precision (> 0)!
    ci = compute_connors_indicators(pepe_df)
    tc = compute_turtle_channels(pepe_df)
    assert ci["sma5"] > 0 and ci["sma200"] > 0
    assert tc["atr20"] > 0 and tc["donchian_high_20"] > 0 and tc["donchian_low_10"] > 0

    # 3. ALL 6 bots (especially weinstein_squeeze!) evaluate PEPE-USD with ZERO ZeroDivisionError!
    pepe_cand = {
        "ticker": "PEPE-USD",
        "asset_type": "crypto",
        "price": float(pepe_df["close"].iloc[-1]),
        "score": 72.0,
        "liquidity": {"passed": True},
        "trend_template": {
            "passed": True,
            "passed_count": 8,
            "metrics": {"sma200": ci["sma200"]},
            "relative_strength": {"rs_rating": 85, "outperforms_benchmark": True},
        },
        "vcp": {"detected": False, "pivot_price": float(pepe_df["close"].iloc[-1]) * 1.01},
        "trade_plan": {"entry_pivot": float(pepe_df["close"].iloc[-1]) * 1.01},
    }
    for bid in BOT_IDS:
        cfg = svc.get_config(bid)
        res = qualify_for_bot(
            bid,
            pepe_cand,
            cfg,
            pepe_df,
            btc_df,
            None,
            _clean_news(),
            1.2,
            {},
            {},
        )
        assert res["status"] in ("qualified", "rejected", "skipped")

    # 4. Cloud backup import also normalizes legacy non-Turtle max_pyramid_units=4 -> 1!
    backup_svc = GitHubCloudBackupService(database=db, token="t", repo="u/r")
    snap, _ = backup_svc.export_state_snapshot()
    for row in snap["tables"]["bot_config"]:
        if row["bot_id"] == "minervini":
            row["max_pyramid_units"] = 4
            row["max_total_units"] = 12
    backup_svc.import_state_snapshot(snap)
    assert svc.get_config("minervini")["max_pyramid_units"] == 1
    assert svc.get_config("minervini")["max_total_units"] == 7
    assert svc.get_config("turtle_pyramid")["max_pyramid_units"] == 4
    assert svc.get_config("turtle_pyramid")["max_total_units"] == 12

