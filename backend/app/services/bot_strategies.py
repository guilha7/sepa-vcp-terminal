"""
4-Bot Strategy Brains (1 Shared Fetch -> 4 Pure Strategy Evaluators):
1. minervini         : Mark Minervini SEPA / VCP
2. qullamaggie       : Kristjan Kullamägi Momentum (Episodic Pivot & High Tight Flag)
3. institucional     : William O'Neil / CAN SLIM / Gil Morales (Pocket Pivot & 3 Weeks Tight)
4. weinstein_squeeze : Stan Weinstein Stage 1->2 + Mansfield RS + Anchored VWAP + TTM Squeeze

All 4 strategies reuse existing calculations from minervini_vcp.py, quant_signals.py,
advanced_analytics.py, and trader_edge.py without duplicating core indicator logic.
Macro traffic light gating/sizing is 100% DISABLED; `macro_regime` is stored ONLY in
`entry_snapshot_json` for statistical audit.
"""

from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.config import CRYPTO_SECTORS
from app.services.advanced_analytics import compute_volume_quality, fetch_institutional_and_quarterly
from app.services.market_data import get_fundamentals_and_earnings, is_crypto_ticker
from app.services.news_sentiment import get_asset_news
from app.services.quant_signals import (
    compute_adr_and_atr_extension,
    compute_anchored_vwaps,
    compute_mansfield_rs,
    compute_weinstein_stage,
    detect_episodic_pivot,
    detect_high_tight_flag,
    detect_pocket_pivot,
    detect_three_weeks_tight,
    detect_ttm_squeeze,
)
from app.services.trader_edge import compute_dcr_and_volume_runrate

LISBON_TZ = ZoneInfo("Europe/Lisbon")

BOT_IDS: tuple[str, ...] = ("minervini", "qullamaggie", "institucional", "weinstein_squeeze")

BOT_SPECS: dict[str, dict[str, Any]] = {
    "minervini": {
        "bot_id": "minervini",
        "name": "Minervini SEPA / VCP",
        "label": "Minervini SEPA / VCP",
        "short_name": "Minervini SEPA",
        "short_label": "Minervini SEPA",
        "color": "#10b981",
        "accent": "emerald",
        "emoji": "🟢",
        "tg_prefix": "[MINERVINI]",
        "tg_badge": "🟢 [MINERVINI]",
        "tagline": "Stage 2 (8/8), contrações VCP, Stop Técnico Real ≤ 7%, Parcial 2R + EMA 10/SMA 20.",
        "default_max_stop_pct": 7.0,
        "max_stop_cap": 7.0,
        "max_stop_ceiling": 7.0,
        "allowed_trailing_modes": ("EMA10", "SMA20"),
        "default_trailing_mode": "EMA10",
        "default_partial_pct": 50.0,
        "default_min_score": 65.0,
    },
    "qullamaggie": {
        "bot_id": "qullamaggie",
        "name": "Qullamaggie Momentum (EP & HTF)",
        "label": "Qullamaggie Momentum (EP & HTF)",
        "short_name": "Qullamaggie",
        "short_label": "Qullamaggie",
        "color": "#06b6d4",
        "accent": "cyan",
        "emoji": "⚡",
        "tg_prefix": "[QULLAMAGGIE]",
        "tg_badge": "⚡ [QULLAMAGGIE]",
        "tagline": "ADR% ≥ 4%, Episodic Pivots (gap ≥ 8% / vol ≥ 3x) & High Tight Flags, Stop LOD ≤ 1x ADR, Parcial 2R ou 4d ≥ 1.5R + SMA 10/20.",
        "default_max_stop_pct": 7.5,
        "max_stop_cap": 8.0,
        "max_stop_ceiling": 8.0,
        "allowed_trailing_modes": ("SMA10", "SMA20"),
        "default_trailing_mode": "SMA10",
        "default_partial_pct": 50.0,
        "default_min_score": 50.0,
    },
    "institucional": {
        "bot_id": "institucional",
        "name": "Institucional (O'Neil / CAN SLIM)",
        "label": "Institucional (O'Neil / CAN SLIM)",
        "short_name": "Institucional",
        "short_label": "Institucional",
        "color": "#a855f7",
        "accent": "purple",
        "emoji": "🏛️",
        "tg_prefix": "[INSTITUCIONAL]",
        "tg_badge": "🏛️ [INSTITUCIONAL]",
        "tagline": "Volume Rating A/B, Pocket Pivots & 3 Weeks Tight, Code 33 & Insiders, Regra 8 Semanas (+20% em 15d) + 2 Fechos < EMA 10 / SMA 50.",
        "default_max_stop_pct": 7.0,
        "max_stop_cap": 8.0,
        "max_stop_ceiling": 8.0,
        "allowed_trailing_modes": ("EMA10_2D", "SMA50"),
        "default_trailing_mode": "EMA10_2D",
        "default_partial_pct": 50.0,
        "default_min_score": 55.0,
    },
    "weinstein_squeeze": {
        "bot_id": "weinstein_squeeze",
        "name": "Weinstein & TTM Squeeze",
        "label": "Weinstein & TTM Squeeze",
        "short_name": "Weinstein & Squeeze",
        "short_label": "Weinstein & Squeeze",
        "color": "#f59e0b",
        "accent": "amber",
        "emoji": "🌀",
        "tg_prefix": "[WEINSTEIN]",
        "tg_badge": "🌀 [WEINSTEIN]",
        "tagline": "Stage 1→2 (SMA 150), Mansfield RS > 0, acima do AVWAP, TTM Squeeze Fire (≥ 4 barras) ou Breakout 2x Vol + Trailing SMA 50/150/AVWAP.",
        "default_max_stop_pct": 7.0,
        "max_stop_cap": 8.0,
        "max_stop_ceiling": 8.0,
        "allowed_trailing_modes": ("SMA50", "SMA150", "AVWAP"),
        "default_trailing_mode": "SMA50",
        "default_partial_pct": 50.0,
        "default_min_score": 55.0,
    },
}

BOT_META = BOT_SPECS

# Unified metadata view (exposes both name/label, short_name/short_label, tg_badge/emoji+tg_prefix, max_stop_cap/ceiling)
BOT_META: dict[str, dict[str, Any]] = {}
for _bid, _spec in BOT_SPECS.items():
    _parts = _spec["tg_badge"].split(" ", 1)
    _emoji = _parts[0] if _parts else "🤖"
    _prefix = _parts[1] if len(_parts) > 1 else f"[{_bid.upper()}]"
    BOT_META[_bid] = {
        **_spec,
        "label": _spec["name"],
        "short_label": _spec["short_name"],
        "emoji": _emoji,
        "tg_prefix": _prefix,
        "max_stop_ceiling": _spec["max_stop_cap"],
    }

YF_SECTOR_TO_PT: dict[str, str] = {
    "technology": "Tecnologia",
    "information technology": "Tecnologia",
    "tecnologia": "Tecnologia",
    "financial services": "Financeiro",
    "financials": "Financeiro",
    "financial": "Financeiro",
    "financeiro": "Financeiro",
    "healthcare": "Saúde",
    "health care": "Saúde",
    "saúde": "Saúde",
    "saude": "Saúde",
    "energy": "Energia",
    "energia": "Energia",
    "consumer cyclical": "Consumo Discricionário",
    "consumer discretionary": "Consumo Discricionário",
    "consumo discricionário": "Consumo Discricionário",
    "consumo discricionario": "Consumo Discricionário",
    "consumer defensive": "Consumo Básico",
    "consumer staples": "Consumo Básico",
    "consumo básico": "Consumo Básico",
    "consumo basico": "Consumo Básico",
    "industrials": "Indústria",
    "industrial": "Indústria",
    "indústria": "Indústria",
    "industria": "Indústria",
    "basic materials": "Materiais",
    "materials": "Materiais",
    "materiais": "Materiais",
    "utilities": "Utilities",
    "real estate": "Imobiliário",
    "imobiliário": "Imobiliário",
    "imobiliario": "Imobiliário",
    "communication services": "Comunicações",
    "communications": "Comunicações",
    "comunicações": "Comunicações",
    "comunicacoes": "Comunicações",
}

CRYPTO_TICKER_TO_SECTOR: dict[str, str] = {
    tk.upper(): meta["name"]
    for meta in CRYPTO_SECTORS.values()
    for tk in meta["tickers"]
}


def validate_bot_id(bot_id: Optional[str]) -> str:
    bid = (bot_id or "minervini").strip().lower()
    if bid not in BOT_SPECS:
        raise ValueError(f"bot_id inválido '{bid}'. Valores aceites: {', '.join(BOT_IDS)}.")
    return bid


def _fmt_px(val: float) -> str:
    if val >= 100:
        return f"{val:.2f}"
    if val >= 1:
        return f"{val:.4f}"
    return f"{val:.6f}"


