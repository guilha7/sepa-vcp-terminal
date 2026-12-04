from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import Database
from app.main import app
from app.services.bot_trader import (
    AutonomousBotTraderService,
    is_us_post_close_window_lisbon,
    is_us_stock_market_hours_lisbon,
)
from app.services.minervini_vcp import compute_trade_plan, detect_vcp
from app.services.notifications import NotificationService


class CapturingNotifier(NotificationService):
    def __init__(self, database: Database):
        super().__init__(database=database)
        self.dispatched: list[dict] = []

    def dispatch(
        self,
        title: str,
        message: str,
        level: str = "info",
        category: str = "SYSTEM",
        ticker: str | None = None,
        persist_alert: bool = True,
    ) -> dict:
        if persist_alert:
            self.db.add_alert(level=level, category=category, message=f"{title}: {message}", ticker=ticker)
        self.dispatched.append(
            {
                "title": title,
                "message": message,
                "level": level,
                "category": category,
                "ticker": ticker,
            }
        )
        return {"telegram": True, "discord": False, "errors": []}


def _make_bot(tmp_path: Path) -> tuple[AutonomousBotTraderService, CapturingNotifier]:
    test_db = Database(db_path=tmp_path / "bot_test.db")
    test_db.init_schema()
    notifier = CapturingNotifier(test_db)
    svc = AutonomousBotTraderService(database=test_db, notifier=notifier)
    return svc, notifier


def _make_candidate(
    ticker: str = "NVDA",
    asset_type: str = "stock",
    price: float = 101.0,
    pivot: float = 100.0,
    last_low: float = 96.0,
    score: float = 82.0,
    contractions: list[float] | None = None,
) -> dict:
    return {
        "ticker": ticker,
        "asset_type": asset_type,
        "price": price,
        "score": score,
        "status": "BREAKOUT",
        "trend_template": {
            "passed": True,
            "passed_count": 8,
            "relative_strength": {"rs_rating": 92},
        },
        "vcp": {
            "detected": True,
            "breakout_signal": True,
            "pivot_price": pivot,
            "distance_to_pivot_pct": round(((price - pivot) / pivot) * 100.0, 2),
            "last_contraction_low": last_low,
            "tight_low": last_low,
            "contraction_count": 3,
            "contractions_pct": contractions or [18.5, 9.2, 4.1],
            "breakout_volume_ratio": 2.1,
        },
        "trade_plan": {
            "entry_pivot": pivot,
            "technical_stop_price": round(last_low * 0.995, 4),
            "technical_stop_pct": round(((pivot - last_low * 0.995) / pivot) * 100.0, 2),
        },
    }


def _green_macro() -> dict:
    return {"color": "green", "regime": "RISK_ON", "label": "Verde (Risk-On)"}


def _yellow_macro() -> dict:
    return {"color": "yellow", "regime": "CAUTELA", "label": "Amarelo (Cautela)"}


def _red_macro() -> dict:
    return {"color": "red", "regime": "RISK_OFF", "label": "Vermelho (Risk-Off)"}


def _clean_fundamentals() -> dict:
    return {"name": "NVIDIA Corp", "earnings_within_14d": False, "days_to_earnings": 45, "next_earnings_date": "2026-08-20"}


def _clean_news() -> dict:
    return {
        "sentiment_summary": {"overall": "Positivo", "average_score": 0.35, "negative": 0, "positive": 4},
        "items": [{"title": "Strong AI chip demand lifts outlook"}],
    }


