import json
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

from app.config import settings
from app.database import Database
from app.models import PaperPositionCreate
from app.services.bot_strategies import _count_prior_squeeze_bars
from app.services.cloud_backup import GitHubCloudBackupService
from app.services.macro_rotation import compute_stockbee_breadth
from app.services.market_clock import NY_TZ
from app.services.market_data import (
    _df_to_records,
    _refresh_dynamic_earnings_days,
    to_yfinance_symbol,
)
from app.services.minervini_vcp import _round_price, compute_trade_plan
from app.services.notifications import NotificationService
from app.services.paper_trading import PaperTradingService
from app.services.quant_signals import detect_three_weeks_tight
from app.services.scanner_service import _cache_has_requested_classes
from app.services.settings_service import load_persisted_settings, update_user_settings
from app.services.trader_edge import SECTOR_TO_ETF, get_upcoming_macro_events
from app.services.xray_service import build_chart_payload


def test_c1_df_to_records_handles_yfinance_v1_multiindex():
    """C1: yfinance 1.x returns MultiIndex([('NVDA', 'Open'), ...]) even for 1-ticker downloads."""
    cols = pd.MultiIndex.from_tuples(
        [("NVDA", "Open"), ("NVDA", "High"), ("NVDA", "Low"), ("NVDA", "Close"), ("NVDA", "Volume")],
        names=["Ticker", "Price"],
    )
    idx = pd.bdate_range("2026-03-01", periods=3)
    df = pd.DataFrame(
        [
            [120.0, 125.0, 119.0, 124.0, 50_000_000],
            [124.0, 128.0, 123.0, 127.0, 55_000_000],
            [127.0, 130.0, 126.0, 129.5, 60_000_000],
        ],
        index=idx,
        columns=cols,
    )
    recs = _df_to_records(df)
    assert len(recs) == 3
    assert recs[-1]["close"] == 129.5


def test_c2_gemini_api_key_never_leaks_to_backup_or_wipes_env(tmp_path):
    """C2: gemini_api_key stays out of user_settings_json/state-backup and empty override never wipes Render env var."""
    test_db = Database(db_path=tmp_path / "c2.db")
    orig_key = settings.gemini_api_key
    try:
        # 1. Saving settings with an active env key must NEVER write gemini_api_key inside user_settings_json
        settings.gemini_api_key = "AIzaSyEnvSecretRenderKey12345"
        update_user_settings({"default_capital_eur": 250.0}, database=test_db, apply_scheduler=False)

        raw_json = test_db.get_state("user_settings_json")
        assert raw_json is not None
        assert "AIzaSyEnvSecretRenderKey12345" not in raw_json
        assert "gemini_api_key" not in json.loads(raw_json)

        # 2. Even if a manual UI key is saved, GitHubCloudBackupService must NEVER export it
        update_user_settings({"gemini_api_key": "AIzaSyManualUiKey99999"}, database=test_db, apply_scheduler=False)
        backup_svc = GitHubCloudBackupService(database=test_db)
        snapshot, _ = backup_svc.export_state_snapshot()
        serialized = json.dumps(snapshot)
        assert "AIzaSyManualUiKey99999" not in serialized

        # 3. Legacy user_settings_json containing gemini_api_key="" must NOT wipe Render env var on startup
        test_db.set_state("gemini_api_key_override", "")
        test_db.set_state("user_settings_json", json.dumps({"ai_provider": "auto", "gemini_api_key": ""}))
        settings.gemini_api_key = "AIzaSyRenderEnvVarMustSurvive"
        load_persisted_settings(database=test_db)
        assert settings.gemini_api_key == "AIzaSyRenderEnvVarMustSurvive"
    finally:
        settings.gemini_api_key = orig_key


def test_c3_telegram_html_escaping_and_http400_fallback(tmp_path):
    """C3: Underscores like SQUEEZE_FIRE / BITCOIN_SEASON use escaped HTML and fallback to plain text on HTTP 400."""
    test_db = Database(db_path=tmp_path / "c3.db")
    notifier = NotificationService(database=test_db)
    notifier.update_channels(telegram_bot_token="123:ABC", telegram_chat_id="999999")

    sent_payloads = []

    class _FakeResp:
        def __init__(self, status_code):
            self.status_code = status_code

    def _fake_post(url, json=None, **kwargs):
        sent_payloads.append(json)
        if len(sent_payloads) == 1:
            return _FakeResp(400)  # simulate entity error -> must retry plain text
        return _FakeResp(200)

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = _fake_post

    with patch("app.services.notifications.httpx.Client", return_value=mock_client):
        res = notifier.dispatch(
            title="🌀 [WEINSTEIN] COMPRA (SQUEEZE_FIRE): NVDA <STAGE_2>",
            message="Regime BITCOIN_SEASON & RISK_ON -> CAUTELA",
            level="success",
            category="BOT_BUY",
            persist_alert=False,
        )

    assert res["telegram"] is True
    assert len(sent_payloads) == 2
    assert sent_payloads[0]["parse_mode"] == "HTML"
    assert "&lt;STAGE_2&gt;" in sent_payloads[0]["text"]
    assert "parse_mode" not in sent_payloads[1]


