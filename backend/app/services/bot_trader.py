import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from app.config import CRYPTO_SECTORS
from app.database import Database, db as default_db
from app.services.cloud_backup import cloud_backup_service
from app.services.macro_rotation import compute_macro_and_rotation
from app.services.market_data import (
    get_batch_ohlcv,
    get_eurusd_rate,
    get_fundamentals_and_earnings,
    get_ohlcv,
    is_crypto_ticker,
)
from app.services.news_sentiment import get_asset_news
from app.services.notifications import NotificationService, notification_service as default_notifier
from app.services.scanner_service import run_sepa_vcp_scan, run_us_discovery_scan
from app.services.trader_edge import compute_dcr_and_volume_runrate

logger = logging.getLogger(__name__)

LISBON_TZ = ZoneInfo("Europe/Lisbon")
EU_SUFFIXES = (".LS", ".DE", ".PA", ".AS", ".MC", ".MI", ".L", ".SW", ".ST")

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


def normalize_macro_regime(macro_light: Optional[dict[str, Any]] = None, raw_regime: Optional[str] = None) -> str:
    """Normalizes macro environment strictly to 'VERDE', 'AMARELO', or 'VERMELHO' for historical comparison."""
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
    return "AMARELO"


def resolve_asset_sector(
    ticker: str,
    asset_type: str,
    fundamentals: Optional[dict[str, Any]] = None,
    candidate: Optional[dict[str, Any]] = None,
) -> str:
    """Resolves a clean Portuguese sector name for diversification and sector-rotation ranking."""
    tk = (ticker or "").upper()
    cand_sec = (candidate or {}).get("sector")
    fund_sec = (fundamentals or {}).get("sector")
    raw = str(cand_sec or fund_sec or "").strip()

    if asset_type == "crypto":
        if raw:
            return raw
        return CRYPTO_TICKER_TO_SECTOR.get(tk, "Cripto Geral")

    if raw:
        mapped = YF_SECTOR_TO_PT.get(raw.lower())
        return mapped or raw
    return "Outro"


def extract_sector_rankings(macro_overview: Optional[dict[str, Any]]) -> tuple[dict[str, int], dict[str, int]]:
    """Extracts 1-based sector ranks from Module 1 (us_rotation & crypto_rotation)."""
    us_ranks: dict[str, int] = {}
    crypto_ranks: dict[str, int] = {}
    if not isinstance(macro_overview, dict):
        return us_ranks, crypto_ranks

    us_secs = ((macro_overview.get("us_rotation") or {}).get("sectors") or [])
    for idx, item in enumerate(us_secs, start=1):
        name = str(item.get("name") or "").strip()
        if name:
            us_ranks[name.lower()] = idx
        etf = str(item.get("ticker") or "").strip()
        if etf:
            us_ranks[etf.lower()] = idx

    cr_secs = ((macro_overview.get("crypto_rotation") or {}).get("sectors") or [])
    for idx, item in enumerate(cr_secs, start=1):
        name = str(item.get("name") or "").strip()
        if name:
            crypto_ranks[name.lower()] = idx
        sec_id = str(item.get("id") or "").strip()
        if sec_id:
            crypto_ranks[sec_id.lower()] = idx

    return us_ranks, crypto_ranks


def compute_priority_score(
    rs_rating: Optional[float],
    rs_new_high: bool,
    real_risk_pct: float,
    projected_vol_ratio: float,
    sector_rank: Optional[int],
    dist_to_pivot_pct: float,
) -> tuple[float, dict[str, float]]:
    """
    Weighted Priority Score (0-100) for ranking all qualified VCP breakout candidates:
    - 35% Força Relativa (RS Rating + bónus RS New High)
    - 25% Aperto do Risco Técnico (menor % até ao stop = maior pontuação)
    - 20% Força do Volume no Breakout (rácio volume projetado / média 50d)
    - 15% Rotação Setorial (bónus se pertencer ao Top 3 setores líderes do Módulo 1)
    -  5% Proximidade ao Pivô (mais perto de 0% acima do pivô = melhor)
    """
    rs_val = max(0.0, min(float(rs_rating if rs_rating is not None else 50.0), 99.0))
    rs_pts = (rs_val / 99.0) * 30.0 + (5.0 if rs_new_high else 0.0)

    risk_clamped = max(0.5, min(float(real_risk_pct), 7.5))
    risk_pts = max(0.0, min(1.0, (7.5 - risk_clamped) / 5.5)) * 25.0

    vol_clamped = max(0.0, float(projected_vol_ratio or 0.0))
    vol_pts = min(1.0, vol_clamped / 3.5) * 20.0

    if sector_rank == 1:
        sector_pts = 15.0
    elif sector_rank == 2:
        sector_pts = 13.5
    elif sector_rank == 3:
        sector_pts = 12.0
    elif sector_rank is not None and sector_rank <= 5:
        sector_pts = 5.0
    else:
        sector_pts = 0.0

    dist_clamped = max(0.0, min(float(dist_to_pivot_pct), 3.0))
    pivot_pts = ((3.0 - dist_clamped) / 3.0) * 5.0

    total = round(min(100.0, max(0.0, rs_pts + risk_pts + vol_pts + sector_pts + pivot_pts)), 2)
    breakdown = {
        "rs_pts": round(rs_pts, 2),
        "risk_pts": round(risk_pts, 2),
        "volume_pts": round(vol_pts, 2),
        "sector_pts": round(sector_pts, 2),
        "pivot_pts": round(pivot_pts, 2),
    }
    return total, breakdown


def is_us_stock_market_hours_lisbon(now_utc: Optional[datetime] = None) -> bool:
    """Returns True Mon–Fri between 14:30 and 21:00 Europe/Lisbon time."""
    now = now_utc or datetime.now(timezone.utc)
    pt = now.astimezone(LISBON_TZ)
    if pt.weekday() >= 5:
        return False
    mins = pt.hour * 60 + pt.minute
    return (14 * 60 + 30) <= mins <= (21 * 60)


def is_us_post_close_window_lisbon(now_utc: Optional[datetime] = None) -> bool:
    """Returns True Mon–Fri between 21:00 and 21:25 Europe/Lisbon time (for completed daily close trailing check)."""
    now = now_utc or datetime.now(timezone.utc)
    pt = now.astimezone(LISBON_TZ)
    if pt.weekday() >= 5:
        return False
    mins = pt.hour * 60 + pt.minute
    return (21 * 60) <= mins <= (21 * 60 + 25)