def normalize_macro_regime(macro_light: Optional[dict[str, Any]] = None, raw_regime: Optional[str] = None) -> str:
    """Used strictly for statistical audit inside entry_snapshot_json — NEVER gates or resizes trades."""
    color = ((macro_light or {}).get("color") or "").strip().lower()
    if color == "green":
        return "VERDE"
    if color == "yellow":
        return "AMARELO"
    if color == "red":
        return "VERMELHO"
    reg = (raw_regime or (macro_light or {}).get("regime") or "").strip().upper()
    if reg in ("VERDE", "RISK_ON", "GREEN"):
        return "VERDE"
    if reg in ("VERMELHO", "RISK_OFF", "RED"):
        return "VERMELHO"
    return "AMARELO" if reg else ""


def resolve_asset_sector(
    ticker: str,
    asset_type: str,
    fundamentals: Optional[dict[str, Any]] = None,
    candidate: Optional[dict[str, Any]] = None,
) -> str:
    tk = (ticker or "").upper()
    cand_sec = (candidate or {}).get("sector")
    fund_sec = (fundamentals or {}).get("sector")
    raw = str(cand_sec or fund_sec or "").strip()

    if asset_type == "crypto":
        return raw if raw else CRYPTO_TICKER_TO_SECTOR.get(tk, "Cripto Geral")
    if raw:
        return YF_SECTOR_TO_PT.get(raw.lower(), raw)
    return "Outro"


def extract_sector_rankings(macro_overview: Optional[dict[str, Any]]) -> tuple[dict[str, int], dict[str, int]]:
    us_ranks: dict[str, int] = {}
    crypto_ranks: dict[str, int] = {}
    if not isinstance(macro_overview, dict):
        return us_ranks, crypto_ranks

    for idx, item in enumerate(((macro_overview.get("us_rotation") or {}).get("sectors") or []), start=1):
        name = str(item.get("name") or "").strip()
        if name:
            us_ranks[name.lower()] = idx
        etf = str(item.get("ticker") or "").strip()
        if etf:
            us_ranks[etf.lower()] = idx

    for idx, item in enumerate(((macro_overview.get("crypto_rotation") or {}).get("sectors") or []), start=1):
        name = str(item.get("name") or "").strip()
        if name:
            crypto_ranks[name.lower()] = idx
        sec_id = str(item.get("id") or "").strip()
        if sec_id:
            crypto_ranks[sec_id.lower()] = idx

    return us_ranks, crypto_ranks


def _sector_bonus(sector_rank: Optional[int], max_pts: float) -> float:
    if sector_rank == 1:
        return max_pts
    if sector_rank == 2:
        return round(max_pts * 0.90, 2)
    if sector_rank == 3:
        return round(max_pts * 0.80, 2)
    if sector_rank is not None and sector_rank <= 5:
        return round(max_pts * 0.33, 2)
    return 0.0


def _is_strongly_negative_news(news: Optional[dict[str, Any]]) -> tuple[bool, float, int, dict[str, Any]]:
    sent = (news or {}).get("sentiment_summary") or {}
    avg_sent = float(sent.get("average_score") or 0.0)
    neg_cnt = int(sent.get("negative") or 0)
    bad = (avg_sent <= -0.25) or (sent.get("overall") == "Negativo" and neg_cnt >= 2 and avg_sent <= -0.18)
    return bad, avg_sent, neg_cnt, sent


def _resolve_projected_volume(
    ticker: str,
    asset_type: str,
    ohlcv_df: Optional[pd.DataFrame],
    candidate: dict[str, Any],
    projected_vol_override: Optional[float],
) -> tuple[float, float]:
    """Returns (projected_volume_ratio, projected_volume_shares)."""
    vcp = candidate.get("vcp") or {}
    vol_sma50 = 0.0
    if ohlcv_df is not None and not ohlcv_df.empty and "volume" in ohlcv_df.columns:
        vols = ohlcv_df["volume"].astype(float)
        vol_sma50 = float(vols.iloc[-50:].mean()) if len(vols) >= 50 else float(vols.mean())

    if projected_vol_override is not None:
        ratio = float(projected_vol_override)
        return ratio, ratio * max(vol_sma50, 1.0)

    if ohlcv_df is not None and not ohlcv_df.empty:
        dcr_info = compute_dcr_and_volume_runrate(ohlcv_df, ticker=ticker, asset_type=asset_type)
        ratio = dcr_info.get("projected_volume_ratio")
        if ratio is not None:
            r = float(ratio)
            return r, r * max(vol_sma50, 1.0)

    ratio_fb = float(vcp.get("breakout_volume_ratio") or 0.0)
    return ratio_fb, ratio_fb * max(vol_sma50, 1.0)


def _is_first_us_hour_lisbon(now_utc: Optional[datetime] = None) -> bool:
    now = now_utc or datetime.now(timezone.utc)
    pt = now.astimezone(LISBON_TZ)
    mins = pt.hour * 60 + pt.minute
    return pt.weekday() < 5 and (14 * 60 + 30) <= mins <= (15 * 60 + 35)


# =====================================================================
# BOT 1: MARK MINERVINI SEPA / VCP (100% Intact)
# =====================================================================
def compute_minervini_priority_score(
    rs_rating: Optional[float],
    rs_new_high: bool,
    real_risk_pct: float,
    projected_vol_ratio: float,
    sector_rank: Optional[int],
    dist_to_pivot_pct: float,
) -> tuple[float, dict[str, float]]:
    rs_val = max(0.0, min(float(rs_rating if rs_rating is not None else 50.0), 99.0))
    rs_pts = (rs_val / 99.0) * 30.0 + (5.0 if rs_new_high else 0.0)

    risk_clamped = max(0.5, min(float(real_risk_pct), 7.5))
    risk_pts = max(0.0, min(1.0, (7.5 - risk_clamped) / 5.5)) * 25.0

    vol_clamped = max(0.0, float(projected_vol_ratio or 0.0))
    vol_pts = min(1.0, vol_clamped / 3.5) * 20.0

    sector_pts = _sector_bonus(sector_rank, 15.0)

    dist_clamped = max(0.0, min(float(dist_to_pivot_pct), 3.0))
    pivot_pts = ((3.0 - dist_clamped) / 3.0) * 5.0

    total = round(min(100.0, max(0.0, rs_pts + risk_pts + vol_pts + sector_pts + pivot_pts)), 2)
    return total, {
        "rs_pts": round(rs_pts, 2),
        "risk_pts": round(risk_pts, 2),
        "volume_pts": round(vol_pts, 2),
        "sector_pts": round(sector_pts, 2),
        "pivot_pts": round(pivot_pts, 2),
    }