def test_crypto_yahoo_aliases_cover_all_colliding_symbols():
    """Verify CoinMarketCap-suffixed Yahoo aliases for SUI, UNI, TAO, PEPE, APT, ARB, TON."""
    assert to_yfinance_symbol("SUI-USD") == "SUI20947-USD"
    assert to_yfinance_symbol("UNI-USD") == "UNI7083-USD"
    assert to_yfinance_symbol("TAO-USD") == "TAO22974-USD"
    assert to_yfinance_symbol("PEPE-USD") == "PEPE24478-USD"
    assert to_yfinance_symbol("APT-USD") == "APT21794-USD"
    assert to_yfinance_symbol("ARB-USD") == "ARB11841-USD"
    assert to_yfinance_symbol("TON-USD") == "TON11419-USD"
    assert to_yfinance_symbol("BTC-USD") == "BTC-USD"
    assert to_yfinance_symbol("NVDA") == "NVDA"


def test_a2_three_weeks_tight_survives_breakout_day_and_rejects_breakdown():
    """A2: 3WT must stay True on breakout day (+2.0% above tight range) and False on breakdown (-4%)."""
    base_closes = list(np.linspace(80, 99, 40)) + [100.0] * 5 + [100.5] * 5 + [100.2] * 5
    breakout_closes = base_closes + [100.4, 102.5]
    breakdown_closes = base_closes + [100.4, 95.5]

    def _make_df(cls):
        dates = pd.bdate_range("2026-01-05", periods=len(cls))
        return pd.DataFrame(
            {
                "date": [d.strftime("%Y-%m-%d") for d in dates],
                "open": cls,
                "high": [c * 1.005 for c in cls],
                "low": [c * 0.995 for c in cls],
                "close": cls,
                "volume": [1_000_000] * len(cls),
            }
        )

    res_breakout = detect_three_weeks_tight(_make_df(breakout_closes), asset_type="stock")
    assert res_breakout["detected"] is True
    assert res_breakout["spread_pct"] <= 1.5

    res_breakdown = detect_three_weeks_tight(_make_df(breakdown_closes), asset_type="stock")
    assert res_breakdown["detected"] is False


def test_a3_scanner_cache_rejects_crypto_only_snapshot_for_all_view():
    """A3: Weekend crypto-only bot scan must not poison the 'all' scanner cache with 0 stocks."""
    crypto_only = [{"ticker": "BTC-USD", "asset_type": "crypto"}]
    assert _cache_has_requested_classes(crypto_only, asset_type="crypto") is True
    assert _cache_has_requested_classes(crypto_only, asset_type=None) is False

    both = [{"ticker": "NVDA", "asset_type": "stock"}, {"ticker": "BTC-USD", "asset_type": "crypto"}]
    assert _cache_has_requested_classes(both, asset_type=None) is True


def test_a4_micro_price_pepe_preserves_ohlc_chart_and_squeeze_momentum():
    """A4: Micro-cap prices (~0.000004) must preserve precision in OHLCV, X-Ray chart, VCP & Squeeze."""
    n = 80
    dates = pd.bdate_range("2026-01-01", periods=n)
    # Build gentle compression then upward breakout at PEPE price scale (~0.000004)
    closes = [0.00000400 + i * 0.00000001 for i in range(n)]
    raw_df = pd.DataFrame(
        {
            "Open": [c * 0.995 for c in closes],
            "High": [c * 1.015 for c in closes],
            "Low": [c * 0.985 for c in closes],
            "Close": closes,
            "Volume": [1e12] * n,
        },
        index=dates,
    )
    recs = _df_to_records(raw_df)
    assert recs[0]["close"] != recs[-1]["close"]
    assert recs[-1]["high"] > recs[-1]["low"]

    df_clean = pd.DataFrame(recs)
    sepa_mock = {
        "price": recs[-1]["close"],
        "trade_plan": {"entry_pivot": recs[-1]["close"], "stop_loss_price": recs[-1]["close"] * 0.94},
        "vcp": {"pivot_price": recs[-1]["close"], "contraction_legs": []},
    }
    chart = build_chart_payload(df_clean, None, sepa_mock)
    assert chart["sma50"][-1]["value"] > 0
    assert chart["suggested_stop_6pct"] > 0
    assert _round_price(0.00000412) == 0.00000412

    _, _, sq_mom, _ = _count_prior_squeeze_bars(df_clean)
    assert sq_mom > 0


def test_a6_dynamic_earnings_days_recalculated_from_cache():
    """A6: Cached fundamentals with stale days_to_earnings=15 must recalculate dynamically today."""
    today_ny = datetime.now(NY_TZ).date()
    in_10d = (today_ny + timedelta(days=10)).isoformat()
    stale_cached = {
        "ticker": "NVDA",
        "next_earnings_date": in_10d,
        "days_to_earnings": 15,
        "earnings_within_14d": False,
    }
    refreshed = _refresh_dynamic_earnings_days(stale_cached)
    assert refreshed["days_to_earnings"] == 10
    assert refreshed["earnings_within_14d"] is True


