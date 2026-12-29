from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi.testclient import TestClient

from app.database import Database
from app.main import app
from app.services.bot_trader import AutonomousBotTraderService
from app.services.market_clock import (
    LISBON_TZ,
    NY_TZ,
    get_session_progress_ratio,
    get_us_market_session,
    is_first_us_hour,
    is_us_half_day,
    is_us_holiday,
    is_us_post_close_window,
    is_us_regular_open,
)
from app.services.trader_edge import compute_dcr_and_volume_runrate


def _ny(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=NY_TZ)


class _DummyNotifier:
    def __init__(self, db):
        self.db = db
        self.sent = []

    def get_channel_status(self):
        return {"telegram_configured": False, "discord_configured": False, "any_configured": False}

    def dispatch(self, **kwargs):
        self.sent.append(kwargs)
        return {"telegram": False, "discord": False, "errors": []}


# ------------------------------------------------------------------
# 1. All 7 US 23/5 Market Sessions (America/New_York Native)
# ------------------------------------------------------------------
def test_us_23_5_all_seven_sessions_and_transitions():
    # Regular Tuesday: 2026-12-08
    reg = get_us_market_session(_ny(2026, 12, 8, 10, 30))
    assert reg["session"] == "REGULAR"
    assert reg["is_regular_open"] is True
    assert reg["is_extended_hours"] is False
    assert is_us_regular_open(_ny(2026, 12, 8, 10, 30)) is True
    assert is_first_us_hour(_ny(2026, 12, 8, 10, 15)) is True
    assert is_first_us_hour(_ny(2026, 12, 8, 11, 0)) is False

    # Pre-Market: Tue 07:00 ET
    pre = get_us_market_session(_ny(2026, 12, 8, 7, 0))
    assert pre["session"] == "PRE_MARKET"
    assert pre["is_regular_open"] is False
    assert pre["is_extended_hours"] is True

    # After-Hours: Tue 17:30 ET
    aft = get_us_market_session(_ny(2026, 12, 8, 17, 30))
    assert aft["session"] == "AFTER_HOURS"
    assert aft["is_regular_open"] is False
    assert aft["is_extended_hours"] is True

    # Daily 1h technical pause: Tue 20:30 ET & 5m transition 03:57 ET
    pause_eve = get_us_market_session(_ny(2026, 12, 8, 20, 30))
    assert pause_eve["session"] == "DAILY_PAUSE"
    assert pause_eve["is_extended_hours"] is False
    pause_5m = get_us_market_session(_ny(2026, 12, 8, 3, 57))
    assert pause_5m["session"] == "DAILY_PAUSE"

    # Overnight 23/5: Sun 22:00 ET, Tue 22:30 ET, Wed 02:15 ET
    ov_sun = get_us_market_session(_ny(2026, 12, 6, 22, 0))
    assert ov_sun["session"] == "OVERNIGHT_23_5"
    assert ov_sun["is_extended_hours"] is True
    assert ov_sun["is_regular_open"] is False

    ov_tue = get_us_market_session(_ny(2026, 12, 8, 22, 30))
    assert ov_tue["session"] == "OVERNIGHT_23_5"
    ov_early = get_us_market_session(_ny(2026, 12, 9, 2, 15))
    assert ov_early["session"] == "OVERNIGHT_23_5"

    # Weekend Closed: Fri 20:15 ET, Sat 14:00 ET, Sun 18:00 ET
    assert get_us_market_session(_ny(2026, 12, 11, 20, 15))["session"] == "WEEKEND_CLOSED"
    assert get_us_market_session(_ny(2026, 12, 12, 14, 0))["session"] == "WEEKEND_CLOSED"
    assert get_us_market_session(_ny(2026, 12, 13, 18, 0))["session"] == "WEEKEND_CLOSED"


# ------------------------------------------------------------------
# 2. DST Drift Week Between Portugal (WET) and US (EDT)
# ------------------------------------------------------------------
def test_dst_mismatch_week_march_2026_lisbon_shows_1330_to_2000():
    """
    On Monday 2026-03-16, the US has already switched to EDT (UTC-4), while Lisbon is STILL on WET (UTC+0)!
    A hardcoded 14:30 Lisbon check would miss the entire first hour (13:30-14:30 WET).
    Native America/New_York handles this automatically!
    """
    # 13:45 WET (Lisbon) == 09:45 EDT (New York) -> US Regular MUST BE OPEN!
    pt_1345 = datetime(2026, 3, 16, 13, 45, tzinfo=LISBON_TZ)
    state = get_us_market_session(pt_1345)
    assert state["session"] == "REGULAR"
    assert state["is_regular_open"] is True
    assert state["ny_time"] == "09:45"
    assert state["lisbon_time"] == "13:45"
    assert "13:30–20:00" in state["regular_hours_lisbon"]

    # 20:10 WET (Lisbon) == 16:10 EDT (New York) -> Official Post-Close Window!
    pt_2010 = datetime(2026, 3, 16, 20, 10, tzinfo=LISBON_TZ)
    assert is_us_regular_open(pt_2010) is False
    assert is_us_post_close_window(pt_2010) is True