def qualify_minervini(
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    fund: Optional[dict[str, Any]],
    news: Optional[dict[str, Any]],
    projected_vol_override: Optional[float],
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
) -> dict[str, Any]:
    ticker = str(candidate["ticker"]).upper()
    asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
    vcp = candidate.get("vcp") or {}
    tt = candidate.get("trend_template") or {}
    plan = candidate.get("trade_plan") or {}
    score = float(candidate.get("score") or 0.0)
    raw_price = float(candidate.get("price") or 0.0)
    pivot = float(vcp.get("pivot_price") or plan.get("entry_pivot") or 0.0)

    if raw_price <= 0 or pivot <= 0:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem preço ou pivô válido."}
    if not tt.get("passed"):
        return {"status": "skipped", "ticker": ticker, "reason": f"Fora de Stage 2 ({tt.get('passed_count', 0)}/8)."}
    if score < float(cfg["min_vcp_score"]):
        return {"status": "skipped", "ticker": ticker, "reason": f"Score SEPA/VCP ({score}) abaixo do mínimo ({cfg['min_vcp_score']})."}
    if not (vcp.get("detected") or vcp.get("breakout_signal") or int(vcp.get("contraction_count") or 0) >= 2):
        return {"status": "skipped", "ticker": ticker, "reason": "Sem estrutura VCP válida."}

    dist_pct = round(((raw_price - pivot) / pivot) * 100.0, 2)
    if dist_pct < 0.0:
        return {"status": "skipped", "ticker": ticker, "reason": f"Ainda abaixo do pivô VCP ({dist_pct:+.2f}%)."}
    if dist_pct > 3.0:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Preço demasiado esticado (+{dist_pct:.2f}% acima do pivô VCP; limite máximo +3%).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": plan.get("technical_stop_pct"),
            "score": score,
        }

    proj_vol_val, _ = _resolve_projected_volume(ticker, asset_type, ohlcv_df, candidate, projected_vol_override)
    if proj_vol_val < 1.5:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Volume projetado insuficiente ({proj_vol_val:.2f}x < 1.50x média 50d).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": plan.get("technical_stop_pct"),
            "score": score,
        }

    slip = float(cfg["slippage_fee_pct"]) / 100.0
    effective_entry = round(raw_price * (1.0 + slip), 6)
    last_low = vcp.get("last_contraction_low") or vcp.get("tight_low")
    if last_low and float(last_low) > 0:
        real_stop_price = round(float(last_low) * 0.995, 6)
    elif plan.get("technical_stop_price"):
        real_stop_price = round(float(plan["technical_stop_price"]), 6)
    else:
        real_stop_price = 0.0

    if real_stop_price <= 0 or real_stop_price >= effective_entry:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": "Suporte técnico da última contração inválido para cálculo de stop.",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": None,
            "score": score,
        }

    real_risk_pct = round(((effective_entry - real_stop_price) / effective_entry) * 100.0, 2)
    max_stop = float(cfg["max_stop_pct"])
    if real_risk_pct > max_stop:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Base demasiado larga / Risco técnico superior a {max_stop:.0f}% ({real_risk_pct:.2f}%).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    if asset_type == "stock":
        if fund is None:
            fund, _ = get_fundamentals_and_earnings(ticker, force_refresh=False)
        if fund and fund.get("earnings_within_14d"):
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Bloqueio Anti-Armadilha: Earnings em {fund.get('days_to_earnings')} dias ({fund.get('next_earnings_date')}).",
                "price": raw_price,
                "pivot": pivot,
                "risk_pct": real_risk_pct,
                "score": score,
            }

    if news is None:
        news = get_asset_news(ticker, company_name=(fund or {}).get("name"), limit=8, force_refresh=False)
    bad_news, avg_sent, neg_cnt, sent = _is_strongly_negative_news(news)
    if bad_news:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Sentimento de notícias fortemente negativo (VADER {avg_sent:+.2f}, {neg_cnt} negativas).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    sector = resolve_asset_sector(ticker, asset_type, fundamentals=fund, candidate=candidate)
    rank_map = crypto_sector_ranks if asset_type == "crypto" else us_sector_ranks
    sector_rank = rank_map.get(sector.lower())

    rs_block = tt.get("relative_strength") or {}
    rs_rating = rs_block.get("rs_rating")
    rs_new_high = bool(rs_block.get("rs_new_high") or rs_block.get("rs_new_high_before_price"))

    priority_score, breakdown = compute_minervini_priority_score(
        rs_rating=rs_rating,
        rs_new_high=rs_new_high,
        real_risk_pct=real_risk_pct,
        projected_vol_ratio=proj_vol_val,
        sector_rank=sector_rank,
        dist_to_pivot_pct=dist_pct,
    )

    contr_str = " → ".join(f"-{c:.1f}%" for c in (vcp.get("contractions_pct") or []))
    entry_reason = (
        f"Breakout VCP acima de {_fmt_px(pivot)} (+{dist_pct:.1f}%) com volume {proj_vol_val:.2f}x"
        + (f" ({contr_str})" if contr_str else "")
        + f". Stop técnico real em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%). Ranking {priority_score:.1f}/100 ({sector})."
    )

    snapshot = {
        "bot_id": "minervini",
        "setup_type": "VCP",
        "ticker": ticker,
        "asset_type": asset_type,
        "sector": sector,
        "sector_rank": sector_rank,
        "score": score,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "contractions_pct": vcp.get("contractions_pct") or [],
        "pivot_price": pivot,
        "last_contraction_low": last_low,
        "projected_volume_ratio": proj_vol_val,
        "rs_rating": rs_rating,
        "rs_new_high": rs_new_high,
        "macro_regime": macro_regime_audit,
        "news_sentiment": sent,
        "top_headlines": [it.get("title") for it in ((news or {}).get("items") or [])[:3]],
        "earnings_next_date": (fund or {}).get("next_earnings_date"),
        "slippage_fee_pct": float(cfg["slippage_fee_pct"]),
    }

    return {
        "status": "qualified",
        "bot_id": "minervini",
        "setup_type": "VCP",
        "ticker": ticker,
        "asset_type": asset_type,
        "candidate": candidate,
        "score": score,
        "raw_price": raw_price,
        "effective_entry": effective_entry,
        "pivot": pivot,
        "dist_pct": dist_pct,
        "proj_vol_val": proj_vol_val,
        "real_stop_price": real_stop_price,
        "real_risk_pct": real_risk_pct,
        "target_2r_mult": 2.0,
        "sector": sector,
        "sector_rank": sector_rank,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "entry_reason": entry_reason,
        "snapshot": snapshot,
        "macro_regime_audit": macro_regime_audit,
    }


# =====================================================================
# BOT 2: QULLAMAGGIE MOMENTUM (EPISODIC PIVOT & HIGH TIGHT FLAG)
# =====================================================================
def compute_qullamaggie_priority_score(
    adr_pct: float,
    projected_vol_ratio: float,
    rs_rating: Optional[float],
    ret_3m_pct: float,
    real_risk_pct: float,
    setup_type: str,
    sector_rank: Optional[int],
) -> tuple[float, dict[str, float]]:
    # 25 pts: ADR% quality (ideal 5%..10%)
    if 5.0 <= adr_pct <= 10.0:
        adr_pts = 25.0
    elif adr_pct < 5.0:
        adr_pts = max(0.0, (adr_pct / 5.0) * 20.0)
    else:
        adr_pts = max(12.0, 25.0 - (adr_pct - 10.0) * 1.5)

    # 25 pts: Volume explosion (scales up to 4.5x)
    vol_pts = min(1.0, max(0.0, projected_vol_ratio) / 4.5) * 25.0

    # 25 pts: Momentum / RS (15 pts RS + 10 pts 3M return up to +60%)
    rs_val = max(0.0, min(float(rs_rating if rs_rating is not None else 60.0), 99.0))
    mom_pts = (rs_val / 99.0) * 15.0 + min(1.0, max(0.0, ret_3m_pct) / 60.0) * 10.0

    # 15 pts: Stop efficiency (lower Risk / ADR% -> higher score)
    ratio = real_risk_pct / max(adr_pct, 0.5)
    stop_eff_pts = max(0.0, min(1.0, 1.0 - (ratio / 1.05))) * 15.0

    # 10 pts: Setup + Sector leader bonus
    setup_bonus = 6.0 if (setup_type == "EP" and projected_vol_ratio >= 3.5) else (4.0 if setup_type == "EP" else 2.5)
    sec_bonus = _sector_bonus(sector_rank, 4.0)
    extra_pts = min(10.0, setup_bonus + sec_bonus)

    total = round(min(100.0, max(0.0, adr_pts + vol_pts + mom_pts + stop_eff_pts + extra_pts)), 2)
    return total, {
        "adr_pts": round(adr_pts, 2),
        "volume_pts": round(vol_pts, 2),
        "momentum_pts": round(mom_pts, 2),
        "stop_eff_pts": round(stop_eff_pts, 2),
        "setup_sector_pts": round(extra_pts, 2),
    }


