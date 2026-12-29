from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

import ccxt
import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from app.config import settings
from app.database import db
from app.services.market_clock import NY_TZ

logger = logging.getLogger(__name__)

_RATE_LOCK = threading.Lock()
_LAST_REQ_TS = 0.0
_MIN_SPACING_SEC = 0.12

# Circuit breakers for public crypto exchanges (Binance returns HTTP 451 in US datacenters like Render)
_BINANCE_CLIENT: Optional[ccxt.binance] = None
_BINANCE_BLOCKED_UNTIL: float = 0.0
_KRAKEN_CLIENT: Optional[ccxt.kraken] = None
_KRAKEN_BLOCKED_UNTIL: float = 0.0

KNOWN_CRYPTO_BASES = {
    "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "TRX", "AVAX", "LINK",
    "SUI", "TON", "SHIB", "DOT", "BCH", "LTC", "NEAR", "UNI", "APT", "ICP",
    "PEPE", "RENDER", "TAO", "FET", "AAVE", "ARB", "OP", "INJ", "ATOM", "HBAR",
    "MATIC", "POL", "FIL", "SEI", "TIA", "WIF", "BONK", "RUNE", "STX", "IMX",
}

# Verified Yahoo Finance CoinMarketCap-suffixed symbols for cryptos that are missing or collide with wrong coins on Yahoo
YF_CRYPTO_ALIASES: dict[str, str] = {
    "SUI-USD": "SUI20947-USD",
    "UNI-USD": "UNI7083-USD",
    "TAO-USD": "TAO22974-USD",
    "PEPE-USD": "PEPE24478-USD",
    "APT-USD": "APT21794-USD",
    "ARB-USD": "ARB11841-USD",
    "TON-USD": "TON11419-USD",
    "STX-USD": "STX4847-USD",
    "IMX-USD": "IMX10603-USD",
    "POL-USD": "POL28321-USD",
}


def _rate_limit_wait() -> None:
    global _LAST_REQ_TS
    with _RATE_LOCK:
        now = time.monotonic()
        elapsed = now - _LAST_REQ_TS
        if elapsed < _MIN_SPACING_SEC:
            time.sleep(_MIN_SPACING_SEC - elapsed)
        _LAST_REQ_TS = time.monotonic()


def normalize_ticker(raw: str) -> str:
    t = raw.strip().upper().replace(" ", "")
    if "/" in t:
        base, quote = t.split("/", 1)
        if quote in ("USDT", "USD", "USDC", "BUSD"):
            return f"{base}-USD"
        return f"{base}-{quote}"
    if t.endswith("USDT") and len(t) > 4:
        return f"{t[:-4]}-USD"
    if t in KNOWN_CRYPTO_BASES:
        return f"{t}-USD"
    return t


def is_crypto_ticker(ticker: str) -> bool:
    t = ticker.strip().upper()
    if t.endswith("-USD") or t.endswith("-USDT") or "/" in t:
        base = t.split("-")[0].split("/")[0]
        if base in KNOWN_CRYPTO_BASES or t.endswith("-USD"):
            return True
    return t in KNOWN_CRYPTO_BASES


def to_binance_symbol(ticker: str) -> Optional[str]:
    t = normalize_ticker(ticker)
    if not t.endswith("-USD"):
        return None
    base = t[:-4]
    return f"{base}/USDT"


def to_kraken_symbol(ticker: str) -> Optional[str]:
    t = normalize_ticker(ticker)
    if not t.endswith("-USD"):
        return None
    base = t[:-4]
    return f"{base}/USD"


def to_yfinance_symbol(ticker: str) -> str:
    t = normalize_ticker(ticker)
    return YF_CRYPTO_ALIASES.get(t, t)


def _round_ohlcv_px(val: float) -> float:
    """Magnitude-aware OHLCV rounding so micro-cap cryptos (PEPE/SHIB ~0.000004) never collapse to flat lines."""
    av = abs(val)
    if av >= 100:
        return round(val, 4)
    if av >= 1:
        return round(val, 6)
    if av >= 0.01:
        return round(val, 7)
    if av >= 0.0001:
        return round(val, 9)
    return round(val, 11)