# ------------------------------------------------------------------
# 3. Official NYSE/Nasdaq Holidays & Early-Close Half-Days (13:00 ET)
# ------------------------------------------------------------------
def test_holidays_and_half_days_and_volume_runrate_210min():
    # Official 2026 holidays
    for dt_hol in (
        _ny(2026, 1, 1, 11, 0),    # New Year's Day
        _ny(2026, 4, 3, 11, 0),    # Good Friday
        _ny(2026, 7, 3, 11, 0),    # Independence Day Observed (Jul 4 is Sat)
        _ny(2026, 11, 26, 11, 0),  # Thanksgiving
        _ny(2026, 12, 25, 11, 0),  # Christmas Day
    ):
        hol, name = is_us_holiday(dt_hol.date())
        assert hol is True and name
        st = get_us_market_session(dt_hol)
        assert st["session"] == "HOLIDAY_CLOSED"
        assert st["is_regular_open"] is False
        assert get_session_progress_ratio(dt_hol) is None

    # Half-day: Black Friday 2026-11-27 (closes at 13:00 ET = 210 min session!)
    bf_open = _ny(2026, 11, 27, 11, 15)  # 105 min elapsed / 210 min == 0.50!
    half, half_name = is_us_half_day(bf_open.date())
    assert half is True and "Black Friday" in half_name
    st_bf = get_us_market_session(bf_open)
    assert st_bf["session"] == "REGULAR"
    assert st_bf["is_half_day"] is True
    assert abs(get_session_progress_ratio(bf_open) - 0.50) < 0.01

    # At 13:10 ET on Black Friday: Regular is CLOSED, Post-Close Window (13:00-13:25 ET) is ACTIVE!
    bf_post = _ny(2026, 11, 27, 13, 10)
    assert is_us_regular_open(bf_post) is False
    assert is_us_post_close_window(bf_post) is True

    # Volume Run-Rate on Black Friday at 11:15 ET (50% of 210m session!) MUST project 2.0x (NOT 390/105=3.7x!)
    dates = [f"2026-10-{d:02d}" for d in range(1, 25)] + ["2026-11-27"]
    df = pd.DataFrame(
        {
            "date": dates,
            "open": [100.0] * len(dates),
            "high": [102.0] * len(dates),
            "low": [99.0] * len(dates),
            "close": [101.5] * len(dates),
            "volume": [1_000_000.0] * (len(dates) - 1) + [1_000_000.0],
        }
    )
    dcr = compute_dcr_and_volume_runrate(df, ticker="NVDA", asset_type="stock", now_utc=bf_open.astimezone(timezone.utc))
    assert dcr["is_intraday_projected"] is True
    assert 1.9 <= dcr["projected_volume_ratio"] <= 2.1