def qualify_qullamaggie(
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    fund: Optional[dict[str, Any]],
    news: Optional[dict[str, Any]],
    projected_vol_override: Optional[float],
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    ticker = str(candidate["ticker"]).upper()
    asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
    raw_price = float(candidate.get("price") or 0.0)
    score = float(candidate.get("score") or 0.0)
    tt = candidate.get("trend_template") or {}
    quant = candidate.get("quant") or {}

    if raw_price <= 0 or ohlcv_df is None or len(ohlcv_df) < 55:
        return {"status": "skipped", "ticker": ticker, "reason": "Histórico OHLCV insuficiente para Qullamaggie."}
    if not (candidate.get("liquidity") or {}).get("passed", True):
        return {"status": "skipped", "ticker": ticker, "reason": "Liquidez insuficiente."}

    # Compute fresh ADR% and ATR extension directly via quant_signals.py
    vol_metrics = compute_adr_and_atr_extension(ohlcv_df)
    adr_pct = float(vol_metrics.get("adr_pct_20d") or quant.get("adr_pct_20d") or 0.0)
    atr_ext = vol_metrics.get("atr_extension_sma50")
    min_adr = 4.0 if asset_type == "stock" else 5.0

    if adr_pct < min_adr:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"ADR% insuficiente (< {min_adr:.0f}%: {adr_pct:.2f}%).",
            "price": raw_price,
            "pivot": None,
            "risk_pct": None,
            "score": score,
        }

    closes = ohlcv_df["close"].astype(float)
    opens = ohlcv_df["open"].astype(float)
    highs = ohlcv_df["high"].astype(float)
    lows = ohlcv_df["low"].astype(float)
    vols = ohlcv_df["volume"].astype(float)

    bar_open = float(opens.iloc[-1])
    bar_high = float(highs.iloc[-1])
    bar_low = float(lows.iloc[-1])
    bar_close = float(closes.iloc[-1])
    prev_close = float(closes.iloc[-2]) if len(closes) >= 2 else bar_open
    gap_pct = ((bar_open - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
    day_chg_pct = ((bar_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
    bar_pos = ((bar_close - bar_low) / (bar_high - bar_low)) if bar_high > bar_low else 0.5
    proj_vol_val, _ = _resolve_projected_volume(ticker, asset_type, ohlcv_df, candidate, projected_vol_override)

    # Check prior 60d non-parabolic base for EP
    prior_slice = closes.iloc[max(0, len(closes) - 61) : -1]
    prior_low = float(prior_slice.min()) if len(prior_slice) > 0 else prev_close
    prior_gain_60d = ((prev_close - prior_low) / prior_low * 100.0) if prior_low > 0 else 0.0

    ep_sig = detect_episodic_pivot(ohlcv_df, asset_type=asset_type)
    ep_vol_min = 2.5 if (asset_type == "stock" and _is_first_us_hour_lisbon(now_utc)) else 3.0

    # --- Setup A: Episodic Pivot (EP) ---
    is_ep_move = (gap_pct >= 8.0) or (asset_type == "crypto" and day_chg_pct >= 8.0) or (
        ep_sig.get("detected") and str(ep_sig.get("date")) == str(ohlcv_df["date"].iloc[-1])
    )
    ep_qualified = bool(
        is_ep_move
        and prior_gain_60d <= 120.0
        and proj_vol_val >= ep_vol_min
        and bar_pos >= 0.50
        and bar_close >= bar_open * 0.995
    )

    # --- Setup B: High Tight Flag (HTF) / Momentum Breakout ---
    sma20_s = closes.rolling(20).mean()
    sma50_s = closes.rolling(50).mean()
    sma20 = float(sma20_s.iloc[-1])
    sma20_prev = float(sma20_s.iloc[-6]) if len(sma20_s) >= 26 and pd.notna(sma20_s.iloc[-6]) else sma20
    sma50 = float(sma50_s.iloc[-1])
    sma50_prev = float(sma50_s.iloc[-11]) if len(sma50_s) >= 61 and pd.notna(sma50_s.iloc[-11]) else sma50

    low_3m = float(lows.iloc[-min(len(lows), 65) : -5].min()) if len(lows) > 10 else bar_low
    peak_3m = float(highs.iloc[-min(len(highs), 30) : -1].max()) if len(highs) > 6 else bar_high
    impulse_3m_pct = ((peak_3m - low_3m) / low_3m * 100.0) if low_3m > 0 else 0.0

    htf_sig = detect_high_tight_flag(ohlcv_df, asset_type=asset_type)
    flag_pivot = float(highs.iloc[-min(len(highs), 21) : -1].max())
    dist_flag_pct = ((raw_price - flag_pivot) / flag_pivot * 100.0) if flag_pivot > 0 else -99.0

    vol_sma50 = float(vols.iloc[-50:].mean())
    vol_flag_5d = float(vols.iloc[-6:-1].mean()) if len(vols) >= 7 else vol_sma50
    flag_dryup = vol_flag_5d <= vol_sma50 * 1.15

    htf_structure_ok = bool(
        (htf_sig.get("detected") or impulse_3m_pct >= 30.0)
        and raw_price > sma20
        and raw_price > sma50
        and sma20 >= sma20_prev * 0.995
        and sma50 >= sma50_prev * 0.995
        and flag_dryup
        and 0.0 <= dist_flag_pct <= 3.5
    )

    setup_type = None
    pivot = flag_pivot
    dist_pct = round(dist_flag_pct, 2)

    if ep_qualified:
        setup_type = "EP"
        pivot = bar_open
        dist_pct = round(max(0.0, ((raw_price - bar_open) / max(bar_open, 1e-6)) * 100.0), 2)
    elif htf_structure_ok:
        # ATR Extension Filter above SMA 50 (<= 5.0 ATR)
        if atr_ext is not None and float(atr_ext) > 5.0:
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Extensão ATR acima da SMA 50 excessiva ({float(atr_ext):.2f} ATR > 5.0 ATR).",
                "price": raw_price,
                "pivot": flag_pivot,
                "risk_pct": None,
                "score": score,
            }
        if proj_vol_val < 1.5:
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Volume projetado insuficiente no Breakout HTF ({proj_vol_val:.2f}x < 1.50x média 50d).",
                "price": raw_price,
                "pivot": flag_pivot,
                "risk_pct": None,
                "score": score,
            }
        setup_type = "HTF"
    else:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem gatilho EP nem HTF/Momentum válido."}

    # Authentic Qullamaggie Stop: LOD of entry candle * 0.995
    slip = float(cfg["slippage_fee_pct"]) / 100.0
    effective_entry = round(raw_price * (1.0 + slip), 6)
    real_stop_price = round(bar_low * 0.995, 6)
    if real_stop_price <= 0 or real_stop_price >= effective_entry:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": "Mínimo do dia (LOD) inválido para cálculo de stop Qullamaggie.",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": None,
            "score": score,
        }

    real_risk_pct = round(((effective_entry - real_stop_price) / effective_entry) * 100.0, 2)
    max_stop = float(cfg["max_stop_pct"])
    if real_risk_pct > adr_pct or real_risk_pct > max_stop:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Stop LOD demasiado largo ({real_risk_pct:.2f}% > 1x ADR% [{adr_pct:.2f}%] ou limite máx. {max_stop:.1f}%).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    # Earnings filter (EXEMPT today/yesterday on EP!)
    if asset_type == "stock":
        if fund is None:
            fund, _ = get_fundamentals_and_earnings(ticker, force_refresh=False)
        if fund:
            d_earn = fund.get("days_to_earnings")
            if setup_type == "EP":
                if d_earn is not None and 2 <= int(d_earn) <= 14:
                    return {
                        "status": "rejected",
                        "ticker": ticker,
                        "reason": f"Bloqueio Earnings futuros em {d_earn} dias ({fund.get('next_earnings_date')}).",
                        "price": raw_price,
                        "pivot": pivot,
                        "risk_pct": real_risk_pct,
                        "score": score,
                    }
            elif fund.get("earnings_within_14d"):
                return {
                    "status": "rejected",
                    "ticker": ticker,
                    "reason": f"Bloqueio Anti-Armadilha HTF: Earnings em {d_earn} dias ({fund.get('next_earnings_date')}).",
                    "price": raw_price,
                    "pivot": pivot,
                    "risk_pct": real_risk_pct,
                    "score": score,
                }

    if news is None:
        news = get_asset_news(ticker, company_name=(fund or {}).get("name"), limit=8, force_refresh=False)
    bad_news, avg_sent, neg_cnt, sent = _is_strongly_negative_news(news)
    if bad_news:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Sentimento de notícias fortemente negativo (VADER {avg_sent:+.2f}, {neg_cnt} negativas).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    sector = resolve_asset_sector(ticker, asset_type, fundamentals=fund, candidate=candidate)
    rank_map = crypto_sector_ranks if asset_type == "crypto" else us_sector_ranks
    sector_rank = rank_map.get(sector.lower())
    rs_rating = (tt.get("relative_strength") or {}).get("rs_rating", 70)

    c_63_ago = float(closes.iloc[-min(len(closes), 63)])
    ret_3m_pct = ((bar_close - c_63_ago) / c_63_ago * 100.0) if c_63_ago > 0 else 0.0

    priority_score, breakdown = compute_qullamaggie_priority_score(
        adr_pct=adr_pct,
        projected_vol_ratio=proj_vol_val,
        rs_rating=rs_rating,
        ret_3m_pct=ret_3m_pct,
        real_risk_pct=real_risk_pct,
        setup_type=setup_type,
        sector_rank=sector_rank,
    )

    if setup_type == "EP":
        entry_reason = (
            f"Episodic Pivot (Gap {gap_pct:+.1f}% / Dia {day_chg_pct:+.1f}%) com volume explosivo {proj_vol_val:.2f}x "
            f"e ADR {adr_pct:.1f}%. Stop LOD em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%). Ranking {priority_score:.1f}/100."
        )
    else:
        entry_reason = (
            f"High Tight Flag / Momentum (impulso +{impulse_3m_pct:.0f}%, ADR {adr_pct:.1f}%) a romper {_fmt_px(pivot)} "
            f"com volume {proj_vol_val:.2f}x. Stop LOD em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%). Ranking {priority_score:.1f}/100."
        )

    snapshot = {
        "bot_id": "qullamaggie",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "sector": sector,
        "sector_rank": sector_rank,
        "score": score,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "adr_pct": adr_pct,
        "atr_extension_sma50": atr_ext,
        "lod_stop": real_stop_price,
        "stop_adr_ratio": round(real_risk_pct / max(adr_pct, 0.1), 2),
        "gap_pct": round(gap_pct, 2),
        "day_chg_pct": round(day_chg_pct, 2),
        "impulse_3m_pct": round(impulse_3m_pct, 1),
        "projected_volume_ratio": proj_vol_val,
        "rs_rating": rs_rating,
        "pivot_price": pivot,
        "macro_regime": macro_regime_audit,
        "news_sentiment": sent,
        "top_headlines": [it.get("title") for it in ((news or {}).get("items") or [])[:3]],
        "earnings_next_date": (fund or {}).get("next_earnings_date"),
        "slippage_fee_pct": float(cfg["slippage_fee_pct"]),
    }

    return {
        "status": "qualified",
        "bot_id": "qullamaggie",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "candidate": candidate,
        "score": score,
        "raw_price": raw_price,
        "effective_entry": effective_entry,
        "pivot": pivot,
        "dist_pct": dist_pct,
        "proj_vol_val": proj_vol_val,
        "real_stop_price": real_stop_price,
        "real_risk_pct": real_risk_pct,
        "target_2r_mult": 2.0,
        "sector": sector,
        "sector_rank": sector_rank,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "entry_reason": entry_reason,
        "snapshot": snapshot,
        "macro_regime_audit": macro_regime_audit,
    }


# =====================================================================
# BOT 3: INSTITUCIONAL (WILLIAM O'NEIL / CAN SLIM / GIL MORALES)
# =====================================================================
def compute_institucional_priority_score(
    asset_type: str,
    vol_grade: str,
    ud_ratio: float,
    code_33: bool,
    beats_last_4: int,
    insider_signal: str,
    inst_held_pct: Optional[float],
    trigger_strength: float,
    rs_rating: Optional[float],
    sector_rank: Optional[int],
    real_risk_pct: float,
) -> tuple[float, dict[str, float]]:
    # 25 pts: Volume Rating A/B
    g = (vol_grade or "").upper()
    vol_grade_pts = 25.0 if g.startswith("A") else (18.0 + min(4.0, max(0.0, (ud_ratio - 1.2) * 10.0)))
    vol_grade_pts = min(25.0, vol_grade_pts)

    rs_val = max(0.0, min(float(rs_rating if rs_rating is not None else 60.0), 99.0))

    # 25 pts: Code 33 & Insiders (stocks) OR redistributed for crypto (+15 vol/trigger, +10 RS)
    if asset_type == "crypto":
        extra_vol_pts = min(15.0, (vol_grade_pts / 25.0) * 8.0 + min(1.0, trigger_strength) * 7.0)
        extra_rs_pts = (rs_val / 99.0) * 10.0
        fund_inst_pts = round(extra_vol_pts + extra_rs_pts, 2)
    else:
        c33_pts = 15.0 if code_33 else (8.0 if beats_last_4 >= 3 else (4.0 if beats_last_4 >= 2 else 0.0))
        if insider_signal == "COMPRA_INSIDERS":
            ins_pts = 10.0
        elif inst_held_pct is not None and inst_held_pct >= 50.0:
            ins_pts = 6.0
        else:
            ins_pts = 3.0
        fund_inst_pts = min(25.0, c33_pts + ins_pts)

    # 25 pts: Trigger quality (PP vol margin over max down 10d, or 3WT tightness)
    trig_pts = max(0.0, min(1.0, trigger_strength)) * 25.0

    # 15 pts: RS Rating (10) + Top 3 Sector (5)
    rs_sec_pts = (rs_val / 99.0) * 10.0 + _sector_bonus(sector_rank, 5.0)

    # 10 pts: Stop tightness (<= 7%)
    stop_pts = max(0.0, min(1.0, (7.5 - max(0.5, real_risk_pct)) / 5.5)) * 10.0

    total = round(min(100.0, max(0.0, vol_grade_pts + fund_inst_pts + trig_pts + rs_sec_pts + stop_pts)), 2)
    return total, {
        "volume_rating_pts": round(vol_grade_pts, 2),
        "code33_insiders_pts": round(fund_inst_pts, 2),
        "trigger_pts": round(trig_pts, 2),
        "rs_sector_pts": round(rs_sec_pts, 2),
        "stop_pts": round(stop_pts, 2),
    }


def qualify_institucional(
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    fund: Optional[dict[str, Any]],
    news: Optional[dict[str, Any]],
    projected_vol_override: Optional[float],
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
    institutional_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    ticker = str(candidate["ticker"]).upper()
    asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
    raw_price = float(candidate.get("price") or 0.0)
    score = float(candidate.get("score") or 0.0)
    tt = candidate.get("trend_template") or {}
    vcp = candidate.get("vcp") or {}

    if raw_price <= 0 or ohlcv_df is None or len(ohlcv_df) < 55:
        return {"status": "skipped", "ticker": ticker, "reason": "Histórico OHLCV insuficiente para Institucional."}

    closes = ohlcv_df["close"].astype(float)
    highs = ohlcv_df["high"].astype(float)
    lows = ohlcv_df["low"].astype(float)
    vols = ohlcv_df["volume"].astype(float)

    sma50 = float(closes.rolling(50).mean().iloc[-1])
    sma200_s = closes.rolling(200).mean()
    sma200 = float(sma200_s.iloc[-1]) if len(closes) >= 200 and pd.notna(sma200_s.iloc[-1]) else None
    sma200_prev = float(sma200_s.iloc[-22]) if len(closes) >= 222 and pd.notna(sma200_s.iloc[-22]) else sma200
    sma200_rising = bool(sma200 is not None and sma200_prev is not None and sma200 >= sma200_prev)

    rs_block = tt.get("relative_strength") or {}
    rs_rating = rs_block.get("rs_rating")
    rs_ok = bool(rs_block.get("outperforms_benchmark") or (rs_rating is not None and float(rs_rating) >= 65))

    trend_ok = bool(raw_price > sma50 and (sma200 is None or sma50 > sma200 or sma200_rising) and rs_ok)
    if not trend_ok:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem estrutura construtiva acima da SMA 50 / RS positivo."}

    # Volume Quality Rating A–E (MUST be A or B!)
    vq = compute_volume_quality(ohlcv_df)
    grade = str(vq.get("acc_dist_grade") or "N/D").upper()
    ud_ratio = float(vq.get("up_down_volume_ratio_50d") or 1.0)
    if not (grade.startswith("A") or grade.startswith("B")):
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Volume Rating insuficiente ({grade}) — sem acumulação institucional.",
            "price": raw_price,
            "pivot": vcp.get("pivot_price"),
            "risk_pct": None,
            "score": score,
        }

    proj_vol_ratio, proj_vol_shares = _resolve_projected_volume(ticker, asset_type, ohlcv_df, candidate, projected_vol_override)

    # Compute exact max down-day volume over previous 10 sessions for Pocket Pivot
    prev_slice = ohlcv_df.iloc[-11:-1]
    prev_closes_before = closes.iloc[-12:-1].values
    down_vols = [
        float(prev_slice["volume"].iloc[k])
        for k in range(len(prev_slice))
        if float(prev_slice["close"].iloc[k]) < float(prev_closes_before[k])
    ]
    max_down_vol_10d = max(down_vols) if down_vols else float(vols.iloc[-11:-1].mean())

    ema10 = float(closes.ewm(span=10, adjust=False).mean().iloc[-1])
    bar_low = float(lows.iloc[-1])
    bar_high = float(highs.iloc[-1])
    bar_close = float(closes.iloc[-1])
    prev_close = float(closes.iloc[-2])
    bar_pos = ((bar_close - bar_low) / (bar_high - bar_low)) if bar_high > bar_low else 0.5

    # Check proximity to EMA 10 or SMA 50 (<= +2.5% above support MA, not extended)
    near_ema10 = (bar_low <= ema10 * 1.02) and (raw_price >= ema10 * 0.995) and (raw_price <= ema10 * 1.025)
    near_sma50 = (bar_low <= sma50 * 1.02) and (raw_price >= sma50 * 0.995) and (raw_price <= sma50 * 1.025)
    base_pivot = float(vcp.get("pivot_price") or highs.iloc[-30:-1].max())
    not_extended_pivot = raw_price <= base_pivot * 1.03

    # Also consult detect_pocket_pivot from quant_signals.py
    pp_sig = detect_pocket_pivot(ohlcv_df, stage=2)
    pp_vol_ratio = (proj_vol_shares / max_down_vol_10d) if max_down_vol_10d > 0 else 0.0
    pp_qualified = bool(
        bar_close > prev_close
        and bar_pos >= 0.45
        and (near_ema10 or near_sma50)
        and not_extended_pivot
        and max_down_vol_10d > 0
        and proj_vol_shares > max_down_vol_10d
    )

    # --- Setup B: 3 Weeks Tight (3WT — William O'Neil) ---
    wt3_sig = detect_three_weeks_tight(ohlcv_df, asset_type=asset_type)
    wt3_spread = wt3_sig.get("spread_pct")
    wt3_limit = 1.5 if asset_type == "stock" else 3.0
    wt3_is_tight = bool(wt3_spread is not None and float(wt3_spread) <= wt3_limit)
    wt3_high = float(highs.iloc[-16:-1].max()) if len(highs) >= 17 else float(highs.iloc[:-1].max())
    wt3_low = float(lows.iloc[-16:-1].min()) if len(lows) >= 17 else float(lows.iloc[:-1].min())
    dist_wt3 = ((raw_price - wt3_high) / wt3_high * 100.0) if wt3_high > 0 else -99.0
    wt3_qualified = bool(wt3_is_tight and 0.0 <= dist_wt3 <= 3.0 and proj_vol_ratio >= 1.4)

    setup_type = None
    support_ma = ema10 if near_ema10 else sma50
    pivot = base_pivot
    dist_pct = 0.0
    trigger_strength = 0.0

    slip = float(cfg["slippage_fee_pct"]) / 100.0
    effective_entry = round(raw_price * (1.0 + slip), 6)

    if pp_qualified:
        setup_type = "PP"
        pivot = support_ma
        dist_pct = round(((raw_price - support_ma) / support_ma) * 100.0, 2)
        real_stop_price = round(min(support_ma * 0.992, bar_low * 0.995), 6)
        trigger_strength = min(1.0, max(0.0, (pp_vol_ratio - 1.0) / 1.5))
    elif wt3_qualified:
        setup_type = "3WT"
        pivot = wt3_high
        dist_pct = round(dist_wt3, 2)
        real_stop_price = round(wt3_low * 0.995, 6)
        trigger_strength = min(1.0, max(0.2, 1.0 - (float(wt3_spread) / max(wt3_limit, 0.5))))
    else:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem Pocket Pivot nem 3 Weeks Tight ativo."}

    if real_stop_price <= 0 or real_stop_price >= effective_entry:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": "Suporte técnico Institucional inválido para cálculo de stop.",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": None,
            "score": score,
        }

    real_risk_pct = round(((effective_entry - real_stop_price) / effective_entry) * 100.0, 2)
    max_stop = float(cfg["max_stop_pct"])
    if real_risk_pct > max_stop:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Stop Institucional superior ao limite de {max_stop:.0f}% ({real_risk_pct:.2f}%).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    # Earnings & Institutional/Code 33 check (stocks only)
    inst_data: dict[str, Any] = {}
    if asset_type == "stock":
        if fund is None:
            fund, _ = get_fundamentals_and_earnings(ticker, force_refresh=False)
        if fund and fund.get("earnings_within_14d"):
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Bloqueio Anti-Armadilha: Earnings em {fund.get('days_to_earnings')} dias ({fund.get('next_earnings_date')}).",
                "price": raw_price,
                "pivot": pivot,
                "risk_pct": real_risk_pct,
                "score": score,
            }
        inst_data = institutional_override if institutional_override is not None else fetch_institutional_and_quarterly(ticker, force_refresh=False)
        ins_sig = str(((inst_data or {}).get("insiders") or {}).get("signal") or "NEUTRO")
        sells_6m = int(((inst_data or {}).get("insiders") or {}).get("sells_trans_6m") or 0)
        buys_6m = int(((inst_data or {}).get("insiders") or {}).get("buys_trans_6m") or 0)
        if ins_sig == "VENDA_INSIDERS" and sells_6m >= 5 and buys_6m == 0:
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Bloqueio Institucional: venda massiva de insiders ({sells_6m} vendas / 0 compras em 6M).",
                "price": raw_price,
                "pivot": pivot,
                "risk_pct": real_risk_pct,
                "score": score,
            }

    if news is None:
        news = get_asset_news(ticker, company_name=(fund or {}).get("name"), limit=8, force_refresh=False)
    bad_news, avg_sent, neg_cnt, sent = _is_strongly_negative_news(news)
    if bad_news:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Sentimento de notícias fortemente negativo (VADER {avg_sent:+.2f}, {neg_cnt} negativas).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    sector = resolve_asset_sector(ticker, asset_type, fundamentals=fund, candidate=candidate)
    rank_map = crypto_sector_ranks if asset_type == "crypto" else us_sector_ranks
    sector_rank = rank_map.get(sector.lower())

    code_33 = bool((inst_data or {}).get("code_33_acceleration"))
    beats_4 = int((inst_data or {}).get("beats_last_4") or 0)
    ins_sig = str(((inst_data or {}).get("insiders") or {}).get("signal") or "N/A")
    inst_held = ((inst_data or {}).get("short_interest") or {}).get("institutional_held_pct")

    priority_score, breakdown = compute_institucional_priority_score(
        asset_type=asset_type,
        vol_grade=grade,
        ud_ratio=ud_ratio,
        code_33=code_33,
        beats_last_4=beats_4,
        insider_signal=ins_sig,
        inst_held_pct=inst_held,
        trigger_strength=trigger_strength,
        rs_rating=rs_rating,
        sector_rank=sector_rank,
        real_risk_pct=real_risk_pct,
    )

    if setup_type == "PP":
        entry_reason = (
            f"Pocket Pivot institucional (Vol {pp_vol_ratio:.2f}x maior dia vendedor de 10d, Rating {grade}, Up/Down {ud_ratio:.2f}) "
            f"junto a {_fmt_px(support_ma)}. Stop em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%). Ranking {priority_score:.1f}/100."
        )
    else:
        entry_reason = (
            f"3 Weeks Tight (faixa {wt3_spread:.2f}%, Rating {grade}) a romper {_fmt_px(pivot)} com volume {proj_vol_ratio:.2f}x. "
            f"Stop em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%). Ranking {priority_score:.1f}/100."
        )

    snapshot = {
        "bot_id": "institucional",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "sector": sector,
        "sector_rank": sector_rank,
        "score": score,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "volume_rating": grade,
        "up_down_volume_ratio_50d": ud_ratio,
        "code_33": code_33,
        "beats_last_4": beats_4,
        "insider_signal": ins_sig,
        "institutional_held_pct": inst_held,
        "max_down_vol_10d": round(max_down_vol_10d, 1),
        "pp_vol_ratio": round(pp_vol_ratio, 2),
        "pp_quant_detected": bool(pp_sig.get("detected")),
        "wt3_spread_pct": wt3_spread,
        "projected_volume_ratio": proj_vol_ratio,
        "rs_rating": rs_rating,
        "pivot_price": pivot,
        "macro_regime": macro_regime_audit,
        "news_sentiment": sent,
        "top_headlines": [it.get("title") for it in ((news or {}).get("items") or [])[:3]],
        "earnings_next_date": (fund or {}).get("next_earnings_date"),
        "slippage_fee_pct": float(cfg["slippage_fee_pct"]),
    }

    return {
        "status": "qualified",
        "bot_id": "institucional",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "candidate": candidate,
        "score": score,
        "raw_price": raw_price,
        "effective_entry": effective_entry,
        "pivot": pivot,
        "dist_pct": dist_pct,
        "proj_vol_val": proj_vol_ratio,
        "real_stop_price": real_stop_price,
        "real_risk_pct": real_risk_pct,
        "target_2r_mult": 2.5,
        "sector": sector,
        "sector_rank": sector_rank,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "entry_reason": entry_reason,
        "snapshot": snapshot,
        "macro_regime_audit": macro_regime_audit,
    }