def _format_duration_pt(hours: float) -> str:
    if hours < 1.0:
        return f"{max(1, int(round(hours * 60)))} min"
    if hours < 24.0:
        return f"{hours:.1f}h"
    days = int(hours // 24)
    rem_h = int(round(hours % 24))
    return f"{days}d {rem_h}h" if rem_h > 0 else f"{days}d"


def _fmt_px(val: float) -> str:
    if val >= 100:
        return f"{val:.2f}"
    if val >= 1:
        return f"{val:.4f}"
    return f"{val:.6f}"


class AutonomousBotTraderService:
    """
    Autonomous Paper Trading Bot (Minervini SEPA/VCP):
    - Shared 500€ virtual portfolio across US/EU Stocks (fractional) & Crypto
    - Max 7 simultaneous open positions
    - Macro Traffic Light dynamic sizing: GREEN = 1/7 (~14.2%), YELLOW = 1/4 of normal (~3.5%), RED = 0 (no new buys)
    - Real technical stop (<= 7%, ideal <= 6%) from last valid VCP contraction; rejects wider bases transparently
    - Anti-trap filters: Earnings < 14d, Strongly Negative news sentiment, 5-day post-stop cooldown
    - Minervini active exits: Initial Technical Stop (with real Gap execution), 50% Partial at 2R + Breakeven,
      and Daily Close Trailing Stop below EMA 10 or SMA 20 for the 2nd half
    - Realistic 0.15% slippage + fees on every buy and every sell
    - Detailed Telegram alerts on trade open, 2R partial, and full close
    """

    def __init__(
        self,
        database: Database = default_db,
        notifier: Optional[NotificationService] = None,
    ):
        self.db = database
        self.notifier = notifier or (default_notifier if database is default_db else NotificationService(database))

    # ------------------------------------------------------------------
    # Config & Portfolio State Helpers
    # ------------------------------------------------------------------
    def get_config(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM bot_config WHERE id = 1").fetchone()
            if not row:
                now = time.time()
                conn.execute(
                    """
                    INSERT INTO bot_config (
                        id, enabled, initial_capital_eur, cash_eur, max_positions, max_stop_pct,
                        slippage_fee_pct, trailing_ma_mode, cooldown_days, min_vcp_score, updated_at
                    ) VALUES (1, 0, 500.0, 500.0, 7, 7.0, 0.15, 'EMA10', 5, 65.0, ?)
                    """,
                    (now,),
                )
                row = conn.execute("SELECT * FROM bot_config WHERE id = 1").fetchone()
            return dict(row)

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "enabled",
            "slippage_fee_pct",
            "trailing_ma_mode",
            "max_stop_pct",
            "cooldown_days",
            "min_vcp_score",
            "max_positions",
            "allow_red_macro_test_mode",
            "max_positions_per_sector",
            "max_crypto_positions",
        }
        clean: dict[str, Any] = {}
        for k, v in updates.items():
            if k not in allowed or v is None:
                continue
            if k in ("enabled", "allow_red_macro_test_mode"):
                clean[k] = 1 if bool(v) else 0
            elif k == "trailing_ma_mode":
                mode = str(v).upper()
                if mode not in ("EMA10", "SMA20"):
                    raise ValueError("Modo de trailing inválido (usa EMA10 ou SMA20).")
                clean[k] = mode
            elif k == "slippage_fee_pct":
                clean[k] = round(min(max(float(v), 0.0), 2.0), 4)
            elif k == "max_stop_pct":
                clean[k] = round(min(max(float(v), 2.0), 7.0), 2)
            elif k == "cooldown_days":
                clean[k] = max(0, min(int(v), 30))
            elif k == "min_vcp_score":
                clean[k] = round(min(max(float(v), 40.0), 95.0), 1)
            elif k == "max_positions":
                clean[k] = max(1, min(int(v), 15))
            elif k == "max_positions_per_sector":
                clean[k] = max(1, min(int(v), 7))
            elif k == "max_crypto_positions":
                clean[k] = max(1, min(int(v), 7))

        if clean:
            clean["updated_at"] = time.time()
            sets = ", ".join(f"{k} = ?" for k in clean)
            vals = list(clean.values())
            with self.db.connect() as conn:
                conn.execute(f"UPDATE bot_config SET {sets} WHERE id = 1", vals)
                if "enabled" in clean:
                    state_txt = "LIGADO (Autónomo)" if clean["enabled"] else "PAUSADO"
                    self._insert_log(
                        conn,
                        ticker="SYSTEM",
                        asset_type="stock",
                        decision="SYSTEM",
                        reason=f"Estado do Bot alterado para {state_txt}.",
                    )
            if self.db is default_db:
                cloud_backup_service.schedule_sync("bot_config")
        return self.get_config()

    def reset_portfolio(self, initial_capital_eur: float = 500.0) -> dict[str, Any]:
        cap = round(max(float(initial_capital_eur), 50.0), 2)
        now = time.time()
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM bot_positions")
            conn.execute("DELETE FROM bot_trades_history")
            conn.execute("DELETE FROM bot_equity_history")
            conn.execute("DELETE FROM bot_decision_log")
            conn.execute(
                """
                UPDATE bot_config
                SET initial_capital_eur = ?, cash_eur = ?, last_cycle_at = NULL,
                    last_stock_cycle_at = NULL, last_crypto_cycle_at = NULL,
                    last_monitor_at = NULL, updated_at = ?
                WHERE id = 1
                """,
                (cap, cap, now),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO bot_equity_history
                (date, equity_eur, cash_eur, invested_eur, open_positions, cumulative_pnl_eur, updated_at)
                VALUES (?, ?, ?, 0.0, 0, 0.0, ?)
                """,
                (today_str, cap, cap, now),
            )
            self._insert_log(
                conn,
                ticker="SYSTEM",
                asset_type="stock",
                decision="SYSTEM",
                reason=f"Carteira reiniciada com {cap:.2f}€ de capital fictício.",
            )
        if self.db is default_db:
            cloud_backup_service.schedule_sync("bot_reset")
        return self.get_dashboard()

    def _insert_log(
        self,
        conn,
        ticker: str,
        asset_type: str,
        decision: str,
        reason: str,
        macro_regime: str = "",
        price: Optional[float] = None,
        pivot_price: Optional[float] = None,
        technical_stop_pct: Optional[float] = None,
        vcp_score: Optional[float] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO bot_decision_log (
                ticker, asset_type, decision, reason, macro_regime,
                price, pivot_price, technical_stop_pct, vcp_score, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticker,
                asset_type,
                decision,
                reason,
                macro_regime,
                price,
                pivot_price,
                technical_stop_pct,
                vcp_score,
                json.dumps(details or {}, default=str),
                time.time(),
            ),
        )

    def _log_rejection_dedup(
        self,
        ticker: str,
        asset_type: str,
        reason: str,
        macro_regime: str = "",
        price: Optional[float] = None,
        pivot_price: Optional[float] = None,
        technical_stop_pct: Optional[float] = None,
        vcp_score: Optional[float] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        """Records rejected opportunity while avoiding identical spam within 45 minutes."""
        now = time.time()
        with self.db.connect() as conn:
            recent = conn.execute(
                """
                SELECT id FROM bot_decision_log
                WHERE ticker = ? AND decision = 'REJECTED' AND reason = ? AND created_at >= ?
                LIMIT 1
                """,
                (ticker, reason, now - 2700),
            ).fetchone()
            if recent:
                return
            self._insert_log(
                conn,
                ticker=ticker,
                asset_type=asset_type,
                decision="REJECTED",
                reason=reason,
                macro_regime=macro_regime,
                price=price,
                pivot_price=pivot_price,
                technical_stop_pct=technical_stop_pct,
                vcp_score=vcp_score,
                details=details,
            )

    def _compute_equity_snapshot(self, conn) -> tuple[float, float, float, int]:
        cfg = dict(conn.execute("SELECT * FROM bot_config WHERE id = 1").fetchone())
        cash = float(cfg["cash_eur"])
        open_rows = conn.execute("SELECT * FROM bot_positions").fetchall()
        invested = 0.0
        for r in open_rows:
            fx = max(float(r["fx_rate_eurusd"] or 1.0), 0.1)
            invested += (float(r["quantity"]) * float(r["current_price"])) / fx
        equity = round(cash + invested, 2)
        return equity, round(cash, 2), round(invested, 2), len(open_rows)

    def _record_daily_equity(self, conn) -> float:
        cfg = dict(conn.execute("SELECT * FROM bot_config WHERE id = 1").fetchone())
        equity, cash, invested, open_cnt = self._compute_equity_snapshot(conn)
        cum_pnl = round(equity - float(cfg["initial_capital_eur"]), 2)
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        conn.execute(
            """
            INSERT INTO bot_equity_history
            (date, equity_eur, cash_eur, invested_eur, open_positions, cumulative_pnl_eur, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                equity_eur = excluded.equity_eur,
                cash_eur = excluded.cash_eur,
                invested_eur = excluded.invested_eur,
                open_positions = excluded.open_positions,
                cumulative_pnl_eur = excluded.cumulative_pnl_eur,
                updated_at = excluded.updated_at
            """,
            (today_str, equity, cash, invested, open_cnt, cum_pnl, time.time()),
        )
        return equity

    def _is_in_cooldown(self, conn, ticker: str, cooldown_days: int) -> tuple[bool, float]:
        if cooldown_days <= 0:
            return False, 0.0
        cutoff = time.time() - (cooldown_days * 86400.0)
        row = conn.execute(
            """
            SELECT closed_at FROM bot_trades_history
            WHERE ticker = ? AND exit_type IN ('STOP_LOSS', 'STOP_LOSS_GAP') AND closed_at >= ?
            ORDER BY closed_at DESC LIMIT 1
            """,
            (ticker, cutoff),
        ).fetchone()
        if not row:
            return False, 0.0
        rem_days = max(0.1, ((float(row["closed_at"]) + cooldown_days * 86400.0) - time.time()) / 86400.0)
        return True, round(rem_days, 1)

    # ------------------------------------------------------------------
    # Sizing, Qualification, Priority Ranking & Diversification Engine
    # ------------------------------------------------------------------
    def _allocation_for_position(
        self,
        equity_eur: float,
        cash_eur: float,
        max_positions: int,
    ) -> float:
        """Fixed 1/N allocation (~14.2% for 7 positions), completely independent of macro traffic light."""
        base_slot = equity_eur / max(max_positions, 1)
        return round(min(base_slot, cash_eur), 2)

    def _qualify_candidate(
        self,
        candidate: dict[str, Any],
        macro_light: dict[str, Any],
        cfg: dict[str, Any],
        ohlcv_df: Optional[pd.DataFrame] = None,
        fundamentals_override: Optional[dict[str, Any]] = None,
        news_override: Optional[dict[str, Any]] = None,
        projected_vol_override: Optional[float] = None,
        us_sector_ranks: Optional[dict[str, int]] = None,
        crypto_sector_ranks: Optional[dict[str, int]] = None,
    ) -> dict[str, Any]:
        """
        Phase 1 of execution: evaluates ALL technical, risk & anti-trap filters for a candidate
        WITHOUT checking slot/sector limits yet, and computes its Priority Score (0-100).
        """
        ticker = str(candidate["ticker"]).upper()
        asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
        macro_regime = ""
        vcp = candidate.get("vcp") or {}
        tt = candidate.get("trend_template") or {}
        plan = candidate.get("trade_plan") or {}
        score = float(candidate.get("score") or 0.0)
        raw_price = float(candidate.get("price") or 0.0)
        pivot = float(vcp.get("pivot_price") or plan.get("entry_pivot") or 0.0)

        if raw_price <= 0 or pivot <= 0:
            return {"status": "skipped", "ticker": ticker, "reason": "Sem preço ou pivô válido."}

        # 0. Check already open & 5-day post-stop cooldown
        with self.db.connect() as conn:
            exists = conn.execute("SELECT id FROM bot_positions WHERE ticker = ?", (ticker,)).fetchone()
            if exists:
                return {"status": "skipped", "ticker": ticker, "reason": "Já existe posição aberta."}

            in_cd, rem_days = self._is_in_cooldown(conn, ticker, int(cfg["cooldown_days"]))
            if in_cd:
                reason = f"Cooldown ativo: Stop-Loss recente neste ativo (faltam {rem_days}d de {cfg['cooldown_days']}d)."
                self._insert_log(conn, ticker, asset_type, "REJECTED", reason, macro_regime, raw_price, pivot, plan.get("technical_stop_pct"), score)
                return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 1. Trend Template & VCP Quality
        if not tt.get("passed"):
            return {"status": "skipped", "ticker": ticker, "reason": f"Fora de Stage 2 ({tt.get('passed_count', 0)}/8)."}

        if score < float(cfg["min_vcp_score"]):
            return {"status": "skipped", "ticker": ticker, "reason": f"Score SEPA/VCP ({score}) abaixo do mínimo ({cfg['min_vcp_score']})."}

        if not (vcp.get("detected") or vcp.get("breakout_signal") or int(vcp.get("contraction_count") or 0) >= 2):
            return {"status": "skipped", "ticker": ticker, "reason": "Sem estrutura VCP válida."}

        # 3. Breakout Trigger: price >= pivot AND not > 3% extended above pivot
        dist_pct = round(((raw_price - pivot) / pivot) * 100.0, 2)
        if dist_pct < 0.0:
            return {"status": "skipped", "ticker": ticker, "reason": f"Ainda abaixo do pivô VCP ({dist_pct:+.2f}%)."}
        if dist_pct > 3.0:
            reason = f"Preço demasiado esticado (+{dist_pct:.2f}% acima do pivô VCP; limite máximo +3%)."
            self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, plan.get("technical_stop_pct"), score)
            return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 4. Volume Trigger: projected volume >= 1.5x 50-day average
        proj_vol = projected_vol_override
        if proj_vol is None:
            if ohlcv_df is not None and not ohlcv_df.empty:
                dcr_info = compute_dcr_and_volume_runrate(ohlcv_df, ticker=ticker, asset_type=asset_type)
                proj_vol = dcr_info.get("projected_volume_ratio")
            if proj_vol is None:
                proj_vol = vcp.get("breakout_volume_ratio")
        proj_vol_val = float(proj_vol or 0.0)
        if proj_vol_val < 1.5:
            reason = f"Volume projetado insuficiente ({proj_vol_val:.2f}x < 1.50x média 50d)."
            self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, plan.get("technical_stop_pct"), score)
            return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 5. Real Technical Stop Rigidity Filter (<= 7%, never blind percentage!)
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
            reason = "Suporte técnico da última contração inválido para cálculo de stop."
            self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, None, score)
            return {"status": "rejected", "ticker": ticker, "reason": reason}

        real_risk_pct = round(((effective_entry - real_stop_price) / effective_entry) * 100.0, 2)
        if real_risk_pct > float(cfg["max_stop_pct"]):
            reason = f"Base demasiado larga / Risco técnico superior a {cfg['max_stop_pct']:.0f}% ({real_risk_pct:.2f}%)."
            self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, real_risk_pct, score)
            return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 6. Anti-Trap Filter: Earnings within 14 days (stocks only)
        fund = fundamentals_override
        if asset_type == "stock":
            if fund is None:
                fund, _ = get_fundamentals_and_earnings(ticker, force_refresh=False)
            if fund and fund.get("earnings_within_14d"):
                reason = f"Bloqueio Anti-Armadilha: Earnings em {fund.get('days_to_earnings')} dias ({fund.get('next_earnings_date')})."
                self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, real_risk_pct, score)
                return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 7. Anti-Trap Filter: Strongly Negative News Sentiment
        news = news_override
        if news is None:
            news = get_asset_news(ticker, company_name=(fund or {}).get("name"), limit=8, force_refresh=False)
        sent = (news or {}).get("sentiment_summary") or {}
        avg_sent = float(sent.get("average_score") or 0.0)
        neg_cnt = int(sent.get("negative") or 0)
        strongly_negative = (avg_sent <= -0.25) or (sent.get("overall") == "Negativo" and neg_cnt >= 2 and avg_sent <= -0.18)
        if strongly_negative:
            reason = f"Sentimento de notícias fortemente negativo (VADER {avg_sent:+.2f}, {neg_cnt} negativas)."
            self._log_rejection_dedup(ticker, asset_type, reason, macro_regime, raw_price, pivot, real_risk_pct, score)
            return {"status": "rejected", "ticker": ticker, "reason": reason}

        # 8. Sector Resolution + Priority Score (0-100)
        sector = resolve_asset_sector(ticker, asset_type, fundamentals=fund, candidate=candidate)
        rank_map = (crypto_sector_ranks if asset_type == "crypto" else us_sector_ranks) or {}
        sector_rank = rank_map.get(sector.lower())

        rs_block = tt.get("relative_strength") or {}
        rs_rating = rs_block.get("rs_rating")
        rs_new_high = bool(rs_block.get("rs_new_high") or rs_block.get("rs_new_high_before_price"))

        priority_score, priority_breakdown = compute_priority_score(
            rs_rating=rs_rating,
            rs_new_high=rs_new_high,
            real_risk_pct=real_risk_pct,
            projected_vol_ratio=proj_vol_val,
            sector_rank=sector_rank,
            dist_to_pivot_pct=dist_pct,
        )

        return {
            "status": "qualified",
            "ticker": ticker,
            "asset_type": asset_type,
            "candidate": candidate,
            "macro_regime": macro_regime,
            "vcp": vcp,
            "tt": tt,
            "score": score,
            "raw_price": raw_price,
            "effective_entry": effective_entry,
            "pivot": pivot,
            "dist_pct": dist_pct,
            "proj_vol_val": proj_vol_val,
            "last_low": last_low,
            "real_stop_price": real_stop_price,
            "real_risk_pct": real_risk_pct,
            "fund": fund,
            "news": news,
            "sent": sent,
            "sector": sector,
            "sector_rank": sector_rank,
            "rs_rating": rs_rating,
            "rs_new_high": rs_new_high,
            "priority_score": priority_score,
            "priority_breakdown": priority_breakdown,
        }

    def _execute_qualified_candidate(
        self,
        q: dict[str, Any],
        fx_rate_eurusd: float,
        cfg: dict[str, Any],
        ranked_mode: bool = False,
    ) -> dict[str, Any]:
        """
        Phase 2/3 of execution: enforces max total positions, max per sector (2), and max crypto (3),
        then atomically opens the simulated trade with realistic slippage and sends the Telegram alert.
        """
        ticker = q["ticker"]
        asset_type = q["asset_type"]
        macro_regime = q.get("macro_regime") or ""
        vcp = q["vcp"]
        score = q["score"]
        raw_price = q["raw_price"]
        effective_entry = q["effective_entry"]
        pivot = q["pivot"]
        dist_pct = q["dist_pct"]
        proj_vol_val = q["proj_vol_val"]
        last_low = q["last_low"]
        real_stop_price = q["real_stop_price"]
        real_risk_pct = q["real_risk_pct"]
        fund = q["fund"]
        news = q["news"]
        sent = q["sent"]
        sector = q["sector"]
        sector_rank = q["sector_rank"]
        priority_score = q["priority_score"]
        priority_breakdown = q["priority_breakdown"]

        slip = float(cfg["slippage_fee_pct"]) / 100.0
        max_pos = int(cfg["max_positions"])
        max_per_sector = int(cfg.get("max_positions_per_sector") or 2)
        max_crypto = int(cfg.get("max_crypto_positions") or 3)

        currency = "EUR" if ticker.endswith(EU_SUFFIXES) else "USD"
        fx = 1.0 if currency == "EUR" else max(float(fx_rate_eurusd or 1.08), 0.1)

        with self.db.connect() as conn:
            if conn.execute("SELECT id FROM bot_positions WHERE ticker = ?", (ticker,)).fetchone():
                return {"status": "skipped", "ticker": ticker, "reason": "Já existe posição aberta."}

            equity_eur, cash_eur, _, open_cnt = self._compute_equity_snapshot(conn)
            open_rows = conn.execute("SELECT asset_type, sector FROM bot_positions").fetchall()
            open_crypto = sum(1 for r in open_rows if r["asset_type"] == "crypto")
            open_same_sector = sum(1 for r in open_rows if (r["sector"] or "Outro") == sector)

            def _reject_limit(detail_suffix: str) -> dict[str, Any]:
                if ranked_mode:
                    reason = (
                        f"Superado no Ranking (Score {priority_score:.1f}) / "
                        f"Limite de posições ou setor atingido — {detail_suffix}"
                    )
                else:
                    reason = detail_suffix
                self._insert_log(
                    conn, ticker, asset_type, "REJECTED", reason, macro_regime,
                    raw_price, pivot, real_risk_pct, score,
                    {
                        "priority_score": priority_score,
                        "priority_breakdown": priority_breakdown,
                        "sector": sector,
                        "sector_rank": sector_rank,
                    },
                )
                return {"status": "rejected", "ticker": ticker, "reason": reason, "priority_score": priority_score}

            if open_cnt >= max_pos:
                return _reject_limit(f"Limite máximo de {max_pos} posições abertas atingido ({open_cnt}/{max_pos}).")

            if asset_type == "crypto" and open_crypto >= max_crypto:
                return _reject_limit(f"Limite máximo de {max_crypto} posições em Cripto atingido ({open_crypto}/{max_crypto}).")

            if sector != "Outro" and open_same_sector >= max_per_sector:
                return _reject_limit(f"Limite máximo de {max_per_sector} posições no setor {sector} atingido.")

            alloc_eur = self._allocation_for_position(equity_eur, cash_eur, max_pos)
            if alloc_eur < 5.0:
                reason = f"Saldo disponível insuficiente ({cash_eur:.2f}€) para abrir posição."
                self._insert_log(conn, ticker, asset_type, "REJECTED", reason, macro_regime, raw_price, pivot, real_risk_pct, score)
                return {"status": "rejected", "ticker": ticker, "reason": reason}

            # Realistic execution with slippage/fees
            quantity = round((alloc_eur * fx) / effective_entry, 6)
            entry_fee_eur = round(alloc_eur - ((quantity * raw_price) / fx), 4)
            entry_fee_eur = max(entry_fee_eur, round(alloc_eur * slip, 4))
            risk_per_unit = effective_entry - real_stop_price
            target_2r = round(effective_entry + 2.0 * risk_per_unit, 6)
            breakeven_px = round(effective_entry * (1.0 + slip), 6)
            initial_risk_eur = round((quantity * risk_per_unit) / fx, 2)

            contr_str = " → ".join(f"-{c:.1f}%" for c in (vcp.get("contractions_pct") or []))
            entry_reason = (
                f"Breakout VCP acima de {_fmt_px(pivot)} (+{dist_pct:.1f}%) com volume {proj_vol_val:.2f}x"
                + (f" ({contr_str})" if contr_str else "")
                + f". Stop técnico real em {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}%)."
                + f" Ranking {priority_score:.1f}/100 ({sector})."
            )

            snapshot = {
                "ticker": ticker,
                "asset_type": asset_type,
                "sector": sector,
                "sector_rank": sector_rank,
                "score": score,
                "priority_score": priority_score,
                "priority_breakdown": priority_breakdown,
                "status": q["candidate"].get("status"),
                "contractions_pct": vcp.get("contractions_pct") or [],
                "pivot_price": pivot,
                "last_contraction_low": last_low,
                "projected_volume_ratio": proj_vol_val,
                "rs_rating": q["rs_rating"],
                "rs_new_high": q["rs_new_high"],
                "news_sentiment": sent,
                "top_headlines": [it.get("title") for it in ((news or {}).get("items") or [])[:3]],
                "earnings_next_date": (fund or {}).get("next_earnings_date"),
                "slippage_fee_pct": float(cfg["slippage_fee_pct"]),
            }

            now = time.time()
            cur = conn.execute(
                """
                INSERT INTO bot_positions (
                    ticker, asset_type, currency, fx_rate_eurusd,
                    entry_price, raw_entry_price, entry_cost_eur, fees_eur,
                    quantity, initial_quantity, allocated_eur,
                    initial_stop_price, current_stop_price, initial_risk_pct, initial_risk_eur,
                    target_2r_price, current_price, partial_2r_taken,
                    breakeven_price, unrealized_pnl_eur, unrealized_pnl_pct,
                    vcp_score, priority_score, sector, macro_regime, entry_reason, entry_snapshot_json,
                    opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 0.0, 0.0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticker, asset_type, currency, fx,
                    effective_entry, raw_price, alloc_eur, entry_fee_eur,
                    quantity, quantity, alloc_eur,
                    real_stop_price, real_stop_price, real_risk_pct, initial_risk_eur,
                    target_2r, raw_price,
                    breakeven_px,
                    score, priority_score, sector, macro_regime, entry_reason, json.dumps(snapshot, default=str),
                    now, now,
                ),
            )
            pos_id = cur.lastrowid
            new_cash = round(cash_eur - alloc_eur, 2)
            conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE id = 1", (new_cash, now))
            self._insert_log(
                conn,
                ticker=ticker,
                asset_type=asset_type,
                decision="EXECUTED_BUY",
                reason=entry_reason,
                macro_regime=macro_regime,
                price=effective_entry,
                pivot_price=pivot,
                technical_stop_pct=real_risk_pct,
                vcp_score=score,
                details={
                    "allocated_eur": alloc_eur,
                    "quantity": quantity,
                    "stop": real_stop_price,
                    "target_2r": target_2r,
                    "sector": sector,
                    "priority_score": priority_score,
                    "priority_breakdown": priority_breakdown,
                },
            )
            self._record_daily_equity(conn)
            pos_dict = dict(conn.execute("SELECT * FROM bot_positions WHERE id = ?", (pos_id,)).fetchone())

        # Dispatch Telegram alert OUTSIDE DB lock
        mkt_label = "Cripto" if asset_type == "crypto" else "Ação"
        tg_msg = (
            f"Mercado: {mkt_label} ({currency}) | Setor: {sector}\n"
            f"Entrada (c/ {cfg['slippage_fee_pct']}% slippage): {_fmt_px(effective_entry)} {currency}\n"
            f"Valor Alocado: {alloc_eur:.2f}€ ({quantity:.4f} un. | 1/{max_pos})\n"
            f"Stop Técnico: {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}% | risco -{initial_risk_eur:.2f}€)\n"
            f"Alvo Parcial 2R (50%): {_fmt_px(target_2r)}\n"
            f"Priority Score: {priority_score:.1f}/100 | Score VCP: {score:.1f}/100\n"
            f"Motivo: {entry_reason}"
        )
        self.notifier.dispatch(
            title=f"BOT COMPRA: {ticker}",
            message=tg_msg,
            level="success",
            category="BOT_BUY",
            ticker=ticker,
            persist_alert=True,
        )
        if self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_buy_{ticker}")
        return {"status": "opened", "position": pos_dict, "priority_score": priority_score}

    def evaluate_and_execute_candidate(
        self,
        candidate: dict[str, Any],
        macro_light: dict[str, Any],
        fx_rate_eurusd: float,
        ohlcv_df: Optional[pd.DataFrame] = None,
        fundamentals_override: Optional[dict[str, Any]] = None,
        news_override: Optional[dict[str, Any]] = None,
        projected_vol_override: Optional[float] = None,
        macro_overview: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Evaluates and executes a single candidate (delegating to the unified qualification + diversification engine)."""
        cfg = self.get_config()
        us_ranks, cr_ranks = extract_sector_rankings(macro_overview)
        q = self._qualify_candidate(
            candidate=candidate,
            macro_light=macro_light,
            cfg=cfg,
            ohlcv_df=ohlcv_df,
            fundamentals_override=fundamentals_override,
            news_override=news_override,
            projected_vol_override=projected_vol_override,
            us_sector_ranks=us_ranks,
            crypto_sector_ranks=cr_ranks,
        )
        if q["status"] != "qualified":
            return q
        return self._execute_qualified_candidate(q, fx_rate_eurusd=fx_rate_eurusd, cfg=cfg, ranked_mode=False)

    def rank_and_execute_candidates(
        self,
        candidates: list[dict[str, Any]],
        macro_light: dict[str, Any],
        fx_rate_eurusd: float,
        macro_overview: Optional[dict[str, Any]] = None,
        ohlcv_map: Optional[dict[str, pd.DataFrame]] = None,
        fundamentals_map: Optional[dict[str, dict[str, Any]]] = None,
        news_map: Optional[dict[str, dict[str, Any]]] = None,
        projected_vol_map: Optional[dict[str, float]] = None,
    ) -> dict[str, Any]:
        """
        2-Phase Ranking & Diversification Engine (zero alphabetical bias):
        1. Evaluates & qualifies ALL candidates first and computes their Priority Score (0-100).
        2. Sorts approved candidates strictly by Priority Score DESC.
        3. Fills available slots respecting max total positions (7), max per sector (2) and max crypto (3),
           logging overflow/concentration rejections transparently into `bot_decision_log`.
        """
        cfg = self.get_config()
        us_ranks, cr_ranks = extract_sector_rankings(macro_overview)

        qualified: list[dict[str, Any]] = []
        rejected_count = 0

        for cand in candidates:
            tk = str(cand.get("ticker") or "").upper()
            df = (ohlcv_map or {}).get(tk)
            if df is None and ohlcv_map is None:
                df, _, _ = get_ohlcv(tk, period="3mo", force_refresh=False)

            q = self._qualify_candidate(
                candidate=cand,
                macro_light=macro_light,
                cfg=cfg,
                ohlcv_df=df,
                fundamentals_override=(fundamentals_map or {}).get(tk),
                news_override=(news_map or {}).get(tk),
                projected_vol_override=(projected_vol_map or {}).get(tk),
                us_sector_ranks=us_ranks,
                crypto_sector_ranks=cr_ranks,
            )
            if q["status"] == "qualified":
                qualified.append(q)
            elif q["status"] == "rejected":
                rejected_count += 1

        # Rank ALL approved candidates strictly by Priority Score DESC (no alphabetical bias!)
        qualified.sort(key=lambda item: (-item["priority_score"], -item["score"], item["ticker"]))

        opened: list[dict[str, Any]] = []
        ranking_summary: list[dict[str, Any]] = []

        for rank_idx, q in enumerate(qualified, start=1):
            res = self._execute_qualified_candidate(q, fx_rate_eurusd=fx_rate_eurusd, cfg=cfg, ranked_mode=True)
            ranking_summary.append(
                {
                    "rank": rank_idx,
                    "ticker": q["ticker"],
                    "sector": q["sector"],
                    "priority_score": q["priority_score"],
                    "outcome": res["status"],
                    "reason": res.get("reason", ""),
                }
            )
            if res["status"] == "opened":
                opened.append(res["position"])
            elif res["status"] == "rejected":
                rejected_count += 1

        return {
            "opened": opened,
            "rejected": rejected_count,
            "qualified_count": len(qualified),
            "ranking": ranking_summary,
        }

    # ------------------------------------------------------------------
    # Active Position Monitoring (5-Min Cycle: Gap Stop, 2R Partial, EMA10/SMA20 Trailing)
    # ------------------------------------------------------------------
    def monitor_open_positions(
        self,
        asset_filter: Optional[str] = None,
        market_overrides: Optional[dict[str, dict[str, Any]]] = None,
        force_refresh: bool = False,
        respect_market_hours: bool = False,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """
        Monitors all OPEN bot positions:
        1. Real Gaps: if bar open < current_stop_price, closes 100% at REAL open price (takes gap loss!).
        2. Stop-Loss / Breakeven hit: closes 100% with sell slippage.
        3. Partial 2R: sells 50% at 2R target, credits cash, moves stop to Breakeven (entry + costs).
        4. Trailing Stop (2nd half after 2R): closes on completed daily close below EMA 10 or SMA 20.
        """
        now_dt = now_utc or datetime.now(timezone.utc)
        now_ts = time.time()
        cfg = self.get_config()
        slip = float(cfg["slippage_fee_pct"]) / 100.0
        ma_mode = (cfg.get("trailing_ma_mode") or "EMA10").upper()
        us_open = is_us_stock_market_hours_lisbon(now_dt)
        us_post_close = is_us_post_close_window_lisbon(now_dt)

        with self.db.connect() as conn:
            if asset_filter in ("stock", "crypto"):
                rows = conn.execute("SELECT * FROM bot_positions WHERE asset_type = ?", (asset_filter,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM bot_positions").fetchall()
            positions = [dict(r) for r in rows]

        if not positions:
            with self.db.connect() as conn:
                conn.execute("UPDATE bot_config SET last_monitor_at = ? WHERE id = 1", (now_ts,))
                self._record_daily_equity(conn)
            return {"checked": 0, "partials": [], "closed": [], "warnings": []}

        # Fetch market snapshots OUTSIDE DB lock
        snapshots: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []

        for pos in positions:
            tk = pos["ticker"]
            atype = pos["asset_type"]
            if respect_market_hours and atype == "stock" and not (us_open or us_post_close):
                continue

            if market_overrides and tk in market_overrides:
                snapshots[tk] = market_overrides[tk]
                continue

            df, _, w = get_ohlcv(tk, period="3mo", force_refresh=force_refresh)
            warnings.extend(w[:1])
            if df is None or df.empty:
                continue

            closes = df["close"].astype(float)
            last = df.iloc[-1]
            prev = df.iloc[-2] if len(df) >= 2 else last

            # Compute EMA 10 and SMA 20
            ema10_series = closes.ewm(span=10, adjust=False).mean()
            sma20_series = closes.rolling(20).mean()

            # Determine the most recent COMPLETED daily bar for trailing close check
            last_date = str(last["date"])[:10]
            today_utc_str = now_dt.strftime("%Y-%m-%d")
            # For stocks: during open US hours, the previous bar is completed; after close, last bar is completed
            # For crypto: UTC day completes at midnight, so prev bar is always completed
            if atype == "crypto":
                completed_idx = -2 if (last_date == today_utc_str and len(df) >= 2) else -1
            else:
                completed_idx = -2 if (us_open and last_date == today_utc_str and len(df) >= 2) else -1

            comp_close = float(closes.iloc[completed_idx])
            comp_date = str(df.iloc[completed_idx]["date"])[:10]
            comp_ma = (
                float(ema10_series.iloc[completed_idx])
                if ma_mode == "EMA10"
                else (float(sma20_series.iloc[completed_idx]) if pd.notna(sma20_series.iloc[completed_idx]) else None)
            )
            latest_ma = (
                float(ema10_series.iloc[-1])
                if ma_mode == "EMA10"
                else (float(sma20_series.iloc[-1]) if pd.notna(sma20_series.iloc[-1]) else None)
            )

            snapshots[tk] = {
                "open": float(last["open"]),
                "high": float(last["high"]),
                "low": float(last["low"]),
                "close": float(last["close"]),
                "bar_date": last_date,
                "completed_close": comp_close,
                "completed_date": comp_date,
                "completed_ma": round(comp_ma, 6) if comp_ma is not None else None,
                "latest_ma": round(latest_ma, 6) if latest_ma is not None else None,
            }

        partials_done: list[dict[str, Any]] = []
        closed_done: list[dict[str, Any]] = []
        pending_telegram: list[dict[str, Any]] = []

        with self.db.connect() as conn:
            for pos in positions:
                tk = pos["ticker"]
                snap = snapshots.get(tk)
                if not snap:
                    continue

                bar_open = float(snap["open"])
                bar_high = float(snap.get("high", snap["close"]))
                bar_low = float(snap.get("low", snap["close"]))
                live_px = float(snap["close"])
                bar_date = str(snap.get("bar_date") or "")
                opened_date = datetime.fromtimestamp(float(pos["opened_at"]), tz=timezone.utc).strftime("%Y-%m-%d")
                is_after_entry_bar = (bar_date > opened_date) if bar_date else False

                entry_px = float(pos["entry_price"])
                qty = float(pos["quantity"])
                init_qty = float(pos["initial_quantity"])
                alloc_eur = float(pos["allocated_eur"])
                fx = max(float(pos["fx_rate_eurusd"] or 1.0), 0.1)
                stop_px = float(pos["current_stop_price"])
                target_2r = float(pos["target_2r_price"])
                partial_taken = int(pos["partial_2r_taken"] or 0)
                partial_pnl_eur = float(pos["partial_2r_pnl_eur"] or 0.0)
                partial_proceeds_eur = float(pos["partial_2r_proceeds_eur"] or 0.0)
                partial_price = pos.get("partial_2r_price")
                partial_at = pos.get("partial_2r_at")
                fees_acc = float(pos["fees_eur"] or 0.0)
                be_px = float(pos["breakeven_price"])
                latest_ma = snap.get("latest_ma")

                # --- STEP A: Real Gap Stop-Loss / Stop-Loss Check FIRST (Safety priority!) ---
                gap_hit = bool(is_after_entry_bar and bar_open < stop_px)
                stop_hit = bool(gap_hit or live_px <= stop_px or (is_after_entry_bar and bar_low <= stop_px))

                if stop_hit:
                    if gap_hit:
                        exec_raw = bar_open  # REAL GAP EXECUTION — no fake fill at stop!
                        exit_type = "BREAKEVEN" if (partial_taken == 1 and bar_open >= entry_px * 0.995) else "STOP_LOSS_GAP"
                        exit_reason = f"Gap de abertura abaixo do stop ({_fmt_px(bar_open)} < stop {_fmt_px(stop_px)}): fechado ao preço real de abertura."
                    else:
                        exec_raw = min(stop_px, live_px)
                        exit_type = "BREAKEVEN" if partial_taken == 1 else "STOP_LOSS"
                        exit_reason = (
                            f"Stop de Breakeven atingido ({_fmt_px(exec_raw)}) após parcial 2R."
                            if partial_taken == 1
                            else f"Stop Técnico atingido ({_fmt_px(exec_raw)} <= {_fmt_px(stop_px)})."
                        )

                    closed_rec, tg_payload = self._close_position_in_tx(
                        conn, pos, exec_raw, exit_type, exit_reason, slip, now_ts
                    )
                    closed_done.append(closed_rec)
                    pending_telegram.append(tg_payload)
                    continue

                # --- STEP B: 2R Partial Take-Profit (50% sold + Stop moved to Breakeven!) ---
                hit_2r = bool(partial_taken == 0 and (live_px >= target_2r or (is_after_entry_bar and bar_high >= target_2r)))
                if hit_2r:
                    exec_2r_raw = max(target_2r, live_px) if live_px >= target_2r else target_2r
                    exec_2r_net = round(exec_2r_raw * (1.0 - slip), 6)
                    sell_qty = round(qty * 0.5, 6)
                    rem_qty = round(qty - sell_qty, 6)

                    gross_eur = (sell_qty * exec_2r_raw) / fx
                    net_proceeds = round((sell_qty * exec_2r_net) / fx, 2)
                    sell_fee = round(max(gross_eur - net_proceeds, 0.0), 4)
                    half_cost_eur = alloc_eur * (sell_qty / max(init_qty, 1e-9))
                    booked_pnl = round(net_proceeds - half_cost_eur, 2)
                    booked_pct = round((booked_pnl / max(half_cost_eur, 0.01)) * 100.0, 2)

                    qty = rem_qty
                    partial_taken = 1
                    partial_price = exec_2r_net
                    partial_pnl_eur = round(partial_pnl_eur + booked_pnl, 2)
                    partial_proceeds_eur = round(partial_proceeds_eur + net_proceeds, 2)
                    partial_at = now_ts
                    fees_acc = round(fees_acc + sell_fee, 4)
                    stop_px = max(stop_px, be_px)

                    # Credit cash & persist reduced quantity immediately so equity snapshot is exact
                    cur_cash = float(conn.execute("SELECT cash_eur FROM bot_config WHERE id = 1").fetchone()["cash_eur"])
                    new_cash = round(cur_cash + net_proceeds, 2)
                    conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE id = 1", (new_cash, now_ts))
                    conn.execute(
                        """
                        UPDATE bot_positions
                        SET quantity = ?, current_price = ?, current_stop_price = ?,
                            partial_2r_taken = 1, partial_2r_price = ?, partial_2r_pnl_eur = ?,
                            partial_2r_proceeds_eur = ?, partial_2r_at = ?, fees_eur = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            qty, live_px, stop_px,
                            partial_price, partial_pnl_eur,
                            partial_proceeds_eur, partial_at, fees_acc, now_ts,
                            pos["id"],
                        ),
                    )

                    # Update pos dict in memory before possible subsequent updates
                    pos["quantity"] = qty
                    pos["partial_2r_taken"] = 1
                    pos["partial_2r_price"] = partial_price
                    pos["partial_2r_pnl_eur"] = partial_pnl_eur
                    pos["partial_2r_proceeds_eur"] = partial_proceeds_eur
                    pos["partial_2r_at"] = partial_at
                    pos["fees_eur"] = fees_acc
                    pos["current_stop_price"] = stop_px

                    reason_2r = (
                        f"Alvo 2R atingido em {_fmt_px(exec_2r_net)}: vendidos 50% (+{booked_pnl:.2f}€ / {booked_pct:+.2f}%) "
                        f"e Stop movido para Breakeven ({_fmt_px(stop_px)}). Restantes 50% em Trailing {ma_mode}."
                    )
                    self._insert_log(
                        conn, tk, pos["asset_type"], "PARTIAL_2R", reason_2r,
                        pos["macro_regime"], exec_2r_net, None, pos["initial_risk_pct"], pos["vcp_score"],
                        {"booked_pnl_eur": booked_pnl, "new_stop_be": stop_px},
                    )
                    partials_done.append({"ticker": tk, "price": exec_2r_net, "pnl_eur": booked_pnl, "new_stop": stop_px})

                    eq_now, cash_now, _, _ = self._compute_equity_snapshot(conn)
                    dur_h = max(0.01, (now_ts - float(pos["opened_at"])) / 3600.0)
                    pending_telegram.append(
                        {
                            "title": f"BOT PARCIAL 2R (50%): {tk}",
                            "message": (
                                f"Tipo: Saída Parcial 2R (50%) + Breakeven\n"
                                f"Entrada: {_fmt_px(entry_px)} → Parcial: {_fmt_px(exec_2r_net)} {pos['currency']}\n"
                                f"Lucro Realizado (líquido): {booked_pnl:+.2f}€ ({booked_pct:+.2f}%)\n"
                                f"Novo Stop (restantes 50%): {_fmt_px(stop_px)} (Breakeven) + Trailing {ma_mode}\n"
                                f"Duração: {_format_duration_pt(dur_h)}\n"
                                f"Carteira: Saldo {cash_now:.2f}€ | Equity {eq_now:.2f}€"
                            ),
                            "level": "success",
                            "category": "BOT_PARTIAL_2R",
                            "ticker": tk,
                        }
                    )

                # --- STEP C: Trailing Stop on Completed Daily Close below EMA10 / SMA20 (2nd half only!) ---
                comp_close = snap.get("completed_close")
                comp_ma = snap.get("completed_ma")
                comp_date = str(snap.get("completed_date") or "")
                partial_date = (
                    datetime.fromtimestamp(float(partial_at), tz=timezone.utc).strftime("%Y-%m-%d")
                    if partial_at
                    else opened_date
                )
                trailing_triggered = bool(
                    partial_taken == 1
                    and comp_close is not None
                    and comp_ma is not None
                    and float(comp_close) < float(comp_ma)
                    and (not comp_date or comp_date >= partial_date)
                    and (snap.get("force_daily_close_check") or comp_date > opened_date)
                )

                if trailing_triggered:
                    exit_type = f"TRAILING_{ma_mode}"
                    exit_reason = (
                        f"Fecho diário ({_fmt_px(float(comp_close))}) abaixo da {ma_mode} ({_fmt_px(float(comp_ma))}): "
                        f"restantes 50% encerrados para proteger tendência."
                    )
                    closed_rec, tg_payload = self._close_position_in_tx(
                        conn, pos, live_px, exit_type, exit_reason, slip, now_ts
                    )
                    closed_done.append(closed_rec)
                    pending_telegram.append(tg_payload)
                    continue

                # --- Otherwise update live mark-to-market on open position ---
                rem_val_eur = (qty * live_px * (1.0 - slip)) / fx
                total_cur_val_eur = partial_proceeds_eur + rem_val_eur
                unr_pnl_eur = round(total_cur_val_eur - alloc_eur, 2)
                unr_pnl_pct = round((unr_pnl_eur / max(alloc_eur, 0.01)) * 100.0, 2)

                conn.execute(
                    """
                    UPDATE bot_positions
                    SET quantity = ?, current_price = ?, current_stop_price = ?,
                        partial_2r_taken = ?, partial_2r_price = ?, partial_2r_pnl_eur = ?,
                        partial_2r_proceeds_eur = ?, partial_2r_at = ?, fees_eur = ?,
                        trailing_ma_value = ?, unrealized_pnl_eur = ?, unrealized_pnl_pct = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        qty, live_px, stop_px,
                        partial_taken, partial_price, partial_pnl_eur,
                        partial_proceeds_eur, partial_at, fees_acc,
                        latest_ma, unr_pnl_eur, unr_pnl_pct,
                        now_ts, pos["id"],
                    ),
                )

            conn.execute("UPDATE bot_config SET last_monitor_at = ?, updated_at = ? WHERE id = 1", (now_ts, now_ts))
            self._record_daily_equity(conn)

        # Dispatch Telegram notifications safely outside SQLite transaction
        for n_item in pending_telegram:
            self.notifier.dispatch(**n_item, persist_alert=True)

        if (partials_done or closed_done) and self.db is default_db:
            cloud_backup_service.schedule_sync("bot_exit")

        return {
            "checked": len(snapshots),
            "partials": partials_done,
            "closed": closed_done,
            "warnings": list(dict.fromkeys(warnings)),
        }

    def _close_position_in_tx(
        self,
        conn,
        pos: dict[str, Any],
        exec_raw_price: float,
        exit_type: str,
        exit_reason: str,
        slip: float,
        now_ts: float,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Atomically closes an open bot position inside an existing SQLite transaction."""
        tk = pos["ticker"]
        qty = float(pos["quantity"])
        init_qty = float(pos["initial_quantity"])
        alloc_eur = float(pos["allocated_eur"])
        fx = max(float(pos["fx_rate_eurusd"] or 1.0), 0.1)
        entry_px = float(pos["entry_price"])
        init_risk_eur = max(float(pos["initial_risk_eur"] or 0.01), 0.01)
        partial_taken = int(pos["partial_2r_taken"] or 0)
        partial_proceeds = float(pos["partial_2r_proceeds_eur"] or 0.0)
        partial_pnl = float(pos["partial_2r_pnl_eur"] or 0.0)
        partial_price = pos.get("partial_2r_price")
        fees_acc = float(pos["fees_eur"] or 0.0)

        effective_exit = round(exec_raw_price * (1.0 - slip), 6)
        gross_rem_eur = (qty * exec_raw_price) / fx
        net_rem_eur = round((qty * effective_exit) / fx, 2)
        sell_fee = round(max(gross_rem_eur - net_rem_eur, 0.0), 4)
        total_fees = round(fees_acc + sell_fee, 4)

        total_proceeds_eur = round(partial_proceeds + net_rem_eur, 2)
        net_pnl_eur = round(total_proceeds_eur - alloc_eur, 2)
        net_pnl_pct = round((net_pnl_eur / max(alloc_eur, 0.01)) * 100.0, 2)
        r_mult = round(net_pnl_eur / init_risk_eur, 2)
        duration_h = round(max(0.01, (now_ts - float(pos["opened_at"])) / 3600.0), 2)

        # Credit cash & delete from open positions
        cur_cash = float(conn.execute("SELECT cash_eur FROM bot_config WHERE id = 1").fetchone()["cash_eur"])
        new_cash = round(cur_cash + net_rem_eur, 2)
        conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE id = 1", (new_cash, now_ts))
        conn.execute("DELETE FROM bot_positions WHERE id = ?", (pos["id"],))

        cur = conn.execute(
            """
            INSERT INTO bot_trades_history (
                ticker, asset_type, currency, fx_rate_eurusd,
                entry_price, exit_price, initial_quantity, allocated_eur,
                initial_stop_price, initial_risk_pct, target_2r_price,
                partial_2r_taken, partial_2r_price, partial_2r_pnl_eur,
                net_pnl_eur, net_pnl_pct, fees_eur, r_multiple,
                exit_type, exit_reason, duration_hours,
                vcp_score, priority_score, sector, macro_regime, entry_reason, entry_snapshot_json,
                opened_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tk, pos["asset_type"], pos["currency"], fx,
                entry_px, effective_exit, init_qty, alloc_eur,
                float(pos["initial_stop_price"]), float(pos["initial_risk_pct"]), float(pos["target_2r_price"]),
                partial_taken, partial_price, partial_pnl,
                net_pnl_eur, net_pnl_pct, total_fees, r_mult,
                exit_type, exit_reason, duration_h,
                float(pos["vcp_score"] or 0.0), float(pos.get("priority_score") or 0.0),
                str(pos.get("sector") or "Outro"), str(pos.get("macro_regime") or ""),
                pos["entry_reason"], pos["entry_snapshot_json"],
                float(pos["opened_at"]), now_ts,
            ),
        )
        trade_rec = dict(conn.execute("SELECT * FROM bot_trades_history WHERE id = ?", (cur.lastrowid,)).fetchone())

        self._insert_log(
            conn, tk, pos["asset_type"], "EXECUTED_SELL",
            f"[{exit_type}] {exit_reason} Resultado líquido: {net_pnl_eur:+.2f}€ ({net_pnl_pct:+.2f}%).",
            pos["macro_regime"], effective_exit, None, float(pos["initial_risk_pct"]), float(pos["vcp_score"] or 0.0),
            {"exit_type": exit_type, "net_pnl_eur": net_pnl_eur, "r_multiple": r_mult},
        )
        eq_now, cash_now, _, _ = self._compute_equity_snapshot(conn)

        exit_labels = {
            "STOP_LOSS": "Stop-Loss",
            "STOP_LOSS_GAP": "Stop-Loss (Gap Real)",
            "BREAKEVEN": "Breakeven",
            "TRAILING_EMA10": "Trailing Stop (EMA 10)",
            "TRAILING_SMA20": "Trailing Stop (SMA 20)",
            "MANUAL_CLOSE": "Fecho Manual",
        }
        tg_level = "success" if net_pnl_eur > 0 else ("info" if abs(net_pnl_eur) < 0.25 else "danger")
        tg_payload = {
            "title": f"BOT FECHO ({exit_labels.get(exit_type, exit_type)}): {tk}",
            "message": (
                f"Entrada: {_fmt_px(entry_px)} → Saída: {_fmt_px(effective_exit)} {pos['currency']}\n"
                f"Resultado Líquido: {net_pnl_eur:+.2f}€ ({net_pnl_pct:+.2f}% | {r_mult:+.2f}R)\n"
                f"Taxas/Slippage totais: -{total_fees:.2f}€ | Duração: {_format_duration_pt(duration_h)}\n"
                f"Motivo: {exit_reason}\n"
                f"Carteira: Saldo {cash_now:.2f}€ | Equity {eq_now:.2f}€"
            ),
            "level": tg_level,
            "category": "BOT_SELL",
            "ticker": tk,
        }
        return trade_rec, tg_payload

    def manual_close_position(self, position_id: int, exit_price_override: Optional[float] = None) -> dict[str, Any]:
        """Emergency manual close button from the UI."""
        cfg = self.get_config()
        slip = float(cfg["slippage_fee_pct"]) / 100.0
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM bot_positions WHERE id = ?", (position_id,)).fetchone()
            if not row:
                raise KeyError(f"Posição #{position_id} não encontrada.")
            pos = dict(row)

        exec_px = exit_price_override
        if exec_px is None or exec_px <= 0:
            df, _, _ = get_ohlcv(pos["ticker"], period="1mo", force_refresh=True)
            exec_px = float(df["close"].iloc[-1]) if (df is not None and not df.empty) else float(pos["current_price"])

        now_ts = time.time()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM bot_positions WHERE id = ?", (position_id,)).fetchone()
            if not row:
                raise KeyError(f"Posição #{position_id} já foi fechada.")
            closed_rec, tg_payload = self._close_position_in_tx(
                conn, dict(row), float(exec_px), "MANUAL_CLOSE",
                "Encerramento manual de emergência acionado pelo utilizador.", slip, now_ts
            )
            self._record_daily_equity(conn)

        self.notifier.dispatch(**tg_payload, persist_alert=True)
        if self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_manual_close_{closed_rec['ticker']}")
        return closed_rec

    # ------------------------------------------------------------------
    # Full Autonomous Scan Cycle (15-Min Cycle: Stocks US hours / Crypto 24/7)
    # ------------------------------------------------------------------
    def run_trading_cycle(
        self,
        asset_type: Optional[str] = None,
        respect_market_hours: bool = True,
        force_when_paused: bool = False,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """
        Runs one autonomous scanning + buying cycle for `stock`, `crypto`, or both.
        First monitors existing open positions, then evaluates new breakout candidates.
        """
        cfg = self.get_config()
        if not cfg["enabled"] and not force_when_paused:
            return {"status": "paused", "opened": [], "rejected": 0}

        now_dt = now_utc or datetime.now(timezone.utc)
        if asset_type == "stock" and respect_market_hours and not is_us_stock_market_hours_lisbon(now_dt):
            return {"status": "market_closed", "asset_type": "stock", "opened": [], "rejected": 0}

        # 1. Monitor existing positions first
        mon = self.monitor_open_positions(
            asset_filter=asset_type,
            force_refresh=False,
            respect_market_hours=respect_market_hours,
            now_utc=now_dt,
        )

        # 2. Fetch sector rotation + EUR/USD FX (traffic light disabled in Bot Trader)
        macro = compute_macro_and_rotation(force_refresh=False)
        fx_rate, _ = get_eurusd_rate(force_refresh=False)

        now_ts = time.time()
        with self.db.connect() as conn:
            cols = ["last_cycle_at = ?", "updated_at = ?"]
            vals: list[Any] = [now_ts, now_ts]
            if asset_type == "stock":
                cols.append("last_stock_cycle_at = ?")
                vals.append(now_ts)
            elif asset_type == "crypto":
                cols.append("last_crypto_cycle_at = ?")
                vals.append(now_ts)
            else:
                cols.extend(["last_stock_cycle_at = ?", "last_crypto_cycle_at = ?"])
                vals.extend([now_ts, now_ts])
            conn.execute(f"UPDATE bot_config SET {', '.join(cols)} WHERE id = 1", vals)

        # 3. Get Watchlist SEPA/VCP scan + All-US (~7,000 stocks) Discovery scan when stocks are active
        scan_scope = asset_type if asset_type in ("stock", "crypto") else None
        scan = run_sepa_vcp_scan(asset_type=scan_scope, force_refresh=False)
        merged_by_ticker: dict[str, dict[str, Any]] = {}
        for item in (scan.get("opportunities") or []):
            tk = str(item.get("ticker") or "").upper()
            if tk:
                merged_by_ticker[tk] = item

        us_discovery_added = 0
        stocks_active_now = (asset_type != "crypto") and (
            (not respect_market_hours) or is_us_stock_market_hours_lisbon(now_dt)
        )
        if stocks_active_now:
            for preset_id, lim in (("sepa_leaders", 60), ("volume_breakouts", 35)):
                try:
                    disc = run_us_discovery_scan(preset=preset_id, limit=lim, force_refresh=False)
                    for item in (disc.get("opportunities") or []):
                        tk = str(item.get("ticker") or "").upper()
                        if not tk:
                            continue
                        prev = merged_by_ticker.get(tk)
                        if prev is None:
                            merged_by_ticker[tk] = item
                            us_discovery_added += 1
                        else:
                            # Keep higher score while preserving discovered sector metadata if missing
                            if float(item.get("score") or 0) > float(prev.get("score") or 0):
                                if not item.get("sector") and prev.get("sector"):
                                    item = {**item, "sector": prev["sector"]}
                                merged_by_ticker[tk] = item
                            elif not prev.get("sector") and item.get("sector"):
                                merged_by_ticker[tk] = {**prev, "sector": item["sector"]}
                except Exception as exc:
                    logger.warning("[Bot] Falha na descoberta ~7.000 EUA (%s): %s", preset_id, exc)

        candidates = list(merged_by_ticker.values())

        near_pivot_candidates: list[dict[str, Any]] = []
        for cand in candidates:
            c_type = cand.get("asset_type") or "stock"
            if asset_type and c_type != asset_type:
                continue
            if c_type == "stock" and respect_market_hours and not is_us_stock_market_hours_lisbon(now_dt):
                continue

            vcp = cand.get("vcp") or {}
            tt = cand.get("trend_template") or {}
            if not tt.get("passed"):
                continue
            if float(cand.get("score") or 0) < float(cfg["min_vcp_score"]):
                continue
            if not (vcp.get("detected") or vcp.get("breakout_signal") or int(vcp.get("contraction_count") or 0) >= 2):
                continue
            pivot = float(vcp.get("pivot_price") or (cand.get("trade_plan") or {}).get("entry_pivot") or 0.0)
            if pivot <= 0:
                continue
            cached_dist = float(vcp.get("distance_to_pivot_pct") if vcp.get("distance_to_pivot_pct") is not None else -99)
            if -4.0 <= cached_dist <= 4.5:
                near_pivot_candidates.append(cand)

        # Cap batch live refresh to top 35 highest-scoring near-pivot setups (rate-limit friendly)
        near_pivot_candidates.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        near_pivot_candidates = near_pivot_candidates[:35]

        fresh_ohlcv_map: dict[str, pd.DataFrame] = {}
        eligible_candidates: list[dict[str, Any]] = []

        if near_pivot_candidates:
            batch_tickers = [str(c["ticker"]).upper() for c in near_pivot_candidates]
            live_dfs, _, _ = get_batch_ohlcv(batch_tickers, period="3mo", force_refresh=True)

            for cand in near_pivot_candidates:
                tk = str(cand["ticker"]).upper()
                vcp = dict(cand.get("vcp") or {})
                pivot = float(vcp.get("pivot_price") or (cand.get("trade_plan") or {}).get("entry_pivot") or 0.0)
                df_live = live_dfs.get(tk)

                if df_live is not None and not df_live.empty:
                    fresh_ohlcv_map[tk] = df_live
                    live_price = float(df_live["close"].iloc[-1])
                    live_dist = round(((live_price - pivot) / pivot) * 100.0, 2)
                    updated_cand = {
                        **cand,
                        "price": live_price,
                        "vcp": {**vcp, "distance_to_pivot_pct": live_dist},
                    }
                else:
                    live_dist = float(vcp.get("distance_to_pivot_pct") if vcp.get("distance_to_pivot_pct") is not None else -99)
                    updated_cand = cand

                if live_dist >= 0.0:
                    eligible_candidates.append(updated_cand)

        # 4. Run 2-Phase Priority Ranking & Diversification Engine (zero alphabetical bias!)
        rank_res = self.rank_and_execute_candidates(
            candidates=eligible_candidates,
            macro_light={},
            fx_rate_eurusd=fx_rate,
            macro_overview=macro,
            ohlcv_map=fresh_ohlcv_map,
        )

        return {
            "status": "ok",
            "monitor": mon,
            "us_discovery_added": us_discovery_added,
            "live_checked": len(near_pivot_candidates),
            "opened": rank_res["opened"],
            "rejected": rank_res["rejected"],
            "qualified_count": rank_res["qualified_count"],
            "ranking": rank_res["ranking"],
        }

    # ------------------------------------------------------------------
    # Dashboard API Aggregation (Performance, Equity Curve, Open Positions, Journal, Logs)
    # ------------------------------------------------------------------
    def get_dashboard(self) -> dict[str, Any]:
        cfg = self.get_config()
        with self.db.connect() as conn:
            equity_eur, cash_eur, invested_eur, open_cnt = self._compute_equity_snapshot(conn)
            self._record_daily_equity(conn)

            open_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_positions ORDER BY opened_at DESC").fetchall()
            ]
            history_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_trades_history ORDER BY closed_at DESC LIMIT 100").fetchall()
            ]
            equity_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_equity_history ORDER BY date ASC").fetchall()
            ]
            decision_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_decision_log ORDER BY created_at DESC LIMIT 120").fetchall()
            ]

        # Parse JSON snapshots cleanly for frontend inspection
        for p in open_rows:
            try:
                p["entry_snapshot"] = json.loads(p.get("entry_snapshot_json") or "{}")
            except Exception:
                p["entry_snapshot"] = {}
        for h in history_rows:
            try:
                h["entry_snapshot"] = json.loads(h.get("entry_snapshot_json") or "{}")
            except Exception:
                h["entry_snapshot"] = {}
        for lg in decision_rows:
            try:
                lg["details"] = json.loads(lg.get("details_json") or "{}")
            except Exception:
                lg["details"] = {}

        init_cap = float(cfg["initial_capital_eur"] or 500.0)
        total_pnl_eur = round(equity_eur - init_cap, 2)
        total_pnl_pct = round((total_pnl_eur / max(init_cap, 0.01)) * 100.0, 2)

        wins = [t for t in history_rows if float(t["net_pnl_eur"]) > 0]
        losses = [t for t in history_rows if float(t["net_pnl_eur"]) <= 0]
        win_rate_pct = round((len(wins) / len(history_rows)) * 100.0, 1) if history_rows else 0.0

        gross_profit = sum(float(t["net_pnl_eur"]) for t in wins)
        gross_loss = abs(sum(float(t["net_pnl_eur"]) for t in losses))
        profit_factor = (
            round(gross_profit / gross_loss, 2)
            if gross_loss > 0
            else (round(gross_profit, 2) if gross_profit > 0 else 0.0)
        )

        # Max Drawdown from equity curve + initial baseline
        eq_points = [{"label": "Início", "equity": init_cap, "pnl": 0.0}]
        peak = init_cap
        max_dd_pct = 0.0
        for row in equity_rows:
            eq_val = float(row["equity_eur"])
            if eq_val > peak:
                peak = eq_val
            dd = ((peak - eq_val) / peak * 100.0) if peak > 0 else 0.0
            max_dd_pct = max(max_dd_pct, dd)
            eq_points.append(
                {
                    "label": row["date"],
                    "equity": eq_val,
                    "pnl": float(row["cumulative_pnl_eur"]),
                }
            )

        decision_rows = [d for d in decision_rows if d.get("ticker") != "MACRO"]
        rejected_logs = [d for d in decision_rows if d["decision"] == "REJECTED"]

        return {
            "config": {
                **cfg,
                "enabled": bool(cfg["enabled"]),
                "max_positions_per_sector": int(cfg.get("max_positions_per_sector") or 2),
                "max_crypto_positions": int(cfg.get("max_crypto_positions") or 3),
                "us_market_open_now": is_us_stock_market_hours_lisbon(),
            },
            "metrics": {
                "initial_capital_eur": init_cap,
                "equity_eur": equity_eur,
                "cash_eur": cash_eur,
                "invested_eur": invested_eur,
                "total_pnl_eur": total_pnl_eur,
                "total_pnl_pct": total_pnl_pct,
                "win_rate_pct": win_rate_pct,
                "profit_factor": profit_factor,
                "max_drawdown_pct": round(max_dd_pct, 2),
                "open_positions_count": open_cnt,
                "max_positions": int(cfg["max_positions"]),
                "closed_trades_count": len(history_rows),
                "wins": len(wins),
                "losses": len(losses),
            },
            "equity_curve": eq_points,
            "open_positions": open_rows,
            "trades_history": history_rows,
            "decision_log": decision_rows,
            "rejected_opportunities": rejected_logs,
            "telegram_status": self.notifier.get_channel_status(),
            "cloud_backup": cloud_backup_service.get_status(),
        }


bot_trader_service = AutonomousBotTraderService()