# ------------------------------------------------------------------
# 1. VCP Detector Refinements (Highest-Peak Base Start & True Stop)
# ------------------------------------------------------------------
def test_vcp_ignores_pre_rally_gap_and_computes_real_technical_stop():
    """
    Constructs a base preceded by a sharp rally/gap (40 -> 150) where early pre-gap
    oscillations MUST be ignored, contractions start from the highest base peak (150)
    and narrow progressively (-20% -> -8% -> -4%), and the real technical stop sits
    0.5% below the final contraction's low (never a blind percentage below pivot!).
    """
    n = 140
    dates = pd.date_range("2025-06-01", periods=n, freq="B")
    closes = np.zeros(n)
    highs = np.zeros(n)
    lows = np.zeros(n)
    opens = np.zeros(n)
    vols = np.full(n, 2_000_000.0)

    # Pre-base chaotic chop + huge gap up (indices 0..64): MUST BE IGNORED
    for i in range(60):
        c = 50.0 + (8.0 * np.sin(i / 3.0))
        closes[i] = c
        opens[i] = c
        highs[i] = c * 1.04
        lows[i] = c * 0.96
    # Sharp vertical rally / earnings gap from 55 -> 150 (indices 60..69)
    for k, val in enumerate(np.linspace(65.0, 150.0, 10)):
        idx = 60 + k
        closes[idx] = val
        opens[idx] = val * 0.98
        highs[idx] = val * 1.005
        lows[idx] = val * 0.97

    # Current base starts at highest peak 150.0 (index 70..138)
    # T1 (~20%): 150 -> 120 -> 148
    seg1 = np.concatenate([np.linspace(150.0, 120.0, 14), np.linspace(122.0, 148.0, 14)])
    for k, val in enumerate(seg1):
        idx = 70 + k
        closes[idx] = val
        opens[idx] = val
        highs[idx] = min(val * 1.005, 150.0)
        lows[idx] = val * 0.995

    # T2 (~9%): 148 -> 135 -> 149
    seg2 = np.concatenate([np.linspace(148.0, 135.0, 10), np.linspace(136.5, 149.0, 10)])
    for k, val in enumerate(seg2):
        idx = 98 + k
        closes[idx] = val
        opens[idx] = val
        highs[idx] = min(val * 1.004, 150.0)
        lows[idx] = val * 0.996
        vols[idx] = 1_400_000.0

    # T3 (~4%): 149 -> 143.5 -> 149.5 (last contraction low ~ 143.2)
    seg3 = np.concatenate([np.linspace(149.0, 143.5, 10), np.linspace(144.2, 149.5, 11)])
    for k, val in enumerate(seg3):
        idx = 118 + k
        closes[idx] = val
        opens[idx] = val
        highs[idx] = min(val * 1.003, 150.0)
        lows[idx] = val * 0.998
        vols[idx] = 750_000.0

    # Final breakout bar (139)
    opens[139] = 149.6
    lows[139] = 149.2
    closes[139] = 151.5
    highs[139] = 152.0
    vols[139] = 4_500_000.0

    df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
        }
    )

    vcp = detect_vcp(df)
    contr = vcp["contractions_pct"]
    assert len(contr) >= 2
    # Must be strictly progressively decreasing (e.g. 20% -> 9% -> 4%)
    for i in range(1, len(contr)):
        assert contr[i] < contr[i - 1], f"Contrações não são decrescentes: {contr}"
    # Must NOT have absorbed the huge 60%+ pre-gap drop
    assert contr[0] < 30.0
    assert vcp["last_contraction_low"] is not None
    assert 140.0 <= vcp["last_contraction_low"] <= 146.0

    plan = compute_trade_plan(
        price=float(df["close"].iloc[-1]),
        pivot_price=vcp["pivot_price"],
        tight_low=vcp["tight_low"],
    )
    expected_stop = round(vcp["last_contraction_low"] * 0.995, 4)
    assert abs(plan["technical_stop_price"] - expected_stop) < 0.01
    assert plan["stop_within_7pct"] is True

    # Also verify a wide base (>7% distance) sets stop_within_7pct=False with exact real stop
    wide_plan = compute_trade_plan(price=100.0, pivot_price=100.0, tight_low=89.0)
    assert wide_plan["technical_stop_price"] == pytest.approx(89.0 * 0.995, rel=1e-4)
    assert wide_plan["technical_stop_pct"] > 10.0
    assert wide_plan["stop_within_7pct"] is False