# =====================================================================
# BOT 4: WEINSTEIN STAGE 1->2 & TTM SQUEEZE + AVWAP
# =====================================================================
def _count_prior_squeeze_bars(df: pd.DataFrame) -> tuple[bool, int, float, bool]:
    """
    Counts exact consecutive TTM Squeeze bars (BB 20,2 inside KC 20,1.5) right BEFORE a fire
    on the current or previous bar, plus momentum > 0 and rising.
    """
    if df is None or len(df) < 35:
        return False, 0, 0.0, False

    closes = df["close"].astype(float)
    highs = df["high"].astype(float)
    lows = df["low"].astype(float)

    sma20 = closes.rolling(20).mean()
    std20 = closes.rolling(20).std(ddof=0)
    bb_upper = sma20 + 2.0 * std20
    bb_lower = sma20 - 2.0 * std20

    tr = pd.concat(
        [highs - lows, (highs - closes.shift(1)).abs(), (lows - closes.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr20 = tr.rolling(20).mean()
    kc_upper = sma20 + 1.5 * atr20
    kc_lower = sma20 - 1.5 * atr20

    sq = ((bb_upper < kc_upper) & (bb_lower > kc_lower)).tolist()
    donchian_mid = (highs.rolling(20).max() + lows.rolling(20).min()) / 2.0
    mom = (closes - ((donchian_mid + sma20) / 2.0)).rolling(5).mean()

    mom_now = float(mom.iloc[-1]) if pd.notna(mom.iloc[-1]) else 0.0
    mom_prev = float(mom.iloc[-2]) if pd.notna(mom.iloc[-2]) else 0.0
    mom_rising = bool(mom_now > 0.0 and mom_now >= mom_prev)

    # Check fire on bar -1 (today) or bar -2 (yesterday)
    fired = False
    prior_bars = 0
    for fire_idx in (len(sq) - 1, len(sq) - 2):
        if fire_idx < 5:
            continue
        if not sq[fire_idx] and sq[fire_idx - 1]:
            cnt = 0
            k = fire_idx - 1
            while k >= 0 and sq[k]:
                cnt += 1
                k -= 1
            if cnt >= 4:
                fired = True
                prior_bars = cnt
                break

    return fired, prior_bars, round(mom_now, 4), mom_rising


def compute_weinstein_priority_score(
    setup_type: str,
    squeeze_bars: int,
    squeeze_mom: float,
    mansfield_rs: float,
    mrs_slope: float,
    projected_vol_ratio: float,
    dist_avwap_pct: float,
    real_risk_pct: float,
    sector_rank: Optional[int],
) -> tuple[float, dict[str, float]]:
    # 30 pts: TTM Squeeze quality OR Stage 1->2A breakout strength
    if setup_type == "SQUEEZE_FIRE":
        sq_pts = min(22.0, (squeeze_bars / 10.0) * 22.0) + (8.0 if squeeze_mom > 0 else 0.0)
    else:
        sq_pts = 20.0 + min(10.0, max(0.0, (projected_vol_ratio - 2.0) * 5.0))
    sq_pts = min(30.0, sq_pts)

    # 25 pts: Mansfield RS (> 0 + upward slope)
    mrs_level_pts = min(17.0, max(0.0, mansfield_rs / 18.0) * 17.0)
    mrs_slope_pts = min(8.0, max(0.0, (mrs_slope + 0.5) / 3.0) * 8.0)
    mrs_pts = mrs_level_pts + mrs_slope_pts

    # 20 pts: Projected Volume (scales to 3.5x)
    vol_pts = min(1.0, max(0.0, projected_vol_ratio) / 3.5) * 20.0

    # 15 pts: Proximity to AVWAP (7 pts) + Stop tightness (8 pts)
    avwap_pts = max(0.0, min(1.0, (6.0 - max(0.0, dist_avwap_pct)) / 6.0)) * 7.0
    stop_pts = max(0.0, min(1.0, (7.5 - max(0.5, real_risk_pct)) / 5.5)) * 8.0
    av_stop_pts = avwap_pts + stop_pts

    # 10 pts: Sector Leader Top 3
    sec_pts = _sector_bonus(sector_rank, 10.0)

    total = round(min(100.0, max(0.0, sq_pts + mrs_pts + vol_pts + av_stop_pts + sec_pts)), 2)
    return total, {
        "squeeze_stage_pts": round(sq_pts, 2),
        "mansfield_pts": round(mrs_pts, 2),
        "volume_pts": round(vol_pts, 2),
        "avwap_stop_pts": round(av_stop_pts, 2),
        "sector_pts": round(sec_pts, 2),
    }


def qualify_weinstein_squeeze(
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    benchmark_df: Optional[pd.DataFrame],
    fund: Optional[dict[str, Any]],
    news: Optional[dict[str, Any]],
    projected_vol_override: Optional[float],
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
) -> dict[str, Any]:
    ticker = str(candidate["ticker"]).upper()
    asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
    raw_price = float(candidate.get("price") or 0.0)
    score = float(candidate.get("score") or 0.0)
    quant = candidate.get("quant") or {}

    if raw_price <= 0 or ohlcv_df is None or len(ohlcv_df) < 160:
        return {"status": "skipped", "ticker": ticker, "reason": "Histórico insuficiente (< 160 sessões) para Weinstein."}

    closes = ohlcv_df["close"].astype(float)
    highs = ohlcv_df["high"].astype(float)
    lows = ohlcv_df["low"].astype(float)
    sma150 = float(closes.rolling(150).mean().iloc[-1])

    # 1. Stan Weinstein Stage 1–4 (must be Stage 2 OR Stage 1->2A breakout with price > SMA150 & flat/rising slope)
    w_info = compute_weinstein_stage(ohlcv_df)
    w_stage = int(w_info.get("stage") or 0)
    slope_150 = float(w_info.get("sma150_slope_pct") or 0.0)

    if w_stage in (3, 4):
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Weinstein Stage {w_stage} ({w_info.get('label')}) — proibido comprar em distribuição/queda.",
            "price": raw_price,
            "pivot": None,
            "risk_pct": None,
            "score": score,
        }
    if raw_price <= sma150 or slope_150 < -0.20:
        return {"status": "skipped", "ticker": ticker, "reason": "Preço abaixo da SMA 150 ou SMA 150 descendente."}

    # 2. Mansfield Relative Strength (MRS > 0 and rising/stable vs 5 sessions ago)
    mrs_now = compute_mansfield_rs(ohlcv_df, benchmark_df) if benchmark_df is not None else quant.get("mansfield_rs")
    mrs_5d = compute_mansfield_rs(ohlcv_df.iloc[:-5], benchmark_df) if (benchmark_df is not None and len(ohlcv_df) > 65) else mrs_now
    if mrs_now is None or float(mrs_now) <= 0.0:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Mansfield RS negativo ({mrs_now if mrs_now is not None else 'N/D'}).",
            "price": raw_price,
            "pivot": None,
            "risk_pct": None,
            "score": score,
        }
    mrs_val = float(mrs_now)
    mrs_prev = float(mrs_5d) if mrs_5d is not None else mrs_val
    mrs_slope = round(mrs_val - mrs_prev, 2)
    if mrs_val < mrs_prev - 0.15:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Mansfield RS em deterioração ({mrs_val:+.2f} < há 5d {mrs_prev:+.2f}).",
            "price": raw_price,
            "pivot": None,
            "risk_pct": None,
            "score": score,
        }

    # 3. Anchored VWAP (price MUST be above AVWAP, not excessively stretched)
    av_info = compute_anchored_vwaps(ohlcv_df)
    av_series = av_info.get("swing_low") or av_info.get("ytd") or []
    avwap_val = float(av_series[-1]["value"]) if av_series else None
    if avwap_val is None or raw_price <= avwap_val:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Preço abaixo do Anchored VWAP ({_fmt_px(raw_price)} <= {_fmt_px(avwap_val or 0)}).",
            "price": raw_price,
            "pivot": avwap_val,
            "risk_pct": None,
            "score": score,
        }
    dist_avwap_pct = round(((raw_price - avwap_val) / avwap_val) * 100.0, 2)

    proj_vol_val, _ = _resolve_projected_volume(ticker, asset_type, ohlcv_df, candidate, projected_vol_override)

    # Check Stage 1 base resistance (prior 20..60 sessions excluding today)
    base_res = float(highs.iloc[-min(len(highs), 60) : -1].max())
    dist_res_pct = round(((raw_price - base_res) / base_res) * 100.0, 2) if base_res > 0 else -99.0

    # --- Mode A: TTM Squeeze Fire (>= 4 consecutive bars + positive rising momentum + vol >= 1.4x) ---
    sq_fired, sq_bars_prior, sq_mom, sq_mom_rising = _count_prior_squeeze_bars(ohlcv_df)
    sq_overview = detect_ttm_squeeze(ohlcv_df)
    mode_a_ok = bool(sq_fired and sq_bars_prior >= 4 and sq_mom > 0.0 and sq_mom_rising and proj_vol_val >= 1.4)

    # --- Mode B: Classic Weinstein Stage 1 -> Stage 2 Breakout (vol >= 2.0x) ---
    mode_b_ok = bool(0.0 <= dist_res_pct <= 3.5 and proj_vol_val >= 2.0 and slope_150 >= -0.15)

    # Extension check: <= +6% above AVWAP OR <= +3.5% above breakout pivot
    if not (dist_avwap_pct <= 6.0 or (0.0 <= dist_res_pct <= 3.5)):
        if mode_a_ok or mode_b_ok:
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Preço demasiado esticado acima do AVWAP (+{dist_avwap_pct:.1f}% > +6%).",
                "price": raw_price,
                "pivot": base_res,
                "risk_pct": None,
                "score": score,
            }
        return {"status": "skipped", "ticker": ticker, "reason": "Fora da zona de entrada AVWAP/Weinstein."}

    if mode_a_ok:
        setup_type = "SQUEEZE_FIRE"
        pivot = float(highs.iloc[-min(len(highs), 10) : -1].max())
        dist_pct = round(max(0.0, ((raw_price - pivot) / max(pivot, 1e-6)) * 100.0), 2)
    elif mode_b_ok:
        setup_type = "STAGE_1_2"
        pivot = base_res
        dist_pct = dist_res_pct
    else:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem TTM Squeeze Fire (≥4 barras) nem Breakout Weinstein (≥2x vol)."}

    # Structural Stop: cleanest support between AVWAP * 0.995 and recent Squeeze/Stage 1 swing low * 0.995
    slip = float(cfg["slippage_fee_pct"]) / 100.0
    effective_entry = round(raw_price * (1.0 + slip), 6)
    swing_low = float(lows.iloc[-min(len(lows), 12):].min())
    cands_stop = [s * 0.995 for s in (avwap_val, swing_low) if 0 < s * 0.995 < effective_entry]
    if not cands_stop:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": "Suporte estrutural AVWAP/Swing inválido para cálculo de stop.",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": None,
            "score": score,
        }
    # Prefer the cleaner (tighter) valid structural support below entry
    real_stop_price = round(max(cands_stop), 6)
    real_risk_pct = round(((effective_entry - real_stop_price) / effective_entry) * 100.0, 2)
    max_stop = float(cfg["max_stop_pct"])
    if real_risk_pct > max_stop:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Stop estrutural AVWAP/Swing demasiado largo ({real_risk_pct:.2f}% > {max_stop:.0f}%).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    # Earnings & News filters
    if asset_type == "stock":
        if fund is None:
            fund, _ = get_fundamentals_and_earnings(ticker, force_refresh=False)
        if fund and fund.get("earnings_within_14d"):
            return {
                "status": "rejected",
                "ticker": ticker,
                "reason": f"Bloqueio Anti-Armadilha: Earnings em {fund.get('days_to_earnings')} dias ({fund.get('next_earnings_date')}).",
                "price": raw_price,
                "pivot": pivot,
                "risk_pct": real_risk_pct,
                "score": score,
            }

    if news is None:
        news = get_asset_news(ticker, company_name=(fund or {}).get("name"), limit=8, force_refresh=False)
    bad_news, avg_sent, neg_cnt, sent = _is_strongly_negative_news(news)
    if bad_news:
        return {
            "status": "rejected",
            "ticker": ticker,
            "reason": f"Sentimento de notícias fortemente negativo (VADER {avg_sent:+.2f}, {neg_cnt} negativas).",
            "price": raw_price,
            "pivot": pivot,
            "risk_pct": real_risk_pct,
            "score": score,
        }

    sector = resolve_asset_sector(ticker, asset_type, fundamentals=fund, candidate=candidate)
    rank_map = crypto_sector_ranks if asset_type == "crypto" else us_sector_ranks
    sector_rank = rank_map.get(sector.lower())

    priority_score, breakdown = compute_weinstein_priority_score(
        setup_type=setup_type,
        squeeze_bars=sq_bars_prior,
        squeeze_mom=sq_mom,
        mansfield_rs=mrs_val,
        mrs_slope=mrs_slope,
        projected_vol_ratio=proj_vol_val,
        dist_avwap_pct=dist_avwap_pct,
        real_risk_pct=real_risk_pct,
        sector_rank=sector_rank,
    )

    if setup_type == "SQUEEZE_FIRE":
        entry_reason = (
            f"TTM Squeeze Fire após {sq_bars_prior} barras em compressão (Stage {w_stage}, MRS {mrs_val:+.2f}, "
            f"acima AVWAP {_fmt_px(avwap_val)}) com volume {proj_vol_val:.2f}x. Stop em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%)."
        )
    else:
        entry_reason = (
            f"Rompimento Weinstein Stage 1→2 acima de {_fmt_px(pivot)} (MRS {mrs_val:+.2f}, acima AVWAP {_fmt_px(avwap_val)}) "
            f"com volume {proj_vol_val:.2f}x. Stop em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%)."
        )

    snapshot = {
        "bot_id": "weinstein_squeeze",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "sector": sector,
        "sector_rank": sector_rank,
        "score": score,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "weinstein_stage": w_stage,
        "sma150_slope_pct": slope_150,
        "squeeze_bars": sq_bars_prior,
        "squeeze_momentum": sq_mom,
        "squeeze_state": sq_overview.get("state"),
        "mansfield_rs": mrs_val,
        "mansfield_rs_5d_ago": mrs_prev,
        "avwap": round(avwap_val, 4),
        "dist_avwap_pct": dist_avwap_pct,
        "projected_volume_ratio": proj_vol_val,
        "pivot_price": pivot,
        "macro_regime": macro_regime_audit,
        "news_sentiment": sent,
        "top_headlines": [it.get("title") for it in ((news or {}).get("items") or [])[:3]],
        "earnings_next_date": (fund or {}).get("next_earnings_date"),
        "slippage_fee_pct": float(cfg["slippage_fee_pct"]),
    }

    return {
        "status": "qualified",
        "bot_id": "weinstein_squeeze",
        "setup_type": setup_type,
        "ticker": ticker,
        "asset_type": asset_type,
        "candidate": candidate,
        "score": score,
        "raw_price": raw_price,
        "effective_entry": effective_entry,
        "pivot": pivot,
        "dist_pct": dist_pct,
        "proj_vol_val": proj_vol_val,
        "real_stop_price": real_stop_price,
        "real_risk_pct": real_risk_pct,
        "target_2r_mult": 2.0,
        "sector": sector,
        "sector_rank": sector_rank,
        "priority_score": priority_score,
        "priority_breakdown": breakdown,
        "entry_reason": entry_reason,
        "snapshot": snapshot,
        "macro_regime_audit": macro_regime_audit,
    }