def _get_binance_client() -> Optional[ccxt.binance]:
    global _BINANCE_CLIENT, _BINANCE_BLOCKED_UNTIL
    if time.time() < _BINANCE_BLOCKED_UNTIL:
        return None
    if _BINANCE_CLIENT is None:
        _BINANCE_CLIENT = ccxt.binance(
            {
                "enableRateLimit": True,
                "timeout": 5000,
                "options": {"defaultType": "spot"},
            }
        )
    return _BINANCE_CLIENT


def _get_kraken_client() -> Optional[ccxt.kraken]:
    """US-accessible public spot fallback (never returns HTTP 451 on Render US servers)."""
    global _KRAKEN_CLIENT, _KRAKEN_BLOCKED_UNTIL
    if time.time() < _KRAKEN_BLOCKED_UNTIL:
        return None
    if _KRAKEN_CLIENT is None:
        _KRAKEN_CLIENT = ccxt.kraken(
            {
                "enableRateLimit": True,
                "timeout": 6000,
            }
        )
    return _KRAKEN_CLIENT


def _records_to_df(records: list[dict]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(records)
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    df["volume"] = df["volume"].fillna(0.0)
    return df


def _df_to_records(df: pd.DataFrame) -> list[dict]:
    records: list[dict] = []
    if df is None or df.empty:
        return records
    work = df.copy()
    required = {"open", "high", "low", "close"}
    if isinstance(work.columns, pd.MultiIndex):
        # yfinance >= 0.2.50 / 1.x returns MultiIndex([('NVDA', 'Open'), ...]) even for single-ticker downloads.
        # Automatically pick whichever level contains OHLC column names.
        chosen = None
        for lvl in range(work.columns.nlevels):
            lvl_vals = [str(x).lower() for x in work.columns.get_level_values(lvl)]
            if required.issubset(set(lvl_vals)):
                chosen = work.columns.get_level_values(lvl)
                break
        work.columns = chosen if chosen is not None else work.columns.get_level_values(0)
    work = work.rename(columns={c: str(c).lower() for c in work.columns})
    if work.columns.duplicated().any():
        work = work.loc[:, ~work.columns.duplicated()]
    if not required.issubset(set(work.columns)):
        return records
    if "volume" not in work.columns:
        work["volume"] = 0.0

    for idx, row in work.iterrows():
        try:
            o = float(row["open"])
            h = float(row["high"])
            l = float(row["low"])
            c = float(row["close"])
            v = float(row["volume"]) if pd.notna(row["volume"]) else 0.0
            if any(math.isnan(x) or math.isinf(x) for x in (o, h, l, c)):
                continue
            if isinstance(idx, (pd.Timestamp, datetime)):
                dt_str = idx.strftime("%Y-%m-%d")
            else:
                dt_str = str(idx)[:10]
            records.append(
                {
                    "date": dt_str,
                    "open": _round_ohlcv_px(o),
                    "high": _round_ohlcv_px(h),
                    "low": _round_ohlcv_px(l),
                    "close": _round_ohlcv_px(c),
                    "volume": round(max(v, 0.0), 4),
                }
            )
        except Exception:
            continue

    # Deduplicate by date keeping last
    dedup: dict[str, dict] = {}
    for rec in records:
        dedup[rec["date"]] = rec
    return [dedup[k] for k in sorted(dedup.keys())]


def _fetch_crypto_ccxt(ticker: str, limit: int = 420) -> Optional[list[dict]]:
    global _BINANCE_BLOCKED_UNTIL
    client = _get_binance_client()
    symbol = to_binance_symbol(ticker)
    if client is None or not symbol:
        return None
    try:
        _rate_limit_wait()
        ohlcv = client.fetch_ohlcv(symbol, timeframe="1d", limit=limit)
        if not ohlcv or len(ohlcv) < 30:
            return None
        records = []
        for candle in ohlcv:
            ts_ms, o, h, l, c, v = candle[:6]
            dt_str = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
            if None in (o, h, l, c):
                continue
            records.append(
                {
                    "date": dt_str,
                    "open": _round_ohlcv_px(float(o)),
                    "high": _round_ohlcv_px(float(h)),
                    "low": _round_ohlcv_px(float(l)),
                    "close": _round_ohlcv_px(float(c)),
                    "volume": round(float(v or 0.0), 4),
                }
            )
        return records if len(records) >= 30 else None
    except Exception as exc:
        msg = str(exc).lower()
        # Geo-restriction (451) or network unreachable -> pause Binance attempts for 15 minutes
        if "451" in msg or "restricted" in msg or "timed out" in msg or "connection" in msg:
            _BINANCE_BLOCKED_UNTIL = time.time() + 900
            logger.warning("Binance public API indisponível (%s). A usar fallback Kraken/yfinance.", exc)
        else:
            logger.debug("Binance fetch falhou para %s: %s", ticker, exc)
        return None


def _fetch_crypto_kraken(ticker: str, limit: int = 420) -> Optional[list[dict]]:
    """US-friendly CCXT spot fallback (Kraken) for when Binance returns HTTP 451 on Render US servers."""
    global _KRAKEN_BLOCKED_UNTIL
    client = _get_kraken_client()
    symbol = to_kraken_symbol(ticker)
    if client is None or not symbol:
        return None
    try:
        _rate_limit_wait()
        ohlcv = client.fetch_ohlcv(symbol, timeframe="1d", limit=min(limit, 720))
        if not ohlcv or len(ohlcv) < 30:
            return None
        records = []
        for candle in ohlcv:
            ts_ms, o, h, l, c, v = candle[:6]
            dt_str = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
            if None in (o, h, l, c):
                continue
            records.append(
                {
                    "date": dt_str,
                    "open": _round_ohlcv_px(float(o)),
                    "high": _round_ohlcv_px(float(h)),
                    "low": _round_ohlcv_px(float(l)),
                    "close": _round_ohlcv_px(float(c)),
                    "volume": round(float(v or 0.0), 4),
                }
            )
        return records if len(records) >= 30 else None
    except Exception as exc:
        msg = str(exc).lower()
        if "timed out" in msg or "connection" in msg or "429" in msg:
            _KRAKEN_BLOCKED_UNTIL = time.time() + 300
            logger.warning("Kraken public API indisponível (%s). A usar fallback yfinance.", exc)
        else:
            logger.debug("Kraken fetch falhou para %s: %s", ticker, exc)
        return None


def _fetch_yfinance_single(ticker: str, period: str = "15mo") -> Optional[list[dict]]:
    try:
        _rate_limit_wait()
        yf_sym = to_yfinance_symbol(ticker)
        tk = yf.Ticker(yf_sym)
        # Strictly prepost=False so 23/5 Overnight / Pre-Market / After-Hours noise NEVER contaminates daily indicators or bot stops
        hist = tk.history(period=period, interval="1d", auto_adjust=True, prepost=False)
        records = _df_to_records(hist)
        return records if records else None
    except Exception as exc:
        logger.warning("yfinance single fetch falhou para %s: %s", ticker, exc)
        return None


def get_ohlcv(
    ticker: str,
    period: str = "15mo",
    force_refresh: bool = False,
) -> tuple[pd.DataFrame, str, list[str]]:
    """
    Fetch daily OHLCV DataFrame with SQLite TTL caching.
    Returns (DataFrame, data_source, warnings).
    """
    norm = normalize_ticker(ticker)
    cache_key = f"ohlcv:{norm}:{period}"
    warnings: list[str] = []

    if not force_refresh:
        cached = db.cache_get(cache_key)
        if cached and isinstance(cached, dict) and cached.get("records"):
            return _records_to_df(cached["records"]), cached.get("source", "cache"), warnings

    records: Optional[list[dict]] = None
    source = "yfinance"

    if is_crypto_ticker(norm):
        limit = 450 if period in ("15mo", "18mo", "2y") else 365
        records = _fetch_crypto_ccxt(norm, limit=limit)
        if records:
            source = "ccxt:binance"
        else:
            records = _fetch_crypto_kraken(norm, limit=limit)
            if records:
                source = "ccxt:kraken"
            else:
                records = _fetch_yfinance_single(norm, period=period)
                source = "yfinance:fallback"
    else:
        records = _fetch_yfinance_single(norm, period=period)
        source = "yfinance"

    if records:
        db.cache_set(
            cache_key,
            "prices",
            {"records": records, "source": source},
            settings.cache_ttl_prices,
        )
        return _records_to_df(records), source, warnings

    # Fallback to stale cache if available
    stale = db.cache_get(cache_key, allow_stale=True)
    if stale and isinstance(stale, dict) and stale.get("records"):
        warnings.append(f"A usar dados em cache (desatualizados) para {norm} devido a falha temporária na fonte.")
        return _records_to_df(stale["records"]), f"{stale.get('source', 'cache')}:stale", warnings

    warnings.append(f"Não foi possível obter histórico de preços para {norm}.")
    return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"]), "none", warnings


def get_batch_ohlcv(
    tickers: list[str],
    period: str = "15mo",
    force_refresh: bool = False,
    progress_callback=None,
) -> tuple[dict[str, pd.DataFrame], dict[str, str], list[str]]:
    """
    Fetch OHLCV for many tickers efficiently using SQLite cache + chunked yf.download + ccxt for crypto.
    Uses cloud-safe concurrency (chunk=15, threads=4, timeout=15s) and optional progress_callback(done, total, label).
    Returns (dataframes_by_ticker, sources_by_ticker, warnings).
    """
    result: dict[str, pd.DataFrame] = {}
    sources: dict[str, str] = {}
    warnings: list[str] = []
    missing_stocks: list[str] = []
    missing_crypto: list[str] = []

    unique_tickers = list(dict.fromkeys(normalize_ticker(t) for t in tickers if t and t.strip()))

    for t in unique_tickers:
        cache_key = f"ohlcv:{t}:{period}"
        if not force_refresh:
            cached = db.cache_get(cache_key)
            if cached and isinstance(cached, dict) and cached.get("records"):
                result[t] = _records_to_df(cached["records"])
                sources[t] = cached.get("source", "cache")
                continue
        if is_crypto_ticker(t):
            missing_crypto.append(t)
        else:
            missing_stocks.append(t)

    # 1. Crypto: try Binance public API first (when not geo-blocked).
    # Any failed/blocked cryptos go to fast batched yfinance (with verified CoinMarketCap aliases) first,
    # and ONLY individual coins still missing after yfinance fall back to Kraken (avoiding 30+ sequential calls on Render!).
    crypto_yf_fallback: list[str] = []
    for ct in missing_crypto:
        recs = _fetch_crypto_ccxt(ct, limit=450)
        if recs:
            db.cache_set(f"ohlcv:{ct}:{period}", "prices", {"records": recs, "source": "ccxt:binance"}, settings.cache_ttl_prices)
            result[ct] = _records_to_df(recs)
            sources[ct] = "ccxt:binance"
            continue
        crypto_yf_fallback.append(ct)

    # 2. Batch download stocks + crypto fallbacks via yf.download in cloud-safe chunks of 15
    # Using threads=False prevents intermittent Yahoo Finance cookie/crumb failures on yfinance 1.x,
    # and Crypto aliases map SUI/UNI/TAO/PEPE/APT/ARB/TON to their real Yahoo symbols.
    yf_queue = missing_stocks + crypto_yf_fallback
    chunk_size = 15
    total_chunks = max(1, (len(yf_queue) + chunk_size - 1) // chunk_size)
    for chunk_idx, i in enumerate(range(0, len(yf_queue), chunk_size), start=1):
        chunk = yf_queue[i : i + chunk_size]
        if progress_callback:
            try:
                progress_callback(
                    chunk_idx - 1,
                    total_chunks,
                    f"Lote {chunk_idx}/{total_chunks} ({chunk[0]}…{chunk[-1]})",
                )
            except Exception:
                pass
        if i > 0:
            time.sleep(0.35)  # Polite pacing between Yahoo Finance chunks
        try:
            if len(chunk) == 1:
                # Single-ticker chunk: use Ticker.history() directly (avoids yf.download MultiIndex quirks & flakiness)
                t = chunk[0]
                recs = _fetch_yfinance_single(t, period=period)
                if recs:
                    src = "yfinance:fallback" if t in crypto_yf_fallback else "yfinance"
                    db.cache_set(f"ohlcv:{t}:{period}", "prices", {"records": recs, "source": src}, settings.cache_ttl_prices)
                    result[t] = _records_to_df(recs)
                    sources[t] = src
            else:
                yf_syms = [to_yfinance_symbol(t) for t in chunk]
                _rate_limit_wait()
                raw = yf.download(
                    tickers=yf_syms,
                    period=period,
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=True,
                    prepost=False,
                    threads=False,
                    timeout=15,
                    progress=False,
                )
                if raw is not None and not raw.empty:
                    for t, yf_sym in zip(chunk, yf_syms):
                        try:
                            if isinstance(raw.columns, pd.MultiIndex):
                                if yf_sym in raw.columns.get_level_values(0):
                                    sub_df = raw[yf_sym]
                                elif yf_sym in raw.columns.get_level_values(-1):
                                    sub_df = raw.xs(yf_sym, axis=1, level=-1)
                                else:
                                    sub_df = None
                            else:
                                sub_df = raw
                            if sub_df is None or sub_df.empty:
                                continue
                            recs = _df_to_records(sub_df)
                            if recs:
                                src = "yfinance:fallback" if t in crypto_yf_fallback else "yfinance"
                                db.cache_set(f"ohlcv:{t}:{period}", "prices", {"records": recs, "source": src}, settings.cache_ttl_prices)
                                result[t] = _records_to_df(recs)
                                sources[t] = src
                        except Exception as inner_exc:
                            logger.debug("Erro ao processar %s do batch yfinance: %s", t, inner_exc)

                # Retry up to 3 missing tickers individually if Yahoo dropped part of the batch
                missed = [t for t in chunk if t not in result or result[t].empty]
                for t in missed[:3]:
                    recs = _fetch_yfinance_single(t, period=period)
                    if recs:
                        src = "yfinance:fallback" if t in crypto_yf_fallback else "yfinance"
                        db.cache_set(f"ohlcv:{t}:{period}", "prices", {"records": recs, "source": src}, settings.cache_ttl_prices)
                        result[t] = _records_to_df(recs)
                        sources[t] = src
        except Exception as exc:
            warnings.append(f"Falha parcial no download em lote ({chunk[0]}..{chunk[-1]}): {exc}")
            logger.warning("yf.download batch falhou: %s", exc)
        if progress_callback:
            try:
                progress_callback(chunk_idx, total_chunks, f"Lote {chunk_idx}/{total_chunks} concluído")
            except Exception:
                pass

    # 2b. US-accessible Kraken safety net ONLY for individual cryptos that Yahoo still missed
    for ct in crypto_yf_fallback:
        if ct not in result or result[ct].empty:
            recs_kr = _fetch_crypto_kraken(ct, limit=450)
            if recs_kr:
                db.cache_set(f"ohlcv:{ct}:{period}", "prices", {"records": recs_kr, "source": "ccxt:kraken"}, settings.cache_ttl_prices)
                result[ct] = _records_to_df(recs_kr)
                sources[ct] = "ccxt:kraken"

    # 3. Stale cache fallback for any still-missing ticker
    for t in unique_tickers:
        if t not in result or result[t].empty:
            stale = db.cache_get(f"ohlcv:{t}:{period}", allow_stale=True)
            if stale and isinstance(stale, dict) and stale.get("records"):
                result[t] = _records_to_df(stale["records"])
                sources[t] = f"{stale.get('source', 'cache')}:stale"
                warnings.append(f"Usada cache anterior para {t}.")

    return result, sources, warnings


def get_latest_price(ticker: str, force_refresh: bool = False) -> tuple[Optional[float], list[str]]:
    df, _, warnings = get_ohlcv(ticker, period="1mo", force_refresh=force_refresh)
    if df.empty:
        # Try 15mo cache if already stored
        df2, _, w2 = get_ohlcv(ticker, period="15mo", force_refresh=False)
        if not df2.empty:
            return float(df2["close"].iloc[-1]), warnings
        return None, warnings + w2
    return float(df["close"].iloc[-1]), warnings


def get_eurusd_rate(force_refresh: bool = False) -> tuple[float, list[str]]:
    """
    Fetches live EUR/USD exchange rate with multi-tier free fallbacks & 15-min SQLite cache:
    1. Yahoo Finance EURUSD=X (5d history / fast_info)
    2. European Central Bank (Frankfurter free public API)
    3. Stale SQLite cache -> 1.08 last resort.
    Returns (rate_usd_per_1_eur, warnings). Example: 1.08 means 1 EUR = 1.08 USD.
    """
    cache_key = "fx:EURUSD=X"
    if not force_refresh:
        cached = db.cache_get(cache_key)
        if isinstance(cached, dict) and cached.get("rate"):
            return float(cached["rate"]), []

    warnings: list[str] = []
    # Tier 1: Yahoo Finance short history (5d) + fast_info
    try:
        _rate_limit_wait()
        tk = yf.Ticker("EURUSD=X")
        hist = tk.history(period="5d", interval="1d", prepost=False)
        rate_val = None
        if hist is not None and not hist.empty and "Close" in hist.columns:
            rate_val = _safe_float(hist["Close"].dropna().iloc[-1])
        if rate_val is None:
            fi = getattr(tk, "fast_info", None)
            if fi is not None:
                rate_val = _safe_float(fi.get("lastPrice") or fi.get("previousClose"))
        if rate_val is not None and 0.5 < rate_val < 2.5:
            rate = round(float(rate_val), 5)
            db.cache_set(cache_key, "prices", {"rate": rate}, max(settings.cache_ttl_prices, 900))
            return rate, warnings
    except Exception as exc:
        logger.debug("Falha Yahoo EURUSD=X (5d/fast_info): %s", exc)

    # Tier 2: Free ECB Frankfurter API (zero key, zero rate-limit issues)
    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get("https://api.frankfurter.app/latest", params={"from": "EUR", "to": "USD"})
            if resp.status_code == 200:
                data = resp.json()
                ecb_rate = _safe_float((data.get("rates") or {}).get("USD"))
                if ecb_rate is not None and 0.5 < ecb_rate < 2.5:
                    rate = round(float(ecb_rate), 5)
                    db.cache_set(cache_key, "prices", {"rate": rate}, max(settings.cache_ttl_prices, 900))
                    return rate, warnings
    except Exception as exc:
        logger.debug("Falha fallback BCE Frankfurter EUR/USD: %s", exc)

    stale = db.cache_get(cache_key, allow_stale=True)
    if isinstance(stale, dict) and stale.get("rate"):
        warnings.append("Taxa EUR/USD carregada da cache anterior.")
        return float(stale["rate"]), warnings

    warnings.append("Taxa EUR/USD indisponível; usada estimativa de segurança 1.08.")
    return 1.08, warnings


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val is None:
            return None
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except Exception:
        return None


def _extract_next_earnings_date(tk: yf.Ticker, info: dict) -> Optional[str]:
    today = datetime.now(NY_TZ).date()
    candidates: list[datetime.date] = []

    # Method 1: calendar dict/DataFrame
    try:
        cal = tk.calendar
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
            if isinstance(ed, list):
                for item in ed:
                    if hasattr(item, "date"):
                        candidates.append(item.date())
                    elif isinstance(item, datetime):
                        candidates.append(item.date())
                    elif hasattr(item, "year"):
                        candidates.append(item)
            elif hasattr(ed, "year"):
                candidates.append(ed.date() if isinstance(ed, datetime) else ed)
        elif isinstance(cal, pd.DataFrame) and not cal.empty:
            for col in cal.columns:
                val = cal[col].iloc[0]
                if isinstance(val, (pd.Timestamp, datetime)):
                    candidates.append(val.date())
    except Exception:
        pass

    # Method 2: info timestamps
    for key in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd"):
        ts = info.get(key)
        if isinstance(ts, (int, float)) and ts > 0:
            try:
                d = datetime.fromtimestamp(ts, tz=NY_TZ).date()
                candidates.append(d)
            except Exception:
                pass

    future = sorted(d for d in candidates if d >= today)
    if future:
        return future[0].isoformat()
    return None


def _refresh_dynamic_earnings_days(data: dict[str, Any]) -> dict[str, Any]:
    """Always recompute days_to_earnings & earnings_within_14d from next_earnings_date using NY calendar date."""
    out = dict(data)
    next_ed = out.get("next_earnings_date")
    if next_ed:
        try:
            today_ny = datetime.now(NY_TZ).date()
            days = (datetime.fromisoformat(str(next_ed)[:10]).date() - today_ny).days
            out["days_to_earnings"] = days
            out["earnings_within_14d"] = 0 <= days <= 14
        except Exception:
            pass
    return out


def get_fundamentals_and_earnings(
    ticker: str,
    force_refresh: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """
    Fetch stock fundamentals & upcoming earnings date with 24h SQLite TTL cache.
    Gracefully handles crypto and Yahoo Finance partial failures.
    """
    norm = normalize_ticker(ticker)
    cache_key = f"fund:{norm}"
    warnings: list[str] = []

    if not force_refresh:
        cached = db.cache_get(cache_key)
        if cached and isinstance(cached, dict):
            return _refresh_dynamic_earnings_days(cached), warnings

    is_crypto = is_crypto_ticker(norm)
    base_data: dict[str, Any] = {
        "ticker": norm,
        "asset_type": "crypto" if is_crypto else "stock",
        "name": norm,
        "sector": "Criptomoedas" if is_crypto else None,
        "industry": "Ativo Digital" if is_crypto else None,
        "currency": "USD",
        "market_cap": None,
        "trailing_pe": None,
        "forward_pe": None,
        "revenue_growth": None,
        "earnings_growth": None,
        "profit_margins": None,
        "return_on_equity": None,
        "beta": None,
        "next_earnings_date": None,
        "days_to_earnings": None,
        "earnings_within_14d": False,
        "available": False,
    }

    try:
        _rate_limit_wait()
        tk = yf.Ticker(to_yfinance_symbol(norm))
        info = tk.info or {}
        if info:
            base_data["name"] = info.get("shortName") or info.get("longName") or norm
            base_data["currency"] = info.get("currency") or "USD"
            base_data["market_cap"] = _safe_float(info.get("marketCap"))
            base_data["available"] = True

            if not is_crypto:
                quote_type = str(info.get("quoteType") or "").upper()
                base_data["quote_type"] = quote_type
                base_data["sector"] = info.get("sector") or ("ETF Setorial / Índice" if quote_type == "ETF" else None)
                base_data["industry"] = info.get("industry") or (info.get("category") if quote_type == "ETF" else None)
                base_data["trailing_pe"] = _safe_float(info.get("trailingPE"))
                base_data["forward_pe"] = _safe_float(info.get("forwardPE"))
                base_data["revenue_growth"] = _safe_float(info.get("revenueGrowth"))
                base_data["earnings_growth"] = _safe_float(info.get("earningsGrowth"))
                base_data["profit_margins"] = _safe_float(info.get("profitMargins"))
                base_data["return_on_equity"] = _safe_float(info.get("returnOnEquity"))
                base_data["beta"] = _safe_float(info.get("beta"))

                if quote_type != "ETF":
                    next_ed = _extract_next_earnings_date(tk, info)
                    if next_ed:
                        base_data["next_earnings_date"] = next_ed
                        base_data = _refresh_dynamic_earnings_days(base_data)

        db.cache_set(cache_key, "fundamentals", base_data, settings.cache_ttl_fundamentals)
        return base_data, warnings
    except Exception as exc:
        logger.warning("Falha ao obter fundamentais para %s: %s", norm, exc)
        stale = db.cache_get(cache_key, allow_stale=True)
        if stale and isinstance(stale, dict):
            warnings.append(f"Fundamentais de {norm} carregados de cache anterior.")
            return _refresh_dynamic_earnings_days(stale), warnings
        warnings.append(f"Métricas fundamentais temporariamente indisponíveis para {norm}.")
        return base_data, warnings


_EXTENDED_EU_SUFFIXES = (".LS", ".DE", ".PA", ".AS", ".MC", ".MI", ".L", ".SW", ".ST")


def get_extended_quote(
    ticker: str,
    session_hint: Optional[str] = None,
    force_refresh: bool = False,
) -> Optional[dict[str, Any]]:
    """
    Fetches indicative Extended-Hours quote (`preMarketPrice` / `postMarketPrice`) SEPARATELY from
    `regularMarketPrice` — strictly for visual radar / opening gap awareness (NEVER used by bot execution!).
    Cached for 3 minutes in SQLite to avoid unnecessary API load on Render Free Tier.
    """
    norm = normalize_ticker(ticker)
    if not norm or is_crypto_ticker(norm) or norm.endswith(_EXTENDED_EU_SUFFIXES):
        return None

    sess = (session_hint or "").upper()
    if not sess:
        from app.services.market_clock import get_us_market_session
        sess = get_us_market_session()["session"]

    if sess not in ("OVERNIGHT_23_5", "PRE_MARKET", "AFTER_HOURS"):
        return None

    cache_key = f"extquote:{norm}"
    if not force_refresh:
        cached = db.cache_get(cache_key)
        if cached is not None and isinstance(cached, dict):
            return cached if cached.get("available") else None

    try:
        _rate_limit_wait()
        tk = yf.Ticker(norm)
        info = tk.info or {}
        reg_px = _safe_float(info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose"))
        pre_px = _safe_float(info.get("preMarketPrice"))
        post_px = _safe_float(info.get("postMarketPrice"))
        pre_t = int(info.get("preMarketTime") or 0)
        post_t = int(info.get("postMarketTime") or 0)

        ext_px: Optional[float] = None
        ext_src = ""
        if sess == "PRE_MARKET":
            if pre_px and pre_px > 0:
                ext_px, ext_src = pre_px, "preMarket"
            elif post_px and post_px > 0:
                ext_px, ext_src = post_px, "postMarket"
        elif sess == "AFTER_HOURS":
            if post_px and post_px > 0:
                ext_px, ext_src = post_px, "postMarket"
            elif pre_px and pre_px > 0:
                ext_px, ext_src = pre_px, "preMarket"
        else:
            # OVERNIGHT_23_5: pick the fresher non-null extended feed
            if post_px and post_px > 0 and (not pre_px or post_t >= pre_t):
                ext_px, ext_src = post_px, "postMarket"
            elif pre_px and pre_px > 0:
                ext_px, ext_src = pre_px, "preMarket"

        if not ext_px or not reg_px or reg_px <= 0:
            db.cache_set(cache_key, "prices", {"available": False}, 180)
            return None

        chg_pct = round(((ext_px - reg_px) / reg_px) * 100.0, 2)
        ext_lbl = (
            "Overnight 23/5"
            if sess == "OVERNIGHT_23_5"
            else ("Pre-Market" if ext_src == "preMarket" else "After-Hours")
        )
        payload = {
            "available": True,
            "ticker": norm,
            "regular_price": round(reg_px, 4),
            "extended_price": round(ext_px, 4),
            "extended_change_pct": chg_pct,
            "extended_source": ext_src,
            "extended_label": ext_lbl,
            "session": sess,
        }
        db.cache_set(cache_key, "prices", payload, 180)
        return payload
    except Exception as exc:
        logger.debug("Extended quote indisponível para %s: %s", norm, exc)
        return None


def get_extended_quotes_batch(
    tickers: list[str],
    session_hint: Optional[str] = None,
    max_tickers: int = 15,
) -> dict[str, dict[str, Any]]:
    """Lightweight deduplicated lookup of extended quotes for open US stock positions during 23/5 / Pre / After."""
    sess = (session_hint or "").upper()
    if not sess:
        from app.services.market_clock import get_us_market_session
        sess = get_us_market_session()["session"]
    if sess not in ("OVERNIGHT_23_5", "PRE_MARKET", "AFTER_HOURS"):
        return {}

    out: dict[str, dict[str, Any]] = {}
    unique = list(
        dict.fromkeys(
            normalize_ticker(t)
            for t in tickers
            if t and not is_crypto_ticker(t) and not normalize_ticker(t).endswith(_EXTENDED_EU_SUFFIXES)
        )
    )[:max_tickers]
    if not unique:
        return {}

    # Parallelize extended quote lookups (4 workers, soft 5s budget) so dashboard GET never stalls 15-25s
    with ThreadPoolExecutor(max_workers=min(4, len(unique))) as pool:
        fut_map = {pool.submit(get_extended_quote, tk, sess, False): tk for tk in unique}
        try:
            for fut in as_completed(fut_map, timeout=5.5):
                tk = fut_map[fut]
                try:
                    q = fut.result()
                    if q and q.get("available"):
                        out[tk] = q
                except Exception:
                    pass
        except Exception:
            pass
    return out