# ------------------------------------------------------------------
# 4. 6-Bot Shielding Against 23/5 Overnight / Pre / After / Holiday Noise
# ------------------------------------------------------------------
def test_bots_never_trade_or_stop_stocks_during_overnight_pre_after_while_crypto_stays_24_7(tmp_path):
    db = Database(db_path=tmp_path / "shield.db")
    svc = AutonomousBotTraderService(database=db, notifier=_DummyNotifier(db))
    svc.toggle_all_bots(True)

    # Stock scan MUST return market_closed during Overnight 23/5, Pre-Market, After-Hours, Holiday, Daily Pause
    blocked_times = [
        _ny(2026, 12, 8, 22, 30),   # OVERNIGHT_23_5
        _ny(2026, 12, 8, 6, 30),    # PRE_MARKET
        _ny(2026, 12, 8, 17, 15),   # AFTER_HOURS
        _ny(2026, 12, 8, 20, 30),   # DAILY_PAUSE
        _ny(2026, 12, 25, 11, 0),   # HOLIDAY_CLOSED
    ]
    for dt_ny in blocked_times:
        res = svc.run_arena_cycle(asset_type="stock", respect_market_hours=True, now_utc=dt_ny.astimezone(timezone.utc))
        assert res["status"] == "market_closed", f"Stock bot should be blocked at {dt_ny.isoformat()}"

    # Open 1 US stock + 1 Crypto position, then monitor during OVERNIGHT_23_5 with crash below stop
    now_ts = 1700000000.0
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO bot_positions (
                bot_id, ticker, asset_type, entry_price, raw_entry_price, entry_cost_eur,
                quantity, initial_quantity, allocated_eur, initial_stop_price, current_stop_price,
                initial_risk_pct, initial_risk_eur, target_2r_price, current_price, breakeven_price,
                opened_at, updated_at
            ) VALUES
                ('minervini', 'NVDA', 'stock', 100.0, 100.0, 70.0, 0.7, 0.7, 70.0, 95.0, 95.0, 5.0, 3.5, 110.0, 100.0, 100.15, ?, ?),
                ('minervini', 'SOL-USD', 'crypto', 100.0, 100.0, 70.0, 0.7, 0.7, 70.0, 95.0, 95.0, 5.0, 3.5, 110.0, 100.0, 100.15, ?, ?)
            """,
            (now_ts, now_ts, now_ts, now_ts),
        )

    overnight_utc = _ny(2026, 12, 8, 22, 30).astimezone(timezone.utc)
    mon = svc.monitor_open_positions(
        respect_market_hours=True,
        now_utc=overnight_utc,
        market_overrides={
            "NVDA": {"open": 80.0, "high": 85.0, "low": 78.0, "close": 80.0, "bar_date": "2026-12-09"},
            "SOL-USD": {"open": 90.0, "high": 91.0, "low": 89.0, "close": 90.0, "bar_date": "2026-12-09"},
        },
    )
    # Crypto stopped out 24/7, while US stock NVDA was 100% SHIELDED during Overnight 23/5!
    closed_tickers = [c["ticker"] for c in mon["closed"]]
    assert "SOL-USD" in closed_tickers
    assert "NVDA" not in closed_tickers
    still_open = [p["ticker"] for p in svc.get_dashboard("minervini", include_extended_quotes=False)["open_positions"]]
    assert still_open == ["NVDA"]


# ------------------------------------------------------------------
# 5. Extended Quote Gap Risk Warning (Visual Only) & /api/market/clock
# ------------------------------------------------------------------
def test_api_market_clock_and_extended_quote_gap_risk_display(tmp_path, monkeypatch):
    client = TestClient(app)
    r_clock = client.get("/api/market/clock")
    assert r_clock.status_code == 200
    body = r_clock.json()
    assert body["session"] in (
        "REGULAR", "PRE_MARKET", "AFTER_HOURS", "OVERNIGHT_23_5",
        "DAILY_PAUSE", "WEEKEND_CLOSED", "HOLIDAY_CLOSED",
    )
    assert "ny_time" in body and "lisbon_time" in body and "countdown_text" in body

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert "market_clock" in r_health.json()["extra"]

    # Verify gap_stop_risk flag is computed visually in get_dashboard WITHOUT closing the position!
    db = Database(db_path=tmp_path / "gap_visual.db")
    svc = AutonomousBotTraderService(database=db, notifier=_DummyNotifier(db))
    now_ts = 1700000000.0
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO bot_positions (
                bot_id, ticker, asset_type, entry_price, raw_entry_price, entry_cost_eur,
                quantity, initial_quantity, allocated_eur, initial_stop_price, current_stop_price,
                initial_risk_pct, initial_risk_eur, target_2r_price, current_price, breakeven_price,
                opened_at, updated_at
            ) VALUES ('minervini', 'NVDA', 'stock', 100.0, 100.0, 70.0, 0.7, 0.7, 70.0, 95.0, 95.0, 5.0, 3.5, 110.0, 100.0, 100.15, ?, ?)
            """,
            (now_ts, now_ts),
        )

    monkeypatch.setattr(
        "app.services.bot_trader.get_us_market_session",
        lambda now=None: get_us_market_session(_ny(2026, 12, 8, 22, 30)),
    )
    monkeypatch.setattr(
        "app.services.bot_trader.get_extended_quotes_batch",
        lambda tickers, session_hint=None: {
            "NVDA": {
                "available": True,
                "ticker": "NVDA",
                "regular_price": 100.0,
                "extended_price": 92.5,
                "extended_change_pct": -7.5,
                "extended_source": "postMarket",
                "extended_label": "Overnight 23/5",
                "session": "OVERNIGHT_23_5",
            }
        },
    )

    dash = svc.get_dashboard("minervini", include_extended_quotes=True)
    assert len(dash["open_positions"]) == 1  # Position still OPEN (NOT closed outside regular hours!)
    eq = dash["open_positions"][0]["extended_quote"]
    assert eq["extended_price"] == 92.5
    assert eq["gap_stop_risk"] is True


def test_yfinance_calls_explicitly_set_prepost_false(monkeypatch):
    from app.services.market_data import _fetch_yfinance_single, get_batch_ohlcv

    history_kwargs = []
    download_kwargs = []

    class _FakeTicker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, **kwargs):
            history_kwargs.append(kwargs)
            return pd.DataFrame()

    def _fake_download(**kwargs):
        download_kwargs.append(kwargs)
        return pd.DataFrame()

    monkeypatch.setattr("app.services.market_data.yf.Ticker", _FakeTicker)
    monkeypatch.setattr("app.services.market_data.yf.download", _fake_download)

    _fetch_yfinance_single("NVDA", period="1mo")
    get_batch_ohlcv(["NVDA", "MSFT"], period="1mo", force_refresh=True)

    assert history_kwargs and all(k.get("prepost") is False for k in history_kwargs)
    assert download_kwargs and download_kwargs[0].get("prepost") is False