def qualify_for_bot(
    bot_id: str,
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    benchmark_df: Optional[pd.DataFrame],
    fund: Optional[dict[str, Any]],
    news: Optional[dict[str, Any]],
    projected_vol_override: Optional[float],
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
    now_utc: Optional[datetime] = None,
    institutional_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    bid = validate_bot_id(bot_id)
    if bid == "minervini":
        return qualify_minervini(
            candidate, cfg, ohlcv_df, fund, news, projected_vol_override,
            us_sector_ranks, crypto_sector_ranks, macro_regime_audit,
        )
    if bid == "qullamaggie":
        return qualify_qullamaggie(
            candidate, cfg, ohlcv_df, fund, news, projected_vol_override,
            us_sector_ranks, crypto_sector_ranks, macro_regime_audit, now_utc,
        )
    if bid == "institucional":
        return qualify_institucional(
            candidate, cfg, ohlcv_df, fund, news, projected_vol_override,
            us_sector_ranks, crypto_sector_ranks, macro_regime_audit, institutional_override,
        )
    return qualify_weinstein_squeeze(
        candidate, cfg, ohlcv_df, benchmark_df, fund, news, projected_vol_override,
        us_sector_ranks, crypto_sector_ranks, macro_regime_audit,
    )


def qualify_candidate_for_bot(
    bot_id: str,
    candidate: dict[str, Any],
    cfg: dict[str, Any],
    ohlcv_df: Optional[pd.DataFrame],
    benchmark_df: Optional[pd.DataFrame],
    projected_vol_val: float,
    get_fundamentals_fn,
    get_news_fn,
    get_institutional_fn,
    us_sector_ranks: dict[str, int],
    crypto_sector_ranks: dict[str, int],
    macro_regime_audit: str = "",
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Adapter bridging `bot_trader.py`'s lazy shared per-cycle caches (`get_fundamentals_fn`,
    `get_news_fn`, `get_institutional_fn`) to the 4 pure strategy qualifiers in `bot_strategies.py`.
    Fetches external fundamentals/news/institutional data lazily ONLY for candidates that pass
    the fast price/volume/technical gates first!
    """
    bid = validate_bot_id(bot_id)
    ticker = str(candidate["ticker"]).upper()
    asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")

    # Fast pre-checks before any external fundamentals/news/institutional calls
    raw_price = float(candidate.get("price") or 0.0)
    if raw_price <= 0:
        return {"status": "skipped", "ticker": ticker, "reason": "Sem preço válido."}

    fund = None
    news = None
    inst = None

    if bid == "minervini":
        vcp = candidate.get("vcp") or {}
        tt = candidate.get("trend_template") or {}
        score = float(candidate.get("score") or 0.0)
        pivot = float(vcp.get("pivot_price") or (candidate.get("trade_plan") or {}).get("entry_pivot") or 0.0)
        dist = round(((raw_price - pivot) / pivot) * 100.0, 2) if pivot > 0 else -99.0
        # Only call fundamentals/news if technicals & stop could plausibly qualify
        if (
            tt.get("passed")
            and score >= float(cfg["min_vcp_score"])
            and (vcp.get("detected") or vcp.get("breakout_signal") or int(vcp.get("contraction_count") or 0) >= 2)
            and 0.0 <= dist <= 3.0
            and projected_vol_val >= 1.5
        ):
            if asset_type == "stock":
                fund = get_fundamentals_fn(ticker)
            news = get_news_fn(ticker, (fund or {}).get("name"))
    else:
        # For Qullamaggie / Institucional / Weinstein: resolve lazily via shared cycle caches
        if asset_type == "stock":
            fund = get_fundamentals_fn(ticker)
            if bid == "institucional":
                inst = get_institutional_fn(ticker)
        news = get_news_fn(ticker, (fund or {}).get("name"))

    res = qualify_for_bot(
        bot_id=bid,
        candidate=candidate,
        cfg=cfg,
        ohlcv_df=ohlcv_df,
        benchmark_df=benchmark_df,
        fund=fund,
        news=news,
        projected_vol_override=projected_vol_val,
        us_sector_ranks=us_sector_ranks,
        crypto_sector_ranks=crypto_sector_ranks,
        macro_regime_audit=macro_regime_audit,
        now_utc=now_utc,
        institutional_override=inst,
    )

    if res.get("status") == "qualified":
        res.setdefault("target_r_multiple", float(res.get("target_2r_mult") or 2.0))
        res.setdefault("macro_regime", res.get("macro_regime_audit") or macro_regime_audit)
    return res