def test_m2_paper_trading_sma_cache_separates_trailing_modes(tmp_path):
    """M2: Two open positions on same ticker with SMA10 vs SMA50 must not overwrite each other's trailing MA."""
    test_db = Database(db_path=tmp_path / "m2.db")
    svc = PaperTradingService(database=test_db)
    p1 = svc.open_position(
        PaperPositionCreate(
            ticker="NVDA", asset_type="stock", entry_price=100.0, capital_eur=100.0,
            stop_loss_pct=6.0, quantity=1.0, trailing_stop_mode="SMA10",
        ),
        owner_name="A",
    )
    p2 = svc.open_position(
        PaperPositionCreate(
            ticker="NVDA", asset_type="stock", entry_price=100.0, capital_eur=100.0,
            stop_loss_pct=6.0, quantity=1.0, trailing_stop_mode="SMA50",
        ),
        owner_name="B",
    )

    def _fake_sma(ticker, window):
        return 112.0 if window == 10 else 104.0

    with patch.object(svc, "_get_trailing_sma", side_effect=_fake_sma):
        svc.update_open_positions_with_prices(price_overrides={"NVDA": 115.0})

    pos_a = [p for p in svc.list_positions(owner_name="A") if p["id"] == p1["id"]][0]
    pos_b = [p for p in svc.list_positions(owner_name="B") if p["id"] == p2["id"]][0]
    assert pos_a["stop_loss_price"] == 112.0
    assert pos_b["stop_loss_price"] == 104.0


def test_m3_macro_events_dst_aware_and_sector_etf_aliases():
    """M3: FOMC on 2026-03-18 (US EDT vs Lisbon WET mismatch week) must be 18:00 Lisboa, vs 19:00 in April."""
    ev_mar = get_upcoming_macro_events(reference_date=date(2026, 3, 17), window_days=2)
    fomc_mar = [e for e in ev_mar["upcoming_within_48h"] if e["code"] == "FOMC"][0]
    assert fomc_mar["time_pt"] == "18:00 Lisboa"

    ev_apr = get_upcoming_macro_events(reference_date=date(2026, 4, 28), window_days=2)
    fomc_apr = [e for e in ev_apr["upcoming_within_48h"] if e["code"] == "FOMC"][0]
    assert fomc_apr["time_pt"] == "19:00 Lisboa"

    assert SECTOR_TO_ETF["information technology"][0] == "XLK"
    assert SECTOR_TO_ETF["electronic technology"][0] == "XLK"
    assert SECTOR_TO_ETF["health care"][0] == "XLV"


def test_m5_cloud_backup_empty_watchlist_never_wipes_defaults(tmp_path):
    """M5: Restoring a snapshot with watchlist=[] must preserve existing default watchlist tickers."""
    test_db = Database(db_path=tmp_path / "m5.db")
    initial_count = len(test_db.get_watchlist(only_enabled=False))
    assert initial_count >= 50

    svc = GitHubCloudBackupService(database=test_db)
    svc.import_state_snapshot({"tables": {"watchlist": []}})
    after_count = len(test_db.get_watchlist(only_enabled=False))
    assert after_count == initial_count


def test_b1_b4_breadth_sma200_denominator_and_min_stop_clamp():
    """B1: pct_above_sma200 divides by evaluated_200; B4: 0.5% min stop clamp updates stop_loss_price."""
    # 1 short IPO (80 bars, above SMA50, no SMA200) + 1 mature stock (220 bars, above SMA50 & SMA200)
    dates_short = pd.bdate_range("2026-01-01", periods=80)
    dates_long = pd.bdate_range("2025-06-01", periods=220)
    df_short = pd.DataFrame({"date": dates_short, "close": np.linspace(50, 100, 80), "volume": [1e6] * 80})
    df_long = pd.DataFrame({"date": dates_long, "close": np.linspace(50, 100, 220), "volume": [1e6] * 220})

    with patch("app.services.macro_rotation.db.get_watchlist", return_value=[]):
        br = compute_stockbee_breadth({"XLK": df_short, "XLF": df_long})
    assert br["pct_above_sma50"] == 100.0
    assert br["pct_above_sma200"] == 100.0  # 1/1 mature stocks, not 1/2!

    # B4: trade plan with ultra-tight technical stop (< 0.5%) must clamp BOTH stop_loss_pct and stop_loss_price to 0.5%
    plan = compute_trade_plan(
        price=100.0,
        pivot_price=100.0,
        tight_low=None,
        max_stop_pct=0.3,
    )
    assert plan["stop_loss_pct"] == 0.5
    assert plan["stop_loss_price"] == 99.5

    # Normal tight_low=99.9 -> 99.9 * 0.995 = 99.4005 (0.60%) stays mathematically consistent
    plan2 = compute_trade_plan(price=100.0, pivot_price=100.0, tight_low=99.9, max_stop_pct=6.0)
    assert plan2["stop_loss_pct"] == 0.6
    assert abs(plan2["stop_loss_price"] - 99.4) <= 0.01