# ------------------------------------------------------------------
# 2. Fixed 1/7 Sizing (No Macro Traffic Light Gating), Strict <= 7% Stop & Anti-Trap
# ------------------------------------------------------------------
def test_fixed_sizing_ignores_macro_traffic_light(tmp_path):
    bot, notifier = _make_bot(tmp_path)

    # RED does NOT block and allocates normal 1/7 (~71.43€)
    res_red = bot.evaluate_and_execute_candidate(
        _make_candidate("MSFT"), _red_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert res_red["status"] == "opened"
    assert abs(res_red["position"]["allocated_eur"] - (500.0 / 7.0)) < 0.15

    # GREEN allocates normal ~1/7 (~71.43€) with 0.15% slippage + Telegram OPEN alert
    res_green = bot.evaluate_and_execute_candidate(
        _make_candidate("NVDA"), _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.2,
    )
    assert res_green["status"] == "opened"
    assert abs(res_green["position"]["allocated_eur"] - (500.0 / 7.0)) < 0.25
    assert res_green["position"]["entry_price"] == pytest.approx(101.0 * 1.0015, rel=1e-4)
    assert any(n["category"] == "BOT_BUY" and n["ticker"] == "NVDA" for n in notifier.dispatched)

    # YELLOW also allocates full normal 1/7 (~71.43€) — no macro reduction
    res_yellow = bot.evaluate_and_execute_candidate(
        _make_candidate("BTC-USD", asset_type="crypto"), _yellow_macro(), 1.10,
        fundamentals_override=None, news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert res_yellow["status"] == "opened"
    assert abs(res_yellow["position"]["allocated_eur"] - (500.0 / 7.0)) < 0.25


def test_rejects_wide_technical_stop_over_7pct_and_antitrap_filters(tmp_path):
    bot, _ = _make_bot(tmp_path)

    # Wide base: pivot 100, price 101, last contraction low 90 -> real stop ~89.55 (-11.4%) > 7% -> MUST REJECT!
    wide = bot.evaluate_and_execute_candidate(
        _make_candidate("WIDE", price=101.0, pivot=100.0, last_low=90.0),
        _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert wide["status"] == "rejected"
    assert "Base demasiado larga" in wide["reason"]
    assert "7%" in wide["reason"]

    # Extended > +3% above pivot -> rejected
    ext = bot.evaluate_and_execute_candidate(
        _make_candidate("EXTD", price=104.5, pivot=100.0, last_low=99.0),
        _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert ext["status"] == "rejected"
    assert "esticado" in ext["reason"].lower()

    # Low projected volume < 1.5x -> rejected
    low_vol = bot.evaluate_and_execute_candidate(
        _make_candidate("LOWV"), _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=1.1,
    )
    assert low_vol["status"] == "rejected"
    assert "Volume" in low_vol["reason"]

    # Earnings within 14 days -> rejected
    earn_fund = {"name": "Apple", "earnings_within_14d": True, "days_to_earnings": 5, "next_earnings_date": "2026-05-01"}
    earn = bot.evaluate_and_execute_candidate(
        _make_candidate("AAPL"), _green_macro(), 1.10,
        fundamentals_override=earn_fund, news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert earn["status"] == "rejected"
    assert "Earnings" in earn["reason"]

    # Strongly negative news -> rejected
    bad_news = {"sentiment_summary": {"overall": "Negativo", "average_score": -0.45, "negative": 4}, "items": []}
    neg = bot.evaluate_and_execute_candidate(
        _make_candidate("META"), _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=bad_news, projected_vol_override=2.0,
    )
    assert neg["status"] == "rejected"
    assert "fortemente negativo" in neg["reason"].lower()

    # All rejections persisted in bot_decision_log
    dash = bot.get_dashboard()
    assert len(dash["rejected_opportunities"]) >= 5


def test_max_7_positions_enforced(tmp_path):
    bot, _ = _make_bot(tmp_path)
    for i in range(7):
        r = bot.evaluate_and_execute_candidate(
            _make_candidate(f"STK{i}"), _green_macro(), 1.10,
            fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
        )
        assert r["status"] == "opened"

    r8 = bot.evaluate_and_execute_candidate(
        _make_candidate("STK8"), _green_macro(), 1.10,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert r8["status"] == "rejected"
    assert "Limite máximo de 7" in r8["reason"]


# ------------------------------------------------------------------
# 3. Real Gap Execution + 5-Day Post-Stop-Loss Cooldown
# ------------------------------------------------------------------
def test_real_gap_down_executes_at_real_open_and_triggers_5d_cooldown(tmp_path):
    bot, notifier = _make_bot(tmp_path)

    opened = bot.evaluate_and_execute_candidate(
        _make_candidate("AMD", price=100.0, pivot=99.5, last_low=96.0),
        _green_macro(), 1.0,  # FX=1.0 for clean math
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert opened["status"] == "opened"
    pos = opened["position"]
    # Real technical stop is 96.0 * 0.995 = 95.52
    assert pos["current_stop_price"] == pytest.approx(95.52, rel=1e-4)

    # Next trading day: HUGE overnight gap down to 85.00 (far below stop 95.52!)
    res = bot.monitor_open_positions(
        market_overrides={
            "AMD": {
                "open": 85.0,
                "high": 87.0,
                "low": 84.0,
                "close": 86.0,
                "bar_date": "2099-01-02",
                "completed_close": 86.0,
                "completed_date": "2099-01-02",
                "completed_ma": 98.0,
                "latest_ma": 98.0,
            }
        }
    )
    assert len(res["closed"]) == 1
    tr = res["closed"][0]
    assert tr["exit_type"] == "STOP_LOSS_GAP"
    # Executed at REAL open (85.0) minus 0.15% sell slippage — NOT fake fill at stop 95.52!
    assert tr["exit_price"] == pytest.approx(85.0 * (1.0 - 0.0015), rel=1e-4)
    assert tr["net_pnl_eur"] < -8.0  # Real gap loss absorbed
    assert any(n["category"] == "BOT_SELL" and "Gap Real" in n["title"] for n in notifier.dispatched)

    # Immediate re-entry MUST be blocked by 5-day cooldown!
    reentry = bot.evaluate_and_execute_candidate(
        _make_candidate("AMD", price=100.0, pivot=99.5, last_low=96.0),
        _green_macro(), 1.0,
        fundamentals_override=_clean_fundamentals(), news_override=_clean_news(), projected_vol_override=2.5,
    )
    assert reentry["status"] == "rejected"
    assert "Cooldown ativo" in reentry["reason"]


# ------------------------------------------------------------------
# 4. Minervini 3-Step Exit: 2R Partial (50%) + Breakeven + EMA10/SMA20 Trailing
# ------------------------------------------------------------------
def test_minervini_2r_partial_breakeven_and_trailing_close(tmp_path):
    bot, notifier = _make_bot(tmp_path)

    opened = bot.evaluate_and_execute_candidate(
        _make_candidate("SOL-USD", asset_type="crypto", price=100.0, pivot=99.0, last_low=95.0),
        _green_macro(), 1.0,
        news_override=_clean_news(), projected_vol_override=2.0,
    )
    assert opened["status"] == "opened"
    pos = opened["position"]
    entry_px = pos["entry_price"]       # ~100.15
    target_2r = pos["target_2r_price"]  # ~111.40
    be_px = pos["breakeven_price"]      # ~100.30
    init_qty = pos["initial_quantity"]

    # Step 1: Price hits 2R target (112.0) -> sells 50%, credits cash, moves stop to Breakeven!
    mon1 = bot.monitor_open_positions(
        market_overrides={
            "SOL-USD": {
                "open": 106.0,
                "high": 112.5,
                "low": 105.5,
                "close": 112.0,
                "bar_date": "2099-01-03",
                "completed_close": 112.0,
                "completed_date": "2099-01-03",
                "completed_ma": 104.0,  # Above EMA10 -> keep 2nd half riding!
                "latest_ma": 104.0,
            }
        }
    )
    assert len(mon1["partials"]) == 1
    assert len(mon1["closed"]) == 0
    assert any(n["category"] == "BOT_PARTIAL_2R" for n in notifier.dispatched)

    dash1 = bot.get_dashboard()
    assert len(dash1["open_positions"]) == 1
    p_after = dash1["open_positions"][0]
    assert p_after["partial_2r_taken"] == 1
    assert p_after["quantity"] == pytest.approx(init_qty * 0.5, rel=1e-3)
    assert p_after["current_stop_price"] == pytest.approx(be_px, rel=1e-4)
    # Cash increased after selling 50% at 2R
    assert dash1["metrics"]["cash_eur"] > (500.0 - pos["allocated_eur"]) + 35.0

    # Step 2: Switch trailing mode to SMA20 & close remaining 50% on completed daily close below SMA20!
    bot.update_config({"trailing_ma_mode": "SMA20"})
    mon2 = bot.monitor_open_positions(
        market_overrides={
            "SOL-USD": {
                "open": 122.0,
                "high": 123.0,
                "low": 119.0,
                "close": 119.5,
                "bar_date": "2099-01-15",
                "completed_close": 119.5,
                "completed_date": "2099-01-15",
                "completed_ma": 121.0,  # Closed below SMA20 -> close 2nd half!
                "latest_ma": 121.0,
                "force_daily_close_check": True,
            }
        }
    )
    assert len(mon2["closed"]) == 1
    closed_tr = mon2["closed"][0]
    assert closed_tr["exit_type"] == "TRAILING_SMA20"
    assert closed_tr["partial_2r_taken"] == 1
    assert closed_tr["net_pnl_eur"] > 8.0
    assert closed_tr["r_multiple"] > 2.0

    dash2 = bot.get_dashboard()
    assert dash2["metrics"]["open_positions_count"] == 0
    assert dash2["metrics"]["win_rate_pct"] == 100.0
    assert dash2["metrics"]["equity_eur"] > 508.0
    assert dash2["trades_history"][0]["entry_snapshot"]["pivot_price"] == 99.0


# ------------------------------------------------------------------
# 5. Lisbon US Market Hours Helper
# ------------------------------------------------------------------
def test_us_market_hours_lisbon():
    # Wednesday 2026-01-07 15:00 UTC == 15:00 Europe/Lisbon (WET) -> Open
    assert is_us_stock_market_hours_lisbon(datetime(2026, 1, 7, 15, 0, tzinfo=timezone.utc)) is True
    # Wednesday 2026-01-07 10:00 UTC == 10:00 Europe/Lisbon -> Closed
    assert is_us_stock_market_hours_lisbon(datetime(2026, 1, 7, 10, 0, tzinfo=timezone.utc)) is False
    # Saturday 2026-01-10 16:00 UTC -> Closed (Weekend)
    assert is_us_stock_market_hours_lisbon(datetime(2026, 1, 10, 16, 0, tzinfo=timezone.utc)) is False
    # Wednesday 2026-01-07 21:10 UTC == 21:10 Lisbon -> Post-close window True, open False
    dt_post = datetime(2026, 1, 7, 21, 10, tzinfo=timezone.utc)
    assert is_us_stock_market_hours_lisbon(dt_post) is False
    assert is_us_post_close_window_lisbon(dt_post) is True


# ------------------------------------------------------------------
# 6. FastAPI Endpoints & ADMIN_PASSWORD Protection
# ------------------------------------------------------------------
def test_bot_api_endpoints_and_admin_gate(monkeypatch):
    client = TestClient(app)

    # Read dashboard without admin password works even when ADMIN_PASSWORD is set
    monkeypatch.setattr(settings, "admin_password", "super-secret-admin")
    monkeypatch.setattr(settings, "app_access_password", "")

    r_dash = client.get("/api/bot/dashboard")
    assert r_dash.status_code == 200
    body = r_dash.json()
    assert "metrics" in body
    assert "config" in body
    assert body["metrics"]["max_positions"] >= 1

    # Write controls blocked for non-admin friends (403)
    assert client.post("/api/bot/toggle", json={}).status_code == 403
    assert client.put("/api/bot/config", json={"trailing_ma_mode": "SMA20"}).status_code == 403
    assert client.post("/api/bot/reset", json={"initial_capital_eur": 500}).status_code == 403
    assert client.post("/api/bot/test-telegram").status_code == 403

    # Authenticate as Admin and test full API lifecycle
    r_login = client.post("/api/auth/admin-login", json={"password": "super-secret-admin"})
    assert r_login.status_code == 200
    admin_headers = {"X-Admin-Token": r_login.json()["admin_token"]}

    r_cfg = client.put(
        "/api/bot/config",
        json={"trailing_ma_mode": "SMA20", "slippage_fee_pct": 0.2},
        headers=admin_headers,
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["config"]["trailing_ma_mode"] == "SMA20"
    assert r_cfg.json()["config"]["slippage_fee_pct"] == 0.2

    r_toggle = client.post("/api/bot/toggle", json={"enabled": True}, headers=admin_headers)
    assert r_toggle.status_code == 200
    assert r_toggle.json()["enabled"] is True

    r_toggle_off = client.post("/api/bot/toggle", json={"enabled": False}, headers=admin_headers)
    assert r_toggle_off.status_code == 200
    assert r_toggle_off.json()["enabled"] is False

    # Restore default config & reset to 500€ cleanly
    client.put(
        "/api/bot/config",
        json={
            "trailing_ma_mode": "EMA10",
            "slippage_fee_pct": 0.15,
            "max_positions_per_sector": 2,
            "max_crypto_positions": 3,
        },
        headers=admin_headers,
    )
    r_reset = client.post("/api/bot/reset", json={"initial_capital_eur": 500.0}, headers=admin_headers)
    assert r_reset.status_code == 200
    assert r_reset.json()["dashboard"]["metrics"]["equity_eur"] == 500.0


# ------------------------------------------------------------------
# 7. Trading Cycle Operates Normally Even When Macro Is Red
# ------------------------------------------------------------------
def test_run_trading_cycle_never_blocks_on_red_macro(tmp_path, monkeypatch):
    bot, _ = _make_bot(tmp_path)
    monkeypatch.setattr(
        "app.services.bot_trader.compute_macro_and_rotation",
        lambda force_refresh=False: {
            "macro_traffic_light": _red_macro(),
            "us_rotation": {"sectors": []},
            "crypto_rotation": {"sectors": []},
        },
    )
    monkeypatch.setattr("app.services.bot_trader.get_eurusd_rate", lambda force_refresh=False: (1.0, []))
    monkeypatch.setattr(
        "app.services.bot_trader.run_sepa_vcp_scan",
        lambda asset_type=None, force_refresh=False: {"opportunities": []},
    )

    r_cycle = bot.run_trading_cycle(asset_type="crypto", respect_market_hours=False, force_when_paused=True)
    assert r_cycle["status"] == "ok"


def test_run_trading_cycle_live_refreshes_near_pivot_candidate_and_catches_intraday_breakout(tmp_path, monkeypatch):
    """
    A candidate sitting -2.5% BELOW its pivot in the 6h cached scanner MUST be live-refreshed
    during the 15-min cycle and bought immediately once live price crosses above the pivot with >= 1.5x volume.
    """
    bot, notifier = _make_bot(tmp_path)

    # Cached scan shows SOL-USD coiled at 97.5 (-2.5% below pivot 100.0)
    coiled_cand = _make_candidate("SOL-USD", asset_type="crypto", price=97.5, pivot=100.0, last_low=96.0, score=84.0)
    assert coiled_cand["vcp"]["distance_to_pivot_pct"] == -2.5

    # Fresh live OHLCV bar shows SOL-USD breaking out RIGHT NOW at 101.2 with 2.4x volume!
    dates = pd.date_range("2026-01-01", periods=60, freq="D")
    vols = [1_000_000.0] * 59 + [2_400_000.0]
    closes = [97.0] * 59 + [101.2]
    live_df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": [97.0] * 59 + [99.8],
            "high": [98.0] * 59 + [101.5],
            "low": [96.0] * 59 + [99.5],
            "close": closes,
            "volume": vols,
        }
    )

    batch_calls = []

    def _fake_batch(tickers, period="3mo", force_refresh=False, **kwargs):
        batch_calls.append((list(tickers), period, force_refresh))
        return {"SOL-USD": live_df}, {"SOL-USD": "ccxt"}, []

    monkeypatch.setattr(
        "app.services.bot_trader.compute_macro_and_rotation",
        lambda force_refresh=False: {"us_rotation": {"sectors": []}, "crypto_rotation": {"sectors": []}},
    )
    monkeypatch.setattr("app.services.bot_trader.get_eurusd_rate", lambda force_refresh=False: (1.0, []))
    monkeypatch.setattr(
        "app.services.bot_trader.run_sepa_vcp_scan",
        lambda asset_type=None, force_refresh=False: {"opportunities": [coiled_cand]},
    )
    monkeypatch.setattr("app.services.bot_trader.get_batch_ohlcv", _fake_batch)
    monkeypatch.setattr("app.services.bot_trader.get_asset_news", lambda *a, **k: _clean_news())

    res = bot.run_trading_cycle(asset_type="crypto", respect_market_hours=False, force_when_paused=True)
    assert res["status"] == "ok"
    assert res["live_checked"] == 1
    assert len(batch_calls) == 1
    assert batch_calls[0] == (["SOL-USD"], "3mo", True)
    assert len(res["opened"]) == 1
    assert res["opened"][0]["ticker"] == "SOL-USD"
    # Executed at live breakout price (101.2 * 1.0015 slippage), NOT stale cached 97.5!
    assert res["opened"][0]["entry_price"] == pytest.approx(101.2 * 1.0015, rel=1e-4)
    assert any(n["category"] == "BOT_BUY" and n["ticker"] == "SOL-USD" for n in notifier.dispatched)


def test_run_trading_cycle_discovers_and_buys_all_us_7000_stock_outside_watchlist(tmp_path, monkeypatch):
    """Verifies that stock cycles automatically merge Watchlist + All-US (~7,000 stocks) Discovery presets."""
    bot, _ = _make_bot(tmp_path)

    # Stock NOT in default watchlist, discovered by All-US 7000 preset!
    disc_cand = _make_candidate("KYMR", asset_type="stock", price=50.5, pivot=50.0, last_low=48.0, score=86.0)
    disc_cand["sector"] = "Healthcare"

    dates = pd.date_range("2026-01-01", periods=60, freq="B")
    live_df = pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": [49.5] * 59 + [50.0],
            "high": [50.0] * 59 + [51.0],
            "low": [48.5] * 59 + [49.8],
            "close": [49.6] * 59 + [50.8],
            "volume": [1_000_000.0] * 59 + [2_500_000.0],
        }
    )

    presets_called = []

    def _fake_us_disc(preset="sepa_leaders", limit=45, force_refresh=False, **kwargs):
        presets_called.append(preset)
        if preset == "sepa_leaders":
            return {"opportunities": [disc_cand]}
        return {"opportunities": []}

    monkeypatch.setattr(
        "app.services.bot_trader.compute_macro_and_rotation",
        lambda force_refresh=False: {"us_rotation": {"sectors": [{"name": "Saúde"}]}, "crypto_rotation": {"sectors": []}},
    )
    monkeypatch.setattr("app.services.bot_trader.get_eurusd_rate", lambda force_refresh=False: (1.0, []))
    monkeypatch.setattr(
        "app.services.bot_trader.run_sepa_vcp_scan",
        lambda asset_type=None, force_refresh=False: {"opportunities": []},
    )
    monkeypatch.setattr("app.services.bot_trader.run_us_discovery_scan", _fake_us_disc)
    monkeypatch.setattr(
        "app.services.bot_trader.get_batch_ohlcv",
        lambda tickers, period="3mo", force_refresh=False, **kwargs: ({"KYMR": live_df}, {"KYMR": "yfinance"}, []),
    )
    monkeypatch.setattr(
        "app.services.bot_trader.get_fundamentals_and_earnings",
        lambda tk, force_refresh=False: ({**_clean_fundamentals(), "sector": "Healthcare"}, []),
    )
    monkeypatch.setattr("app.services.bot_trader.get_asset_news", lambda *a, **k: _clean_news())

    # Simulate US market open (Wednesday 16:00 UTC == 16:00 Lisbon)
    us_open_dt = datetime(2026, 1, 7, 16, 0, tzinfo=timezone.utc)
    res = bot.run_trading_cycle(
        asset_type="stock",
        respect_market_hours=True,
        force_when_paused=True,
        now_utc=us_open_dt,
    )
    assert res["status"] == "ok"
    assert "sepa_leaders" in presets_called
    assert "volume_breakouts" in presets_called
    assert res["us_discovery_added"] == 1
    assert len(res["opened"]) == 1
    assert res["opened"][0]["ticker"] == "KYMR"
    assert res["opened"][0]["sector"] == "Saúde"


# ------------------------------------------------------------------
# 8. 2-Phase Priority Ranking (No Alphabetical Bias) & Concentration Limits
# ------------------------------------------------------------------
def test_priority_ranking_beats_alphabetical_order_and_enforces_sector_and_crypto_caps(tmp_path):
    bot, _ = _make_bot(tmp_path)
    bot.update_config({"max_positions": 5, "max_positions_per_sector": 2, "max_crypto_positions": 3})

    macro_overview = {
        "us_rotation": {
            "sectors": [
                {"ticker": "XLK", "name": "Tecnologia"},
                {"ticker": "XLI", "name": "Indústria"},
                {"ticker": "XLV", "name": "Saúde"},
                {"ticker": "XLE", "name": "Energia"},
            ]
        },
        "crypto_rotation": {
            "sectors": [
                {"id": "AI_COMPUTE", "name": "IA & Compute"},
                {"id": "LAYER1", "name": "Layer 1 (Smart Contracts)"},
                {"id": "DEFI", "name": "DeFi & Oracles"},
                {"id": "MEME_BETA", "name": "Meme / High Beta"},
            ]
        },
    }

    # Build 3 Tech stocks in alphabetical order where ZZZ is strongest, MMM 2nd, AAA weakest!
    def _stock(tk: str, rs: int, rs_nh: bool, price: float, last_low: float, sector: str = "Technology"):
        c = _make_candidate(tk, asset_type="stock", price=price, pivot=100.0, last_low=last_low, score=80.0)
        c["trend_template"]["relative_strength"] = {"rs_rating": rs, "rs_new_high": rs_nh}
        c["sector"] = sector
        return c

    c_aaa = _stock("AAA", rs=72, rs_nh=False, price=102.8, last_low=96.5)  # Weakest RS, far from pivot, wide 6.5% stop
    c_mmm = _stock("MMM", rs=88, rs_nh=False, price=101.0, last_low=97.0)  # Medium
    c_zzz = _stock("ZZZ", rs=98, rs_nh=True,  price=100.2, last_low=98.0)  # Strongest: RS 98 + NH + tight 2.6% stop + on pivot!

    res_tech = bot.rank_and_execute_candidates(
        candidates=[c_aaa, c_mmm, c_zzz],
        macro_light=_green_macro(),
        fx_rate_eurusd=1.0,
        macro_overview=macro_overview,
        ohlcv_map={},
        fundamentals_map={
            "AAA": {**_clean_fundamentals(), "sector": "Technology"},
            "MMM": {**_clean_fundamentals(), "sector": "Technology"},
            "ZZZ": {**_clean_fundamentals(), "sector": "Technology"},
        },
        news_map={"AAA": _clean_news(), "MMM": _clean_news(), "ZZZ": _clean_news()},
        projected_vol_map={"AAA": 1.6, "MMM": 2.2, "ZZZ": 3.5},
    )

    # Zero alphabetical bias: ZZZ (#1) and MMM (#2) MUST be opened; AAA (#3) MUST be rejected by max 2/sector!
    opened_tickers = [p["ticker"] for p in res_tech["opened"]]
    assert opened_tickers == ["ZZZ", "MMM"]
    assert res_tech["ranking"][0]["ticker"] == "ZZZ"
    assert res_tech["ranking"][0]["priority_score"] > res_tech["ranking"][1]["priority_score"] > res_tech["ranking"][2]["priority_score"]
    assert res_tech["ranking"][2]["ticker"] == "AAA"
    assert res_tech["ranking"][2]["outcome"] == "rejected"
    assert "Superado no Ranking" in res_tech["ranking"][2]["reason"]
    assert "Tecnologia" in res_tech["ranking"][2]["reason"]

    # Now test Max 3 Crypto simultaneous limit (feed 4 qualified cryptos across different crypto sectors)
    bot.reset_portfolio(500.0)
    bot.update_config({"max_positions": 7, "max_positions_per_sector": 2, "max_crypto_positions": 3})

    def _crypto(tk: str, rs: int, rs_nh: bool, last_low: float):
        c = _make_candidate(tk, asset_type="crypto", price=100.5, pivot=100.0, last_low=last_low, score=82.0)
        c["trend_template"]["relative_strength"] = {"rs_rating": rs, "rs_new_high": rs_nh}
        return c

    cryptos = [
        _crypto("DOGE-USD", rs=70, rs_nh=False, last_low=96.0),  # Weakest (#4, Meme sector)
        _crypto("BTC-USD",  rs=90, rs_nh=False, last_low=97.5),  # #2 (Layer 1)
        _crypto("LINK-USD", rs=85, rs_nh=False, last_low=97.0),  # #3 (DeFi)
        _crypto("TAO-USD",  rs=97, rs_nh=True,  last_low=98.2),  # #1 (IA & Compute Top 1!)
    ]
    res_cr = bot.rank_and_execute_candidates(
        candidates=cryptos,
        macro_light=_green_macro(),
        fx_rate_eurusd=1.0,
        macro_overview=macro_overview,
        ohlcv_map={},
        news_map={c["ticker"]: _clean_news() for c in cryptos},
        projected_vol_map={"DOGE-USD": 1.6, "BTC-USD": 2.4, "LINK-USD": 2.1, "TAO-USD": 3.4},
    )
    opened_cryptos = [p["ticker"] for p in res_cr["opened"]]
    assert len(opened_cryptos) == 3
    assert opened_cryptos[0] == "TAO-USD"
    assert "DOGE-USD" not in opened_cryptos

    dash = bot.get_dashboard()
    doge_rej = [r for r in dash["rejected_opportunities"] if r["ticker"] == "DOGE-USD"]
    assert len(doge_rej) == 1
    assert "Superado no Ranking" in doge_rej[0]["reason"]
    assert "Cripto" in doge_rej[0]["reason"]

