import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import pandas as pd

from app.database import Database, db as default_db
from app.services.advanced_analytics import fetch_institutional_and_quarterly
from app.services.bot_strategies import (
    BOT_IDS,
    BOT_META,
    compute_minervini_priority_score,
    extract_sector_rankings,
    normalize_macro_regime,
    qualify_candidate_for_bot,
    resolve_asset_sector,
    validate_bot_id,
)
from app.services.cloud_backup import cloud_backup_service
from app.services.macro_rotation import compute_macro_and_rotation
from app.services.market_clock import (
    NY_TZ,
    get_us_market_session,
    is_us_after_regular_close_today,
    is_us_post_close_window,
    is_us_regular_open,
)
from app.services.market_data import (
    get_batch_ohlcv,
    get_eurusd_rate,
    get_extended_quotes_batch,
    get_fundamentals_and_earnings,
    get_ohlcv,
    is_crypto_ticker,
)
from app.services.news_sentiment import get_asset_news
from app.services.notifications import NotificationService, notification_service as default_notifier
from app.services.quant_signals import compute_anchored_vwaps
from app.services.scanner_service import run_sepa_vcp_scan, run_us_discovery_scan
from app.services.trader_edge import compute_dcr_and_volume_runrate

logger = logging.getLogger(__name__)

LISBON_TZ = ZoneInfo("Europe/Lisbon")
EU_SUFFIXES = (".LS", ".DE", ".PA", ".AS", ".MC", ".MI", ".L", ".SW", ".ST")

# Backward-compatible re-export for tests/callers importing compute_priority_score
compute_priority_score = compute_minervini_priority_score


def is_us_stock_market_hours_lisbon(now_utc: Optional[datetime] = None) -> bool:
    """Native America/New_York Regular Session check (Mon–Fri 09:30–16:00 ET; 09:30–13:00 ET half-days; excludes holidays & 23/5 extended hours)."""
    return is_us_regular_open(now_utc)


def is_us_post_close_window_lisbon(now_utc: Optional[datetime] = None) -> bool:
    """Native America/New_York 25-min post-close window (16:00–16:25 ET, or 13:00–13:25 ET on half-days) for official daily-close checks."""
    return is_us_post_close_window(now_utc)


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
    if val >= 0.01:
        return f"{val:.6f}"
    return f"{val:.8f}"


class AutonomousBotTraderService:
    """
    6-Strategy Autonomous Paper Trading Arena (4×500€ Padrão + 2×1.000€ Alto Risco):
    - `minervini`:         Minervini SEPA / VCP (500€)
    - `qullamaggie`:       Qullamaggie Momentum — EP & HTF (500€)
    - `institucional`:     William O'Neil / CAN SLIM / Gil Morales — PP & 3WT + 8-Week Hold (500€)
    - `weinstein_squeeze`: Stan Weinstein Stage 2 & TTM Squeeze Fire (500€)
    - `connors_rsi2`:      Larry Connors RSI(2) Mean Reversion — Alto Risco (1.000€)
    - `turtle_pyramid`:    Turtle Trading com Piramidação até 4 Unidades — Alto Risco (1.000€)

    Architecture designed for Render Free Tier:
    - 1 shared market data fetch -> 6 strategy brains evaluated sequentially in memory
    - 1 deduplicated 5-minute open-position price fetch across all 6 bots (with auto-pyramiding)
    - Macro Traffic Light gating/sizing disabled (recorded only in entry_snapshot_json for audit)
    - Realistic 0.15% slippage+fees on every buy & sell + Real Opening Gap stop execution
    """

    def __init__(
        self,
        database: Database = default_db,
        notifier: Optional[NotificationService] = None,
    ):
        self.db = database
        self.notifier = notifier or (default_notifier if database is default_db else NotificationService(database))

    # ------------------------------------------------------------------
    # Config & Portfolio State Helpers (Multi-Bot Aware)
    # ------------------------------------------------------------------
    def get_config(self, bot_id: str = "minervini") -> dict[str, Any]:
        bid = validate_bot_id(bot_id)
        meta = BOT_META[bid]
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM bot_config WHERE bot_id = ?", (bid,)).fetchone()
            if not row:
                now = time.time()
                init_cap = float(meta.get("initial_capital_eur") or 500.0)
                max_pos = 6 if bid == "turtle_pyramid" else 7
                max_cr = 4 if bid == "turtle_pyramid" else 3
                max_pyr = 4 if bid == "turtle_pyramid" else 1
                max_tot_u = 12 if bid == "turtle_pyramid" else 7
                conn.execute(
                    """
                    INSERT OR IGNORE INTO bot_config (
                        bot_id, enabled, initial_capital_eur, cash_eur, max_positions, max_stop_pct,
                        slippage_fee_pct, trailing_ma_mode, partial_exit_pct, cooldown_days,
                        min_vcp_score, max_positions_per_sector, max_crypto_positions,
                        rsi2_threshold, connors_pure_no_stop, max_hold_days,
                        risk_per_unit_pct, max_pyramid_units, max_total_units, turtle_system_mode,
                        updated_at
                    ) VALUES (?, 0, ?, ?, ?, ?, 0.15, ?, ?, 5, ?, 2, ?, 10.0, 0, 0, 2.0, ?, ?, 'S1', ?)
                    """,
                    (
                        bid, init_cap, init_cap, max_pos, meta["default_max_stop_pct"],
                        meta["default_trailing_mode"], meta["default_partial_pct"],
                        meta["default_min_score"], max_cr, max_pyr, max_tot_u, now,
                    ),
                )
                row = conn.execute("SELECT * FROM bot_config WHERE bot_id = ?", (bid,)).fetchone()
            return dict(row)

    def get_all_configs(self) -> dict[str, dict[str, Any]]:
        return {bid: self.get_config(bid) for bid in BOT_IDS}

    def update_config(self, updates: dict[str, Any], bot_id: str = "minervini") -> dict[str, Any]:
        bid = validate_bot_id(bot_id)
        meta = BOT_META[bid]
        allowed = {
            "enabled",
            "slippage_fee_pct",
            "trailing_ma_mode",
            "partial_exit_pct",
            "max_stop_pct",
            "cooldown_days",
            "min_vcp_score",
            "max_positions",
            "max_positions_per_sector",
            "max_crypto_positions",
            "rsi2_threshold",
            "connors_pure_no_stop",
            "max_hold_days",
            "risk_per_unit_pct",
            "max_pyramid_units",
            "max_total_units",
            "turtle_system_mode",
        }
        clean: dict[str, Any] = {}
        for k, v in updates.items():
            if k not in allowed or v is None:
                continue
            if k == "enabled":
                clean[k] = 1 if bool(v) else 0
            elif k == "trailing_ma_mode":
                mode = str(v).upper()
                allowed_modes = meta["allowed_trailing_modes"]
                if mode not in allowed_modes:
                    raise ValueError(f"Modo de trailing inválido para {meta['short_label']} (usa {', '.join(allowed_modes)}).")
                clean[k] = mode
            elif k == "partial_exit_pct":
                clean[k] = round(min(max(float(v), 25.0), 100.0), 1)
            elif k == "slippage_fee_pct":
                clean[k] = round(min(max(float(v), 0.0), 2.0), 4)
            elif k == "max_stop_pct":
                min_stop = 5.0 if bid == "connors_rsi2" else 2.0
                clean[k] = round(min(max(float(v), min_stop), float(meta["max_stop_ceiling"])), 2)
            elif k == "cooldown_days":
                clean[k] = max(0, min(int(v), 30))
            elif k == "min_vcp_score":
                clean[k] = round(min(max(float(v), 30.0), 95.0), 1)
            elif k == "max_positions":
                clean[k] = max(1, min(int(v), 15))
            elif k == "max_positions_per_sector":
                clean[k] = max(1, min(int(v), 7))
            elif k == "max_crypto_positions":
                clean[k] = max(1, min(int(v), 7))
            elif k == "rsi2_threshold":
                clean[k] = round(min(max(float(v), 2.0), 15.0), 1)
            elif k == "connors_pure_no_stop":
                clean[k] = 1 if bool(v) else 0
            elif k == "max_hold_days":
                clean[k] = max(0, min(int(v), 60))
            elif k == "risk_per_unit_pct":
                clean[k] = round(min(max(float(v), 0.5), 5.0), 2)
            elif k == "max_pyramid_units":
                clean[k] = max(1, min(int(v), 4))
            elif k == "max_total_units":
                clean[k] = max(2, min(int(v), 24))
            elif k == "turtle_system_mode":
                tsm = str(v).strip().upper()
                if tsm not in ("S1", "S2", "S1_S2"):
                    raise ValueError("Modo Turtle inválido (usa S1, S2 ou S1_S2).")
                clean[k] = tsm
                if "trailing_ma_mode" not in updates and bid == "turtle_pyramid":
                    clean["trailing_ma_mode"] = "DONCHIAN20" if tsm == "S2" else "DONCHIAN10"

        if clean:
            self.get_config(bid)  # ensure seeded
            clean["updated_at"] = time.time()
            sets = ", ".join(f"{k} = ?" for k in clean)
            vals = list(clean.values()) + [bid]
            with self.db.connect() as conn:
                conn.execute(f"UPDATE bot_config SET {sets} WHERE bot_id = ?", vals)
                if "enabled" in clean:
                    state_txt = "LIGADO (Autónomo)" if clean["enabled"] else "PAUSADO"
                    self._insert_log(
                        conn,
                        bot_id=bid,
                        ticker="SYSTEM",
                        asset_type="stock",
                        decision="SYSTEM",
                        reason=f"Estado de {meta['short_label']} alterado para {state_txt}.",
                    )
            if self.db is default_db:
                cloud_backup_service.schedule_sync(f"bot_config_{bid}")
        return self.get_config(bid)

    def toggle_all_bots(self, enabled: bool) -> dict[str, Any]:
        for bid in BOT_IDS:
            self.update_config({"enabled": bool(enabled)}, bot_id=bid)
        return self.get_arena_dashboard()

    def reset_portfolio(self, initial_capital_eur: Optional[float] = None, bot_id: str = "minervini") -> dict[str, Any]:
        bid = validate_bot_id(bot_id)
        self.get_config(bid)
        default_cap = float(BOT_META[bid].get("initial_capital_eur") or 500.0)
        cap = round(max(float(initial_capital_eur if initial_capital_eur is not None else default_cap), 50.0), 2)
        now = time.time()
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM bot_positions WHERE bot_id = ?", (bid,))
            conn.execute("DELETE FROM bot_trades_history WHERE bot_id = ?", (bid,))
            conn.execute("DELETE FROM bot_equity_history WHERE bot_id = ?", (bid,))
            conn.execute("DELETE FROM bot_decision_log WHERE bot_id = ?", (bid,))
            conn.execute(
                """
                UPDATE bot_config
                SET initial_capital_eur = ?, cash_eur = ?, last_cycle_at = NULL,
                    last_stock_cycle_at = NULL, last_crypto_cycle_at = NULL,
                    last_monitor_at = NULL, updated_at = ?
                WHERE bot_id = ?
                """,
                (cap, cap, now, bid),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO bot_equity_history
                (bot_id, date, equity_eur, cash_eur, invested_eur, open_positions, cumulative_pnl_eur, updated_at)
                VALUES (?, ?, ?, ?, 0.0, 0, 0.0, ?)
                """,
                (bid, today_str, cap, cap, now),
            )
            self._insert_log(
                conn,
                bot_id=bid,
                ticker="SYSTEM",
                asset_type="stock",
                decision="SYSTEM",
                reason=f"Carteira de {BOT_META[bid]['short_label']} reiniciada com {cap:.2f}€ de capital fictício.",
            )
        if self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_reset_{bid}")
        return self.get_dashboard(bot_id=bid)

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
        bot_id: str = "minervini",
    ) -> None:
        conn.execute(
            """
            INSERT INTO bot_decision_log (
                bot_id, ticker, asset_type, decision, reason, macro_regime,
                price, pivot_price, technical_stop_pct, vcp_score, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bot_id,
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
        bot_id: str,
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
        """Deduplicates identical rejections per (bot_id, ticker, reason) within 45 minutes."""
        now = time.time()
        with self.db.connect() as conn:
            recent = conn.execute(
                """
                SELECT id FROM bot_decision_log
                WHERE bot_id = ? AND ticker = ? AND decision = 'REJECTED' AND reason = ? AND created_at >= ?
                LIMIT 1
                """,
                (bot_id, ticker, reason, now - 2700),
            ).fetchone()
            if recent:
                return
            self._insert_log(
                conn,
                bot_id=bot_id,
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

    def _compute_equity_snapshot(self, conn, bot_id: str = "minervini") -> tuple[float, float, float, int]:
        cfg = dict(conn.execute("SELECT * FROM bot_config WHERE bot_id = ?", (bot_id,)).fetchone())
        cash = float(cfg["cash_eur"])
        open_rows = conn.execute("SELECT * FROM bot_positions WHERE bot_id = ?", (bot_id,)).fetchall()
        invested = 0.0
        for r in open_rows:
            fx = max(float(r["fx_rate_eurusd"] or 1.0), 0.1)
            invested += (float(r["quantity"]) * float(r["current_price"])) / fx
        equity = round(cash + invested, 2)
        return equity, round(cash, 2), round(invested, 2), len(open_rows)

    def _record_daily_equity(self, conn, bot_id: str = "minervini") -> float:
        cfg = dict(conn.execute("SELECT * FROM bot_config WHERE bot_id = ?", (bot_id,)).fetchone())
        equity, cash, invested, open_cnt = self._compute_equity_snapshot(conn, bot_id=bot_id)
        cum_pnl = round(equity - float(cfg["initial_capital_eur"]), 2)
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        conn.execute(
            """
            INSERT INTO bot_equity_history
            (bot_id, date, equity_eur, cash_eur, invested_eur, open_positions, cumulative_pnl_eur, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bot_id, date) DO UPDATE SET
                equity_eur = excluded.equity_eur,
                cash_eur = excluded.cash_eur,
                invested_eur = excluded.invested_eur,
                open_positions = excluded.open_positions,
                cumulative_pnl_eur = excluded.cumulative_pnl_eur,
                updated_at = excluded.updated_at
            """,
            (bot_id, today_str, equity, cash, invested, open_cnt, cum_pnl, time.time()),
        )
        return equity

    def _is_in_cooldown(self, conn, bot_id: str, ticker: str, cooldown_days: int) -> tuple[bool, float]:
        if cooldown_days <= 0:
            return False, 0.0
        cutoff = time.time() - (cooldown_days * 86400.0)
        row = conn.execute(
            """
            SELECT closed_at FROM bot_trades_history
            WHERE bot_id = ? AND ticker = ? AND exit_type IN ('STOP_LOSS', 'STOP_LOSS_GAP') AND closed_at >= ?
            ORDER BY closed_at DESC LIMIT 1
            """,
            (bot_id, ticker, cutoff),
        ).fetchone()
        if not row:
            return False, 0.0
        rem_days = max(0.1, ((float(row["closed_at"]) + cooldown_days * 86400.0) - time.time()) / 86400.0)
        return True, round(rem_days, 1)

    # ------------------------------------------------------------------
    # Sizing, Qualification, Priority Ranking & Diversification Engine
    # ------------------------------------------------------------------
    def _allocation_for_position(self, equity_eur: float, cash_eur: float, max_positions: int) -> float:
        """Fixed 1/N allocation (~14.2% for 7 positions), completely independent of macro traffic light."""
        base_slot = equity_eur / max(max_positions, 1)
        return round(min(base_slot, cash_eur), 2)

    def _allocation_for_turtle_unit(
        self,
        equity_eur: float,
        cash_eur: float,
        entry_price: float,
        entry_atr: float,
        risk_per_unit_pct: float = 2.0,
    ) -> float:
        """
        Authentic Turtle volatility unit sizing:
            Unit EUR = (Equity * (risk_per_unit_pct / 100)) / ((2 * N) / entry_price)
        Capped at 15% of Equity per individual unit (~150€ on 1.000€) and available cash;
        minimum 10.00€ (returns 0.0 if below minimum).
        """
        if equity_eur <= 0 or cash_eur < 10.0 or entry_price <= 0 or entry_atr <= 0:
            return 0.0
        stop_dist_frac = (2.0 * entry_atr) / entry_price
        if stop_dist_frac <= 1e-6:
            return 0.0
        risk_eur = equity_eur * (max(0.5, min(float(risk_per_unit_pct), 5.0)) / 100.0)
        raw_unit_eur = risk_eur / stop_dist_frac
        cap_unit_eur = equity_eur * 0.15
        unit_eur = round(min(raw_unit_eur, cap_unit_eur, cash_eur), 2)
        return unit_eur if unit_eur >= 10.0 else 0.0

    def _execute_qualified_candidate(
        self,
        q: dict[str, Any],
        fx_rate_eurusd: float,
        cfg: dict[str, Any],
        ranked_mode: bool = False,
    ) -> dict[str, Any]:
        """Atomically checks diversification/unit limits for `bot_id`, opens trade with slippage, and notifies Telegram."""
        bid = q["bot_id"]
        meta = BOT_META[bid]
        ticker = q["ticker"]
        asset_type = q["asset_type"]
        setup_type = q.get("setup_type") or "VCP"
        macro_regime = q.get("macro_regime") or ""
        score = float(q["score"])
        raw_price = float(q["raw_price"])
        effective_entry = float(q["effective_entry"])
        pivot = float(q["pivot"])
        real_stop_price = float(q["real_stop_price"])
        real_risk_pct = float(q["real_risk_pct"])
        target_r_mult = float(q.get("target_r_multiple") or 2.0)
        sector = q["sector"]
        sector_rank = q["sector_rank"]
        priority_score = float(q["priority_score"])
        priority_breakdown = q["priority_breakdown"]
        entry_reason = q["entry_reason"]
        snapshot = dict(q["snapshot"] or {})

        slip = float(cfg["slippage_fee_pct"]) / 100.0
        max_pos = int(cfg["max_positions"])
        max_per_sector = int(cfg.get("max_positions_per_sector") or 2)
        max_crypto = int(cfg.get("max_crypto_positions") or (4 if bid == "turtle_pyramid" else 3))

        entry_atr = float(q.get("entry_atr") or 0.0)
        max_pyr_units = (
            max(1, min(4, int(q.get("max_pyramid_units") or cfg.get("max_pyramid_units") or 4)))
            if bid == "turtle_pyramid"
            else 1
        )
        donchian_sys = int(q.get("donchian_system") or 1)
        max_total_units = int(cfg.get("max_total_units") or 12) if bid == "turtle_pyramid" else max_pos

        currency = "EUR" if ticker.endswith(EU_SUFFIXES) else "USD"
        fx = 1.0 if currency == "EUR" else max(float(fx_rate_eurusd or 1.08), 0.1)

        with self.db.connect() as conn:
            if conn.execute("SELECT id FROM bot_positions WHERE bot_id = ? AND ticker = ?", (bid, ticker)).fetchone():
                return {"status": "skipped", "ticker": ticker, "reason": "Já existe posição aberta."}

            equity_eur, cash_eur, _, open_cnt = self._compute_equity_snapshot(conn, bot_id=bid)
            open_rows = conn.execute(
                "SELECT asset_type, sector, COALESCE(pyramid_units, 1) AS pyramid_units FROM bot_positions WHERE bot_id = ?",
                (bid,),
            ).fetchall()
            open_crypto = sum(1 for r in open_rows if r["asset_type"] == "crypto")
            open_same_sector = sum(1 for r in open_rows if (r["sector"] or "Outro") == sector)
            total_open_units = sum(int(r["pyramid_units"] or 1) for r in open_rows)
            open_crypto_units = sum(int(r["pyramid_units"] or 1) for r in open_rows if r["asset_type"] == "crypto")
            open_sector_units = sum(int(r["pyramid_units"] or 1) for r in open_rows if (r["sector"] or "Outro") == sector)

            def _reject_limit(detail_suffix: str) -> dict[str, Any]:
                if ranked_mode:
                    reason = (
                        f"Superado no Ranking (Score {priority_score:.1f}) / "
                        f"Limite de posições ou setor atingido — {detail_suffix}"
                    )
                else:
                    reason = detail_suffix
                self._insert_log(
                    conn,
                    bot_id=bid,
                    ticker=ticker,
                    asset_type=asset_type,
                    decision="REJECTED",
                    reason=reason,
                    macro_regime=macro_regime,
                    price=raw_price,
                    pivot_price=pivot,
                    technical_stop_pct=real_risk_pct,
                    vcp_score=score,
                    details={
                        "setup_type": setup_type,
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

            if bid == "turtle_pyramid":
                max_sector_units = max_per_sector * 3  # 2 ativos / 6 unidades por setor
                max_crypto_units = max_crypto * 2      # 4 ativos / 8 unidades em cripto
                if total_open_units >= max_total_units:
                    return _reject_limit(f"Limite global de {max_total_units} unidades Turtle atingido ({total_open_units}/{max_total_units}).")
                if asset_type == "crypto" and open_crypto_units >= max_crypto_units:
                    return _reject_limit(f"Limite de {max_crypto_units} unidades em Cripto atingido ({open_crypto_units}/{max_crypto_units}).")
                if sector != "Outro" and open_sector_units >= max_sector_units:
                    return _reject_limit(f"Limite de {max_sector_units} unidades no setor {sector} atingido ({open_sector_units}/{max_sector_units}).")

                risk_unit_pct = float(cfg.get("risk_per_unit_pct") or 2.0)
                alloc_eur = self._allocation_for_turtle_unit(equity_eur, cash_eur, effective_entry, entry_atr, risk_unit_pct)
                if alloc_eur < 10.0:
                    reason = f"Saldo disponível insuficiente ({cash_eur:.2f}€) para 1 Unidade Turtle (mín. 10,00€)."
                    self._insert_log(conn, ticker, asset_type, "REJECTED", reason, macro_regime, raw_price, pivot, real_risk_pct, score, bot_id=bid)
                    return {"status": "rejected", "ticker": ticker, "reason": reason}
            else:
                alloc_eur = self._allocation_for_position(equity_eur, cash_eur, max_pos)
                if alloc_eur < 5.0:
                    reason = f"Saldo disponível insuficiente ({cash_eur:.2f}€) para abrir posição."
                    self._insert_log(conn, ticker, asset_type, "REJECTED", reason, macro_regime, raw_price, pivot, real_risk_pct, score, bot_id=bid)
                    return {"status": "rejected", "ticker": ticker, "reason": reason}

            quantity = round((alloc_eur * fx) / effective_entry, 6)
            entry_fee_eur = round(alloc_eur - ((quantity * raw_price) / fx), 4)
            entry_fee_eur = max(entry_fee_eur, round(alloc_eur * slip, 4))

            if bid == "connors_rsi2" and real_stop_price <= 0:
                risk_per_unit = max(effective_entry * 0.12, 1e-6)
            else:
                risk_per_unit = max(effective_entry - real_stop_price, 1e-6)

            if q.get("target_override") is not None:
                target_price = round(float(q["target_override"]), 6)
            elif bid == "institucional":
                # Classic O'Neil partial target = min(+20%, 2.5R)
                target_price = round(min(effective_entry * 1.20, effective_entry + target_r_mult * risk_per_unit), 6)
            else:
                target_price = round(effective_entry + target_r_mult * risk_per_unit, 6)

            breakeven_px = round(effective_entry * (1.0 + slip), 6)
            initial_risk_eur = round((quantity * risk_per_unit) / fx, 2)

            now = time.time()
            now_iso = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            trailing_ma_init = None
            if bid == "connors_rsi2":
                trailing_ma_init = snapshot.get("sma5")
            elif bid == "turtle_pyramid":
                trailing_ma_init = snapshot.get("exit_channel_level")
                snapshot["pyramid_history"] = [
                    {
                        "unit": 1,
                        "price": effective_entry,
                        "raw_price": raw_price,
                        "allocated_eur": alloc_eur,
                        "quantity": quantity,
                        "avg_entry_after": effective_entry,
                        "stop_after": real_stop_price,
                        "at": now_iso,
                    }
                ]

            cur = conn.execute(
                """
                INSERT INTO bot_positions (
                    bot_id, ticker, asset_type, setup_type, currency, fx_rate_eurusd,
                    entry_price, raw_entry_price, entry_cost_eur, fees_eur,
                    quantity, initial_quantity, allocated_eur,
                    initial_stop_price, current_stop_price, initial_risk_pct, initial_risk_eur,
                    target_2r_price, current_price, partial_2r_taken,
                    breakeven_price, trailing_ma_value, hold_8w_rule_active, consecutive_ma_closes_below, last_trailing_check_date,
                    pyramid_units, max_pyramid_units, entry_atr, last_add_price, donchian_system,
                    unrealized_pnl_eur, unrealized_pnl_pct,
                    vcp_score, priority_score, sector, macro_regime, entry_reason, entry_snapshot_json,
                    opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, 0, '', 1, ?, ?, ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bid, ticker, asset_type, setup_type, currency, fx,
                    effective_entry, raw_price, alloc_eur, entry_fee_eur,
                    quantity, quantity, alloc_eur,
                    real_stop_price, real_stop_price, real_risk_pct, initial_risk_eur,
                    target_price, raw_price,
                    breakeven_px, trailing_ma_init,
                    max_pyr_units, entry_atr, effective_entry, donchian_sys,
                    score, priority_score, sector, macro_regime, entry_reason, json.dumps(snapshot, default=str),
                    now, now,
                ),
            )
            pos_id = cur.lastrowid
            new_cash = round(cash_eur - alloc_eur, 2)
            conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE bot_id = ?", (new_cash, now, bid))
            self._insert_log(
                conn,
                bot_id=bid,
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
                    "setup_type": setup_type,
                    "allocated_eur": alloc_eur,
                    "quantity": quantity,
                    "stop": real_stop_price,
                    "target_2r": target_price,
                    "sector": sector,
                    "priority_score": priority_score,
                    "priority_breakdown": priority_breakdown,
                    "pyramid_units": 1,
                    "max_pyramid_units": max_pyr_units,
                    "entry_atr": entry_atr,
                },
            )
            self._record_daily_equity(conn, bot_id=bid)
            pos_dict = dict(conn.execute("SELECT * FROM bot_positions WHERE id = ?", (pos_id,)).fetchone())

        mkt_label = "Cripto" if asset_type == "crypto" else "Ação"
        if bid == "connors_rsi2":
            tg_title = f"🩸 [CONNORS RSI2] COMPRA (PÂNICO): {ticker}"
            stop_line = (
                "Stop-Loss: DESATIVADO (Modo Connors Puro)"
                if real_stop_price <= 0
                else f"Stop Catástrofe: {_fmt_px(real_stop_price)} (-{real_risk_pct:.1f}% | risco -{initial_risk_eur:.2f}€)"
            )
            tg_msg = (
                f"Estratégia: {meta['label']} (Alto Risco · 1.000€)\n"
                f"Mercado: {mkt_label} ({currency}) | Setor: {sector}\n"
                f"Entrada (c/ {cfg['slippage_fee_pct']}% slippage): {_fmt_px(effective_entry)} {currency}\n"
                f"Valor Alocado: {alloc_eur:.2f}€ ({quantity:.4f} un. | 1/{max_pos})\n"
                f"RSI(2): {snapshot.get('rsi2')} | SMA 5 Alvo: {_fmt_px(target_price)} | SMA 200: {_fmt_px(float(snapshot.get('sma200') or 0))}\n"
                f"{stop_line}\n"
                f"Priority Score: {priority_score:.1f}/100 | VADER (auditoria): {snapshot.get('vader_score', 0):+.2f}\n"
                f"Motivo: {entry_reason}"
            )
        elif bid == "turtle_pyramid":
            tg_title = f"🐢 [TURTLE] COMPRA (1/{max_pyr_units}): {ticker}"
            dl_days = 20 if donchian_sys == 2 else 10
            next_add = round(effective_entry + 0.5 * entry_atr, 6)
            tg_msg = (
                f"Estratégia: {meta['label']} — Sistema S{donchian_sys} (Alto Risco · 1.000€)\n"
                f"Mercado: {mkt_label} ({currency}) | Setor: {sector}\n"
                f"Unidade 1/{max_pyr_units} (c/ {cfg['slippage_fee_pct']}% slippage): {_fmt_px(effective_entry)} {currency}\n"
                f"Valor Alocado: {alloc_eur:.2f}€ ({quantity:.4f} un. | N=ATR20={_fmt_px(entry_atr)})\n"
                f"Stop Conjunto (2N): {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}% | risco -{initial_risk_eur:.2f}€)\n"
                f"Próxima Piramidação (+0.5N): {_fmt_px(next_add)} | Saída: Fecho < Donchian {dl_days}d\n"
                f"Priority Score: {priority_score:.1f}/100\n"
                f"Motivo: {entry_reason}"
            )
        else:
            tg_title = f"{meta['emoji']} {meta['tg_prefix']} COMPRA ({setup_type}): {ticker}"
            target_lbl = "Alvo Parcial (+20%/2.5R)" if bid == "institucional" else "Alvo Parcial 2R"
            tg_msg = (
                f"Estratégia: {meta['label']} ({setup_type})\n"
                f"Mercado: {mkt_label} ({currency}) | Setor: {sector}\n"
                f"Entrada (c/ {cfg['slippage_fee_pct']}% slippage): {_fmt_px(effective_entry)} {currency}\n"
                f"Valor Alocado: {alloc_eur:.2f}€ ({quantity:.4f} un. | 1/{max_pos})\n"
                f"Stop Técnico: {_fmt_px(real_stop_price)} (-{real_risk_pct:.2f}% | risco -{initial_risk_eur:.2f}€)\n"
                f"{target_lbl}: {_fmt_px(target_price)}\n"
                f"Priority Score: {priority_score:.1f}/100 | Score Base: {score:.1f}/100\n"
                f"Motivo: {entry_reason}"
            )
        self.notifier.dispatch(
            title=tg_title,
            message=tg_msg,
            level="success",
            category="BOT_BUY",
            ticker=ticker,
            persist_alert=True,
        )
        if self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_buy_{bid}_{ticker}")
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
        bot_id: str = "minervini",
        benchmark_df: Optional[pd.DataFrame] = None,
        institutional_override: Optional[dict[str, Any]] = None,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Evaluates and executes a single candidate for `bot_id` (100% backward compatible)."""
        bid = validate_bot_id(bot_id)
        cfg = self.get_config(bid)
        ticker = str(candidate["ticker"]).upper()
        asset_type = candidate.get("asset_type") or ("crypto" if is_crypto_ticker(ticker) else "stock")
        macro_audit = normalize_macro_regime(macro_light)

        # Check duplicate open & cooldown for this specific bot_id
        with self.db.connect() as conn:
            if conn.execute("SELECT id FROM bot_positions WHERE bot_id = ? AND ticker = ?", (bid, ticker)).fetchone():
                return {"status": "skipped", "ticker": ticker, "reason": "Já existe posição aberta."}
            in_cd, rem_days = self._is_in_cooldown(conn, bid, ticker, int(cfg["cooldown_days"]))
            if in_cd:
                reason = f"Cooldown ativo: Stop-Loss recente neste ativo (faltam {rem_days}d de {cfg['cooldown_days']}d)."
                self._insert_log(
                    conn, ticker, asset_type, "REJECTED", reason, macro_audit,
                    float(candidate.get("price") or 0), None, None, float(candidate.get("score") or 0), bot_id=bid,
                )
                return {"status": "rejected", "ticker": ticker, "reason": reason}

        proj_vol = projected_vol_override
        if proj_vol is None:
            if ohlcv_df is not None and not ohlcv_df.empty:
                dcr_info = compute_dcr_and_volume_runrate(ohlcv_df, ticker=ticker, asset_type=asset_type)
                proj_vol = dcr_info.get("projected_volume_ratio")
            if proj_vol is None:
                proj_vol = (candidate.get("vcp") or {}).get("breakout_volume_ratio")
        proj_vol_val = float(proj_vol or 0.0)

        us_ranks, cr_ranks = extract_sector_rankings(macro_overview)

        def _get_fund(tk: str):
            if fundamentals_override is not None:
                return fundamentals_override
            f, _ = get_fundamentals_and_earnings(tk, force_refresh=False)
            return f

        def _get_news(tk: str, cname: Optional[str]):
            if news_override is not None:
                return news_override
            return get_asset_news(tk, company_name=cname, limit=8, force_refresh=False)

        def _get_inst(tk: str):
            if institutional_override is not None:
                return institutional_override
            return fetch_institutional_and_quarterly(tk, force_refresh=False)

        q = qualify_candidate_for_bot(
            bot_id=bid,
            candidate=candidate,
            cfg=cfg,
            ohlcv_df=ohlcv_df,
            benchmark_df=benchmark_df,
            projected_vol_val=proj_vol_val,
            get_fundamentals_fn=_get_fund,
            get_news_fn=_get_news,
            get_institutional_fn=_get_inst,
            us_sector_ranks=us_ranks,
            crypto_sector_ranks=cr_ranks,
            macro_regime_audit=macro_audit,
            now_utc=now_utc,
        )
        if q["status"] == "rejected":
            self._log_rejection_dedup(
                bot_id=bid,
                ticker=ticker,
                asset_type=asset_type,
                reason=q["reason"],
                macro_regime=macro_audit,
                price=q.get("price"),
                pivot_price=q.get("pivot_price") if q.get("pivot_price") is not None else q.get("pivot"),
                technical_stop_pct=q.get("technical_stop_pct") if q.get("technical_stop_pct") is not None else q.get("risk_pct"),
                vcp_score=q.get("vcp_score") if q.get("vcp_score") is not None else q.get("score"),
            )
            return q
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
        bot_id: str = "minervini",
        benchmark_map: Optional[dict[str, pd.DataFrame]] = None,
        institutional_map: Optional[dict[str, dict[str, Any]]] = None,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """
        2-Phase Priority Ranking & Diversification Engine for one `bot_id` (zero alphabetical bias).
        Accepts shared in-memory caches (`ohlcv_map`, `fundamentals_map`, `news_map`, `institutional_map`, `benchmark_map`)
        so all 4 bots share 1 single network fetch on Render Free Tier!
        """
        bid = validate_bot_id(bot_id)
        cfg = self.get_config(bid)
        us_ranks, cr_ranks = extract_sector_rankings(macro_overview)
        macro_audit = normalize_macro_regime(macro_light)

        # Mutable shared caches (if caller passes dicts, we populate them in-place so sibling bots reuse them!)
        fund_cache = fundamentals_map if fundamentals_map is not None else {}
        news_cache = news_map if news_map is not None else {}
        inst_cache = institutional_map if institutional_map is not None else {}
        vol_cache = projected_vol_map if projected_vol_map is not None else {}

        def _get_fund(tk: str):
            if tk not in fund_cache:
                f, _ = get_fundamentals_and_earnings(tk, force_refresh=False)
                fund_cache[tk] = f
            return fund_cache[tk]

        def _get_news(tk: str, cname: Optional[str]):
            if tk not in news_cache:
                news_cache[tk] = get_asset_news(tk, company_name=cname, limit=8, force_refresh=False)
            return news_cache[tk]

        def _get_inst(tk: str):
            if tk not in inst_cache:
                inst_cache[tk] = fetch_institutional_and_quarterly(tk, force_refresh=False)
            return inst_cache[tk]

        qualified: list[dict[str, Any]] = []
        rejected_count = 0

        for cand in candidates:
            tk = str(cand.get("ticker") or "").upper()
            if not tk:
                continue
            atype = cand.get("asset_type") or ("crypto" if is_crypto_ticker(tk) else "stock")

            # Fast DB gate: already open or cooldown for this specific bot_id
            with self.db.connect() as conn:
                if conn.execute("SELECT id FROM bot_positions WHERE bot_id = ? AND ticker = ?", (bid, tk)).fetchone():
                    continue
                in_cd, rem_days = self._is_in_cooldown(conn, bid, tk, int(cfg["cooldown_days"]))
                if in_cd:
                    reason = f"Cooldown ativo: Stop-Loss recente neste ativo (faltam {rem_days}d de {cfg['cooldown_days']}d)."
                    self._insert_log(
                        conn, tk, atype, "REJECTED", reason, macro_audit,
                        float(cand.get("price") or 0), None, None, float(cand.get("score") or 0), bot_id=bid,
                    )
                    rejected_count += 1
                    continue

            df = (ohlcv_map or {}).get(tk)
            if df is None and ohlcv_map is None:
                df, _, _ = get_ohlcv(tk, period="15mo", force_refresh=False)

            if tk not in vol_cache:
                pv = None
                if df is not None and not df.empty:
                    pv = compute_dcr_and_volume_runrate(df, ticker=tk, asset_type=atype).get("projected_volume_ratio")
                if pv is None:
                    pv = (cand.get("vcp") or {}).get("breakout_volume_ratio")
                vol_cache[tk] = float(pv or 0.0)
            proj_vol_val = float(vol_cache[tk])

            # BTC-USD is benchmarked against SPY (never against itself, which forces Mansfield RS = 0.0!)
            bench_tk = "SPY" if (atype != "crypto" or tk == "BTC-USD") else "BTC-USD"
            bench_df = (benchmark_map or {}).get(bench_tk)

            q = qualify_candidate_for_bot(
                bot_id=bid,
                candidate=cand,
                cfg=cfg,
                ohlcv_df=df,
                benchmark_df=bench_df,
                projected_vol_val=proj_vol_val,
                get_fundamentals_fn=_get_fund,
                get_news_fn=_get_news,
                get_institutional_fn=_get_inst,
                us_sector_ranks=us_ranks,
                crypto_sector_ranks=cr_ranks,
                macro_regime_audit=macro_audit,
                now_utc=now_utc,
            )
            if q["status"] == "qualified":
                qualified.append(q)
            elif q["status"] == "rejected":
                self._log_rejection_dedup(
                    bot_id=bid,
                    ticker=tk,
                    asset_type=atype,
                    reason=q["reason"],
                    macro_regime=macro_audit,
                    price=q.get("price"),
                    pivot_price=q.get("pivot_price") if q.get("pivot_price") is not None else q.get("pivot"),
                    technical_stop_pct=q.get("technical_stop_pct") if q.get("technical_stop_pct") is not None else q.get("risk_pct"),
                    vcp_score=q.get("vcp_score") if q.get("vcp_score") is not None else q.get("score"),
                )
                rejected_count += 1

        # Rank ALL qualified candidates strictly by Priority Score DESC (zero alphabetical bias!)
        qualified.sort(key=lambda item: (-item["priority_score"], -item["score"], item["ticker"]))

        opened: list[dict[str, Any]] = []
        ranking_summary: list[dict[str, Any]] = []

        for rank_idx, q in enumerate(qualified, start=1):
            res = self._execute_qualified_candidate(q, fx_rate_eurusd=fx_rate_eurusd, cfg=cfg, ranked_mode=True)
            ranking_summary.append(
                {
                    "rank": rank_idx,
                    "ticker": q["ticker"],
                    "setup_type": q["setup_type"],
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
            "bot_id": bid,
            "opened": opened,
            "rejected": rejected_count,
            "qualified_count": len(qualified),
            "ranking": ranking_summary,
        }

    # ------------------------------------------------------------------
    # Unified 5-Min Active Position Monitor (1 Deduplicated Fetch Across All 6 Bots)
    # ------------------------------------------------------------------
    def monitor_open_positions(
        self,
        asset_filter: Optional[str] = None,
        market_overrides: Optional[dict[str, dict[str, Any]]] = None,
        force_refresh: bool = False,
        respect_market_hours: bool = False,
        now_utc: Optional[datetime] = None,
        bot_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Monitors open positions for `bot_id` or ALL 6 bots at once (fetching each unique ticker ONCE!).
        Applies each bot's authentic exit & pyramiding strategy:
        - All bots (except Connors Pure No-Stop): Real Gap Stop-Loss (`STOP_LOSS_GAP`) & Stop-Loss
        - `minervini`:         50% Partial at 2.0R + Breakeven -> Daily close < EMA10 / SMA20
        - `qullamaggie`:       50% Partial at 2.0R OR after 4 sessions if >= 1.5R + BE -> Daily close < SMA10 / SMA20
        - `institucional`:     8-Week Hold Rule (+20% within 15 biz days -> BE & hold 8w / SMA50) OR 50% at min(+20%, 2.5R) + BE -> 2 consecutive closes < EMA10 or < SMA50
        - `weinstein_squeeze`: 50% Partial at 2.0R + Breakeven -> Daily close < SMA50 / SMA150 / AVWAP OR Stage 3/4
        - `connors_rsi2`:      NO 2R partial! 100% close on daily close > SMA 5 (`CONNORS_SMA5_EXIT`), optional catastrophe stop (-12% or Pure No-Stop), optional `max_hold_days` Time Stop
        - `turtle_pyramid`:    NO 2R partial! Auto-pyramids up to 4 units at every +0.5N (ratchets joint stop to max(stop, add_px - 2N), caps at 12 total / 6 sector / 8 crypto units), 100% exit on 2N stop or daily close < Donchian Low 10/20
        """
        now_dt = now_utc or datetime.now(timezone.utc)
        now_ts = time.time()
        us_open = is_us_stock_market_hours_lisbon(now_dt)
        us_post_close = is_us_post_close_window_lisbon(now_dt)

        target_bots = [validate_bot_id(bot_id)] if bot_id else list(BOT_IDS)
        configs = {bid: self.get_config(bid) for bid in target_bots}

        with self.db.connect() as conn:
            placeholders = ", ".join("?" for _ in target_bots)
            params: list[Any] = list(target_bots)
            sql = f"SELECT * FROM bot_positions WHERE bot_id IN ({placeholders})"
            if asset_filter in ("stock", "crypto"):
                sql += " AND asset_type = ?"
                params.append(asset_filter)
            positions = [dict(r) for r in conn.execute(sql, params).fetchall()]

        if not positions:
            with self.db.connect() as conn:
                for bid in target_bots:
                    conn.execute("UPDATE bot_config SET last_monitor_at = ? WHERE bot_id = ?", (now_ts, bid))
                    self._record_daily_equity(conn, bot_id=bid)
            return {"checked": 0, "partials": [], "pyramids": [], "closed": [], "hold_8w_activated": [], "warnings": []}

        # Deduplicate tickers across ALL 6 bots so each unique ticker is fetched ONCE!
        unique_tickers: dict[str, str] = {}
        for pos in positions:
            tk = pos["ticker"]
            atype = pos["asset_type"]
            if respect_market_hours and atype == "stock" and not (us_open or us_post_close):
                continue
            unique_tickers[tk] = atype

        snapshots: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []

        # Fetch missing tickers via batch OHLCV (15mo so SMA150, SMA200, AVWAP, Donchian 10/20 are exact!)
        to_fetch = [tk for tk in unique_tickers.keys() if not (market_overrides and tk in market_overrides)]
        fetched_dfs: dict[str, pd.DataFrame] = {}
        if to_fetch:
            fetched_dfs, _, w = get_batch_ohlcv(to_fetch, period="15mo", force_refresh=force_refresh)
            warnings.extend(w[:3])

        today_utc_str = now_dt.strftime("%Y-%m-%d")
        today_ny_str = now_dt.astimezone(NY_TZ).strftime("%Y-%m-%d")
        us_closed_today = is_us_after_regular_close_today(now_dt)

        for tk, atype in unique_tickers.items():
            if market_overrides and tk in market_overrides:
                snapshots[tk] = market_overrides[tk]
                continue

            df = fetched_dfs.get(tk)
            if df is None or df.empty:
                continue

            closes = df["close"].astype(float)
            lows = df["low"].astype(float)
            last = df.iloc[-1]
            last_date = str(last["date"])[:10]

            sma5_s = closes.rolling(5).mean()
            ema10_s = closes.ewm(span=10, adjust=False).mean()
            sma10_s = closes.rolling(10).mean()
            sma20_s = closes.rolling(20).mean()
            sma50_s = closes.rolling(50).mean()
            sma150_s = closes.rolling(150).mean()
            avwap_info = compute_anchored_vwaps(df) if len(df) >= 20 else {}
            avwap_pts = avwap_info.get("swing_low") or avwap_info.get("ytd") or []
            avwap_latest = float(avwap_pts[-1]["value"]) if avwap_pts else None
            avwap_prev = float(avwap_pts[-2]["value"]) if len(avwap_pts) >= 2 else avwap_latest

            if atype == "crypto":
                completed_idx = -2 if (last_date == today_utc_str and len(df) >= 2) else -1
            else:
                # Native America/New_York close check (> 16:00 ET, or > 13:00 ET on half-days)
                completed_idx = -2 if (not us_closed_today and last_date == today_ny_str and len(df) >= 2) else -1

            def _at(series: pd.Series, idx: int) -> Optional[float]:
                try:
                    val = series.iloc[idx]
                    if pd.isna(val):
                        return None
                    fv = float(val)
                    return round(fv, 6) if abs(fv) >= 0.01 else round(fv, 10)
                except Exception:
                    return None

            def _r_px(v: float) -> float:
                fv = float(v)
                return round(fv, 6) if abs(fv) >= 0.01 else round(fv, 10)

            # Donchian Low 10 & 20 strictly excluding the evaluated bar (authentic Turtle exit channel!)
            c_pos = len(df) + completed_idx if completed_idx < 0 else completed_idx
            comp_dl10 = _r_px(lows.iloc[c_pos - 10 : c_pos].min()) if c_pos >= 10 else None
            comp_dl20 = _r_px(lows.iloc[c_pos - 20 : c_pos].min()) if c_pos >= 20 else None
            latest_dl10 = _r_px(lows.iloc[-11:-1].min()) if len(lows) >= 11 else (_r_px(lows.iloc[-10:].min()) if len(lows) >= 10 else None)
            latest_dl20 = _r_px(lows.iloc[-21:-1].min()) if len(lows) >= 21 else (_r_px(lows.iloc[-20:].min()) if len(lows) >= 20 else None)

            comp_sma150 = _at(sma150_s, completed_idx)
            prev_sma150 = _at(sma150_s, completed_idx - 20) if len(df) >= 175 else None
            sma150_slope = (
                round(((comp_sma150 - prev_sma150) / prev_sma150) * 100.0, 2)
                if (comp_sma150 and prev_sma150 and prev_sma150 > 0)
                else 0.0
            )
            comp_avwap = avwap_prev if completed_idx == -2 else avwap_latest

            comp_ma_map = {
                "SMA5": _at(sma5_s, completed_idx),
                "EMA10": _at(ema10_s, completed_idx),
                "EMA10_2D": _at(ema10_s, completed_idx),
                "SMA10": _at(sma10_s, completed_idx),
                "SMA20": _at(sma20_s, completed_idx),
                "SMA50": _at(sma50_s, completed_idx),
                "SMA150": comp_sma150,
                "AVWAP": _r_px(comp_avwap) if comp_avwap is not None else None,
                "DONCHIAN10": comp_dl10,
                "DONCHIAN20": comp_dl20,
            }
            latest_ma_map = {
                "SMA5": _at(sma5_s, -1),
                "EMA10": _at(ema10_s, -1),
                "EMA10_2D": _at(ema10_s, -1),
                "SMA10": _at(sma10_s, -1),
                "SMA20": _at(sma20_s, -1),
                "SMA50": _at(sma50_s, -1),
                "SMA150": _at(sma150_s, -1),
                "AVWAP": _r_px(avwap_latest) if avwap_latest is not None else None,
                "DONCHIAN10": latest_dl10,
                "DONCHIAN20": latest_dl20,
            }

            snapshots[tk] = {
                "open": float(last["open"]),
                "high": float(last["high"]),
                "low": float(last["low"]),
                "close": float(last["close"]),
                "bar_date": last_date,
                "completed_close": float(closes.iloc[completed_idx]),
                "completed_date": str(df.iloc[completed_idx]["date"])[:10],
                "completed_ma_map": comp_ma_map,
                "latest_ma_map": latest_ma_map,
                "sma150_slope_pct": sma150_slope,
            }

        partials_done: list[dict[str, Any]] = []
        pyramids_done: list[dict[str, Any]] = []
        closed_done: list[dict[str, Any]] = []
        hold_8w_events: list[dict[str, Any]] = []
        pending_telegram: list[dict[str, Any]] = []
        touched_bots: set[str] = set()

        with self.db.connect() as conn:
            for pos in positions:
                bid = pos["bot_id"]
                meta = BOT_META[bid]
                cfg = configs[bid]
                slip = float(cfg["slippage_fee_pct"]) / 100.0
                ma_mode = str(cfg.get("trailing_ma_mode") or meta["default_trailing_mode"]).upper()
                partial_pct = float(cfg.get("partial_exit_pct") or 50.0) / 100.0

                tk = pos["ticker"]
                snap = snapshots.get(tk)
                if not snap:
                    continue

                bar_open = float(snap["open"])
                bar_high = float(snap.get("high", snap["close"]))
                bar_low = float(snap.get("low", snap["close"]))
                live_px = float(snap["close"])
                bar_date = str(snap.get("bar_date") or "")
                opened_at = float(pos["opened_at"])
                opened_date = datetime.fromtimestamp(opened_at, tz=timezone.utc).strftime("%Y-%m-%d")
                is_after_entry_bar = (bar_date > opened_date) if bar_date else False
                elapsed_days = float(snap.get("elapsed_days_override")) if snap.get("elapsed_days_override") is not None else max(0.0, (now_ts - opened_at) / 86400.0)

                entry_px = float(pos["entry_price"])
                init_stop = float(pos["initial_stop_price"])
                risk_1r = max(entry_px - init_stop, 1e-6) if init_stop > 0 else max(entry_px * 0.12, 1e-6)
                live_r = (live_px - entry_px) / risk_1r
                live_gain_pct = ((live_px - entry_px) / max(entry_px, 1e-6)) * 100.0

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
                hold_8w = int(pos.get("hold_8w_rule_active") or 0)
                consec_below = int(pos.get("consecutive_ma_closes_below") or 0)
                last_check_dt = str(pos.get("last_trailing_check_date") or "")
                pyr_units = int(pos.get("pyramid_units") or 1)
                max_pyr_units = max(1, min(4, int(cfg.get("max_pyramid_units") or pos.get("max_pyramid_units") or (4 if bid == "turtle_pyramid" else 1))))
                entry_atr = float(pos.get("entry_atr") or 0.0)
                last_add_px = float(pos.get("last_add_price") or entry_px)
                donchian_sys = int(pos.get("donchian_system") or 1)

                comp_ma_map = snap.get("completed_ma_map") or {}
                latest_ma_map = snap.get("latest_ma_map") or {}
                ma_lookup = "EMA10" if ma_mode == "EMA10_2D" else ma_mode
                comp_ma = (
                    comp_ma_map.get(ma_mode)
                    if comp_ma_map.get(ma_mode) is not None
                    else (comp_ma_map.get(ma_lookup) if comp_ma_map else snap.get("completed_ma"))
                )
                latest_ma = (
                    latest_ma_map.get(ma_mode)
                    if latest_ma_map.get(ma_mode) is not None
                    else (latest_ma_map.get(ma_lookup) if latest_ma_map else snap.get("latest_ma"))
                )
                comp_sma50 = comp_ma_map.get("SMA50", snap.get("completed_sma50"))
                comp_sma150 = comp_ma_map.get("SMA150", snap.get("completed_sma150"))
                sma150_slope = float(snap.get("sma150_slope_pct") or 0.0)

                # --- STEP A: Real Gap Stop-Loss / Stop-Loss / Breakeven FIRST ---
                # Connors Pure No-Stop disables stop-loss completely!
                stop_disabled = (bid == "connors_rsi2") and (bool(cfg.get("connors_pure_no_stop")) or stop_px <= 0.0)
                gap_hit = False if stop_disabled else bool(is_after_entry_bar and bar_open < stop_px)
                stop_hit = False if stop_disabled else bool(gap_hit or live_px <= stop_px or (is_after_entry_bar and bar_low <= stop_px))

                if stop_hit:
                    if gap_hit:
                        exec_raw = bar_open
                        exit_type = "BREAKEVEN" if ((partial_taken == 1 or hold_8w == 1) and bar_open >= entry_px * 0.995) else "STOP_LOSS_GAP"
                        exit_reason = f"Gap de abertura abaixo do stop ({_fmt_px(bar_open)} < stop {_fmt_px(stop_px)}): fechado ao preço real de abertura."
                    else:
                        exec_raw = min(stop_px, live_px)
                        exit_type = "BREAKEVEN" if (partial_taken == 1 or hold_8w == 1) else "STOP_LOSS"
                        if bid == "connors_rsi2":
                            exit_reason = f"Stop de Catástrofe Connors atingido ({_fmt_px(exec_raw)} <= {_fmt_px(stop_px)})."
                        elif bid == "turtle_pyramid":
                            exit_reason = f"Stop de Volatilidade Turtle (2N) atingido ({_fmt_px(exec_raw)} <= {_fmt_px(stop_px)}) — 100% das {pyr_units} unidade(s) encerradas."
                        else:
                            exit_reason = (
                                f"Stop de Breakeven atingido ({_fmt_px(exec_raw)}) após proteção de lucro."
                                if (partial_taken == 1 or hold_8w == 1)
                                else f"Stop Técnico atingido ({_fmt_px(exec_raw)} <= {_fmt_px(stop_px)})."
                            )

                    closed_rec, tg_payload = self._close_position_in_tx(
                        conn, pos, exec_raw, exit_type, exit_reason, slip, now_ts
                    )
                    closed_done.append(closed_rec)
                    pending_telegram.append(tg_payload)
                    touched_bots.add(bid)
                    continue

                # --- STEP B0: AUTOMATIC TURTLE PYRAMIDING (`turtle_pyramid` ONLY; stocks strictly during Regular Session!) ---
                stock_exec_allowed = (pos["asset_type"] == "crypto") or (not respect_market_hours) or us_open
                if bid == "turtle_pyramid" and stock_exec_allowed and pyr_units < max_pyr_units and entry_atr > 0.0:
                    trigger_px = round(last_add_px + 0.5 * entry_atr, 6)
                    if live_px >= trigger_px - 1e-9:
                        eq_now, cash_now, _, _ = self._compute_equity_snapshot(conn, bot_id=bid)
                        cur_rows = conn.execute(
                            "SELECT asset_type, sector, COALESCE(pyramid_units, 1) AS pyramid_units FROM bot_positions WHERE bot_id = ?",
                            (bid,),
                        ).fetchall()
                        total_units_now = sum(int(r["pyramid_units"] or 1) for r in cur_rows)
                        pos_sector = str(pos.get("sector") or "Outro")
                        sector_units_now = sum(int(r["pyramid_units"] or 1) for r in cur_rows if (r["sector"] or "Outro") == pos_sector)
                        crypto_units_now = sum(int(r["pyramid_units"] or 1) for r in cur_rows if r["asset_type"] == "crypto")

                        max_total_units = int(cfg.get("max_total_units") or 12)
                        max_sector_units = int(cfg.get("max_positions_per_sector") or 2) * 3
                        max_crypto_units = int(cfg.get("max_crypto_positions") or 4) * 2

                        can_add_unit = (
                            total_units_now < max_total_units
                            and (pos["asset_type"] != "crypto" or crypto_units_now < max_crypto_units)
                            and (pos_sector == "Outro" or sector_units_now < max_sector_units)
                        )
                        if can_add_unit:
                            add_eff_px = round(live_px * (1.0 + slip), 6)
                            add_alloc_eur = self._allocation_for_turtle_unit(
                                eq_now, cash_now, add_eff_px, entry_atr, float(cfg.get("risk_per_unit_pct") or 2.0)
                            )
                            if add_alloc_eur >= 10.0:
                                add_qty = round((add_alloc_eur * fx) / add_eff_px, 6)
                                add_fee_eur = max(
                                    round(add_alloc_eur - ((add_qty * live_px) / fx), 4),
                                    round(add_alloc_eur * slip, 4),
                                )
                                new_qty = round(qty + add_qty, 6)
                                new_init_qty = round(init_qty + add_qty, 6)
                                new_entry_px = round(((qty * entry_px) + (add_qty * add_eff_px)) / max(new_qty, 1e-9), 6)
                                new_alloc_eur = round(alloc_eur + add_alloc_eur, 2)
                                new_fees = round(fees_acc + add_fee_eur, 4)
                                new_pyr_units = pyr_units + 1
                                new_last_add_px = add_eff_px
                                # Ratchet joint Stop-Loss upward: max(current_stop, new_eff_entry - 2.0 * N)
                                new_stop_px = max(stop_px, round(add_eff_px - 2.0 * entry_atr, 6))
                                new_be_px = round(new_entry_px * (1.0 + slip), 6)
                                next_add_after = round(new_last_add_px + 0.5 * entry_atr, 6)

                                try:
                                    snap_obj = json.loads(pos.get("entry_snapshot_json") or "{}")
                                except Exception:
                                    snap_obj = {}
                                pyr_hist = list(snap_obj.get("pyramid_history") or [])
                                pyr_hist.append(
                                    {
                                        "unit": new_pyr_units,
                                        "price": add_eff_px,
                                        "raw_price": live_px,
                                        "allocated_eur": add_alloc_eur,
                                        "quantity": add_qty,
                                        "avg_entry_after": new_entry_px,
                                        "stop_after": new_stop_px,
                                        "at": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                                    }
                                )
                                snap_obj["pyramid_history"] = pyr_hist
                                snap_obj["next_pyramid_price"] = next_add_after
                                snap_json_new = json.dumps(snap_obj, default=str)

                                new_cash = round(cash_now - add_alloc_eur, 2)
                                conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE bot_id = ?", (new_cash, now_ts, bid))
                                conn.execute(
                                    """
                                    UPDATE bot_positions
                                    SET entry_price = ?, entry_cost_eur = ?, fees_eur = ?,
                                        quantity = ?, initial_quantity = ?, allocated_eur = ?,
                                        current_stop_price = ?, breakeven_price = ?,
                                        pyramid_units = ?, max_pyramid_units = ?, last_add_price = ?,
                                        entry_snapshot_json = ?, updated_at = ?
                                    WHERE id = ?
                                    """,
                                    (
                                        new_entry_px, new_alloc_eur, new_fees,
                                        new_qty, new_init_qty, new_alloc_eur,
                                        new_stop_px, new_be_px,
                                        new_pyr_units, max_pyr_units, new_last_add_px,
                                        snap_json_new, now_ts, pos["id"],
                                    ),
                                )

                                # Sync local state & pos dict for subsequent checks in this same monitor pass
                                qty, init_qty, entry_px, alloc_eur = new_qty, new_init_qty, new_entry_px, new_alloc_eur
                                fees_acc, stop_px, be_px = new_fees, new_stop_px, new_be_px
                                pyr_units, last_add_px = new_pyr_units, new_last_add_px
                                pos["quantity"] = qty
                                pos["initial_quantity"] = init_qty
                                pos["entry_price"] = entry_px
                                pos["allocated_eur"] = alloc_eur
                                pos["fees_eur"] = fees_acc
                                pos["current_stop_price"] = stop_px
                                pos["pyramid_units"] = pyr_units
                                pos["max_pyramid_units"] = max_pyr_units
                                pos["last_add_price"] = last_add_px
                                pos["entry_snapshot_json"] = snap_json_new

                                pyr_reason = (
                                    f"Piramidação Turtle ({pyr_units}/{max_pyr_units}) acionada em {_fmt_px(add_eff_px)} (+0.5N): "
                                    f"+{add_alloc_eur:.2f}€ (Total {alloc_eur:.2f}€). Novo preço médio {_fmt_px(entry_px)}; "
                                    f"Stop conjunto puxado para {_fmt_px(stop_px)} (2N)."
                                )
                                self._insert_log(
                                    conn, tk, pos["asset_type"], "PYRAMID_ADD", pyr_reason,
                                    pos["macro_regime"], add_eff_px, trigger_px, pos["initial_risk_pct"], pos["vcp_score"],
                                    {
                                        "unit": pyr_units,
                                        "max_units": max_pyr_units,
                                        "added_eur": add_alloc_eur,
                                        "total_allocated_eur": alloc_eur,
                                        "avg_entry_price": entry_px,
                                        "new_joint_stop": stop_px,
                                    },
                                    bot_id=bid,
                                )
                                pyramids_done.append(
                                    {
                                        "bot_id": bid,
                                        "ticker": tk,
                                        "unit": pyr_units,
                                        "max_units": max_pyr_units,
                                        "price": add_eff_px,
                                        "avg_entry_price": entry_px,
                                        "allocated_eur": alloc_eur,
                                        "new_stop": stop_px,
                                    }
                                )
                                touched_bots.add(bid)

                                eq_after, cash_after, _, _ = self._compute_equity_snapshot(conn, bot_id=bid)
                                next_line = (
                                    f"Próxima Unidade ({pyr_units + 1}/{max_pyr_units}): {_fmt_px(next_add_after)} (+0.5N)"
                                    if pyr_units < max_pyr_units
                                    else "Pirâmide COMPLETA (4/4 unidades no máximo!)"
                                )
                                pending_telegram.append(
                                    {
                                        "title": f"🐢 [TURTLE] PIRAMIDAÇÃO ({pyr_units}/{max_pyr_units}): {tk}",
                                        "message": (
                                            f"Unidade {pyr_units}/{max_pyr_units} adicionada em {_fmt_px(add_eff_px)} {pos['currency']} (+{add_alloc_eur:.2f}€)\n"
                                            f"Novo Preço Médio Ponderado: {_fmt_px(entry_px)} {pos['currency']}\n"
                                            f"Total Alocado na Posição: {alloc_eur:.2f}€ ({qty:.4f} un.)\n"
                                            f"Novo Stop Conjunto (2N): {_fmt_px(stop_px)} (protege unidades anteriores)\n"
                                            f"{next_line}\n"
                                            f"Carteira Turtle: Saldo {cash_after:.2f}€ | Equity {eq_after:.2f}€"
                                        ),
                                        "level": "success",
                                        "category": "BOT_BUY",
                                        "ticker": tk,
                                    }
                                )

                # --- STEP B1: O'Neil 8-Week Hold Rule (`institucional` ONLY!) ---
                if bid == "institucional" and partial_taken == 0 and hold_8w == 0:
                    if elapsed_days <= 21.0 and live_gain_pct >= 20.0:
                        hold_8w = 1
                        stop_px = max(stop_px, be_px)
                        pos["hold_8w_rule_active"] = 1
                        pos["current_stop_price"] = stop_px
                        conn.execute(
                            "UPDATE bot_positions SET hold_8w_rule_active = 1, current_stop_price = ?, updated_at = ? WHERE id = ?",
                            (stop_px, now_ts, pos["id"]),
                        )
                        reason_8w = (
                            f"🏆 Regra das 8 Semanas (O'Neil) ativada: +{live_gain_pct:.1f}% em {elapsed_days:.1f}d (≤ 3 semanas). "
                            f"Stop movido para Breakeven ({_fmt_px(stop_px)}); sem venda parcial até completar 8 semanas ou perda da SMA 50."
                        )
                        self._insert_log(
                            conn, tk, pos["asset_type"], "HOLD_8W_RULE", reason_8w,
                            pos["macro_regime"], live_px, None, pos["initial_risk_pct"], pos["vcp_score"],
                            {"gain_pct": round(live_gain_pct, 2), "elapsed_days": round(elapsed_days, 1)}, bot_id=bid,
                        )
                        hold_8w_events.append({"bot_id": bid, "ticker": tk, "gain_pct": round(live_gain_pct, 2)})
                        touched_bots.add(bid)
                        pending_telegram.append(
                            {
                                "title": f"{meta['emoji']} {meta['tg_prefix']} 🏆 8-WEEK HOLD ATIVADO: {tk}",
                                "message": (
                                    f"Ganho explosivo: +{live_gain_pct:.2f}% em {elapsed_days:.1f} dias!\n"
                                    f"Regra O'Neil: stop movido para Breakeven ({_fmt_px(stop_px)}) e posição mantida sem parcial até 8 semanas (ou perda da SMA 50)."
                                ),
                                "level": "success",
                                "category": "BOT_PARTIAL_2R",
                                "ticker": tk,
                            }
                        )

                # --- STEP B2: Strategy-Specific Partial Profit + Breakeven (SKIP for Connors & Turtle!) ---
                hit_partial = False
                partial_trigger_label = "Alvo 2R"
                exec_partial_raw = target_2r

                if bid not in ("connors_rsi2", "turtle_pyramid") and partial_taken == 0 and hold_8w == 0:
                    if bid == "qullamaggie":
                        hit_2r = bool(live_px >= target_2r or (is_after_entry_bar and bar_high >= target_2r))
                        hit_4d = bool(elapsed_days >= 4.0 and live_r >= 1.5)
                        if hit_2r:
                            hit_partial = True
                            partial_trigger_label = "Alvo 2R (Qullamaggie)"
                            exec_partial_raw = max(target_2r, live_px) if live_px >= target_2r else target_2r
                        elif hit_4d:
                            hit_partial = True
                            partial_trigger_label = f"Regra 4 Sessões (≥1.5R: +{live_r:.2f}R)"
                            exec_partial_raw = live_px
                    elif bid == "institucional":
                        # min(+20%, 2.5R) — already stored in target_2r_price!
                        if live_px >= target_2r or (is_after_entry_bar and bar_high >= target_2r) or live_gain_pct >= 20.0:
                            hit_partial = True
                            partial_trigger_label = "Alvo Clássico O'Neil (+20% / 2.5R)"
                            exec_partial_raw = max(target_2r, live_px) if live_px >= target_2r else target_2r
                    else:
                        # Minervini & Weinstein: classic 2.0R
                        if live_px >= target_2r or (is_after_entry_bar and bar_high >= target_2r):
                            hit_partial = True
                            partial_trigger_label = "Alvo 2R"
                            exec_partial_raw = max(target_2r, live_px) if live_px >= target_2r else target_2r

                if hit_partial:
                    exec_p_net = round(exec_partial_raw * (1.0 - slip), 6)
                    sell_qty = round(qty * partial_pct, 6)
                    rem_qty = round(qty - sell_qty, 6)

                    gross_eur = (sell_qty * exec_partial_raw) / fx
                    net_proceeds = round((sell_qty * exec_p_net) / fx, 2)
                    sell_fee = round(max(gross_eur - net_proceeds, 0.0), 4)
                    part_cost_eur = alloc_eur * (sell_qty / max(init_qty, 1e-9))
                    booked_pnl = round(net_proceeds - part_cost_eur, 2)
                    booked_pct = round((booked_pnl / max(part_cost_eur, 0.01)) * 100.0, 2)

                    qty = rem_qty
                    partial_taken = 1
                    partial_price = exec_p_net
                    partial_pnl_eur = round(partial_pnl_eur + booked_pnl, 2)
                    partial_proceeds_eur = round(partial_proceeds_eur + net_proceeds, 2)
                    partial_at = now_ts
                    fees_acc = round(fees_acc + sell_fee, 4)
                    stop_px = max(stop_px, be_px)

                    cur_cash = float(conn.execute("SELECT cash_eur FROM bot_config WHERE bot_id = ?", (bid,)).fetchone()["cash_eur"])
                    new_cash = round(cur_cash + net_proceeds, 2)
                    conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE bot_id = ?", (new_cash, now_ts, bid))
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
                    pos["quantity"] = qty
                    pos["partial_2r_taken"] = 1
                    pos["partial_2r_price"] = partial_price
                    pos["partial_2r_pnl_eur"] = partial_pnl_eur
                    pos["partial_2r_proceeds_eur"] = partial_proceeds_eur
                    pos["partial_2r_at"] = partial_at
                    pos["fees_eur"] = fees_acc
                    pos["current_stop_price"] = stop_px

                    pct_int = int(round(partial_pct * 100))
                    reason_2r = (
                        f"{partial_trigger_label} atingido em {_fmt_px(exec_p_net)}: vendidos {pct_int}% ({booked_pnl:+.2f}€ / {booked_pct:+.2f}%) "
                        f"e Stop movido para Breakeven ({_fmt_px(stop_px)}). Restante em Trailing {ma_mode}."
                    )
                    self._insert_log(
                        conn, tk, pos["asset_type"], "PARTIAL_2R", reason_2r,
                        pos["macro_regime"], exec_p_net, None, pos["initial_risk_pct"], pos["vcp_score"],
                        {"booked_pnl_eur": booked_pnl, "new_stop_be": stop_px, "partial_pct": pct_int}, bot_id=bid,
                    )
                    partials_done.append({"bot_id": bid, "ticker": tk, "price": exec_p_net, "pnl_eur": booked_pnl, "new_stop": stop_px})
                    touched_bots.add(bid)

                    eq_now, cash_now, _, _ = self._compute_equity_snapshot(conn, bot_id=bid)
                    dur_h = max(0.01, (now_ts - opened_at) / 3600.0)
                    pending_telegram.append(
                        {
                            "title": f"{meta['emoji']} {meta['tg_prefix']} PARCIAL ({pct_int}%): {tk}",
                            "message": (
                                f"Tipo: {partial_trigger_label} + Breakeven\n"
                                f"Entrada: {_fmt_px(entry_px)} → Parcial: {_fmt_px(exec_p_net)} {pos['currency']}\n"
                                f"Lucro Realizado (líquido): {booked_pnl:+.2f}€ ({booked_pct:+.2f}%)\n"
                                f"Novo Stop (restante): {_fmt_px(stop_px)} (Breakeven) + Trailing {ma_mode}\n"
                                f"Duração: {_format_duration_pt(dur_h)}\n"
                                f"Carteira {meta['short_label']}: Saldo {cash_now:.2f}€ | Equity {eq_now:.2f}€"
                            ),
                            "level": "success",
                            "category": "BOT_PARTIAL_2R",
                            "ticker": tk,
                        }
                    )

                # --- STEP C: Strategy-Specific Exit on Completed Daily Bar (incl. Connors SMA 5/TimeStop & Turtle Donchian) ---
                comp_close = snap.get("completed_close")
                comp_date = str(snap.get("completed_date") or "")
                partial_date = (
                    datetime.fromtimestamp(float(partial_at), tz=timezone.utc).strftime("%Y-%m-%d")
                    if partial_at
                    else opened_date
                )
                valid_completed_day = bool(
                    comp_close is not None
                    and (not comp_date or comp_date >= partial_date)
                    and (snap.get("force_daily_close_check") or comp_date > opened_date)
                )

                trailing_triggered = False
                exit_type = f"TRAILING_{ma_mode}"
                exit_reason = ""

                if bid == "connors_rsi2":
                    comp_sma5 = comp_ma_map.get("SMA5", snap.get("completed_sma5"))
                    latest_sma5 = latest_ma_map.get("SMA5", snap.get("latest_sma5"))
                    if latest_sma5 is not None:
                        latest_ma = latest_sma5
                        target_2r = float(latest_sma5)
                    if valid_completed_day and comp_sma5 is not None and float(comp_close) > float(comp_sma5):
                        trailing_triggered = True
                        exit_type = "CONNORS_SMA5_EXIT"
                        exit_reason = (
                            f"Saída Clássica Connors: fecho diário ({_fmt_px(float(comp_close))}) acima da SMA 5 "
                            f"({_fmt_px(float(comp_sma5))}) — 100% encerrado no ressalto."
                        )
                    else:
                        max_hold = int(cfg.get("max_hold_days") or 0)
                        if max_hold > 0:
                            if snap.get("elapsed_biz_days_override") is not None:
                                biz_days = float(snap["elapsed_biz_days_override"])
                            elif snap.get("elapsed_days_override") is not None:
                                biz_days = float(snap["elapsed_days_override"])
                            elif pos["asset_type"] == "crypto":
                                biz_days = elapsed_days
                            else:
                                try:
                                    biz_days = float(max(0, len(pd.bdate_range(opened_date, today_utc_str)) - 1))
                                except Exception:
                                    biz_days = elapsed_days * (5.0 / 7.0)
                            if biz_days >= float(max_hold):
                                trailing_triggered = True
                                exit_type = "CONNORS_TIME_STOP"
                                exit_reason = (
                                    f"Time Stop Connors atingido ({biz_days:.1f} dias úteis ≥ limite {max_hold}d "
                                    f"sem recuperar a SMA 5): 100% encerrado."
                                )
                elif bid == "turtle_pyramid":
                    dl_key = "DONCHIAN20" if donchian_sys == 2 else "DONCHIAN10"
                    dl_days = 20 if donchian_sys == 2 else 10
                    comp_dl = comp_ma_map.get(dl_key, snap.get(f"completed_donchian_low_{dl_days}"))
                    latest_dl = latest_ma_map.get(dl_key, snap.get(f"latest_donchian_low_{dl_days}"))
                    if latest_dl is not None:
                        latest_ma = latest_dl
                    if valid_completed_day and comp_dl is not None and float(comp_close) < float(comp_dl):
                        trailing_triggered = True
                        exit_type = "TURTLE_DONCHIAN_EXIT"
                        exit_reason = (
                            f"Saída Canal Donchian {dl_days}d (S{donchian_sys}): fecho diário ({_fmt_px(float(comp_close))}) "
                            f"abaixo do mínimo {dl_days}d ({_fmt_px(float(comp_dl))}) — 100% das {pyr_units} unidade(s) encerradas."
                        )
                elif valid_completed_day:
                    c_close_val = float(comp_close)

                    if bid == "institucional" and hold_8w == 1 and elapsed_days < 56.0:
                        # Inside O'Neil 8-Week Hold Rule: exit ONLY on daily close below SMA 50
                        if comp_sma50 is not None and c_close_val < float(comp_sma50):
                            trailing_triggered = True
                            exit_type = "TRAILING_SMA50"
                            exit_reason = (
                                f"Fecho diário ({_fmt_px(c_close_val)}) abaixo da SMA 50 ({_fmt_px(float(comp_sma50))}) "
                                f"durante 8-Week Hold: posição encerrada."
                            )
                    elif partial_taken == 1 or (bid == "institucional" and hold_8w == 1 and elapsed_days >= 56.0):
                        if bid == "institucional" and ma_mode == "EMA10_2D":
                            # Morales 7-Week Rule: 2 CONSECUTIVE completed daily closes below EMA 10
                            if comp_ma is not None and comp_date and comp_date != last_check_dt:
                                last_check_dt = comp_date
                                if c_close_val < float(comp_ma):
                                    consec_below += 1
                                else:
                                    consec_below = 0
                                if consec_below >= 2:
                                    trailing_triggered = True
                                    exit_type = "TRAILING_EMA10_2D"
                                    exit_reason = (
                                        f"2 fechos diários consecutivos abaixo da EMA 10 ({_fmt_px(c_close_val)} < {_fmt_px(float(comp_ma))}): "
                                        f"restante encerrado (Regra Morales)."
                                    )
                        elif bid == "weinstein_squeeze":
                            # Weinstein: configured MA (SMA50 / SMA150 / AVWAP) OR Stage 3/4 transition
                            if comp_sma150 is not None and c_close_val < float(comp_sma150) and sma150_slope < 0.0:
                                trailing_triggered = True
                                exit_type = "TRAILING_STAGE3_4"
                                exit_reason = (
                                    f"Transição Weinstein para Stage 3/4: fecho ({_fmt_px(c_close_val)}) abaixo da SMA 150 "
                                    f"({_fmt_px(float(comp_sma150))}, inclinação {sma150_slope:+.2f}%)."
                                )
                            elif comp_ma is not None and c_close_val < float(comp_ma):
                                trailing_triggered = True
                                exit_type = f"TRAILING_{ma_mode}"
                                exit_reason = (
                                    f"Fecho diário ({_fmt_px(c_close_val)}) abaixo de {ma_mode} ({_fmt_px(float(comp_ma))}): "
                                    f"2.ª metade encerrada."
                                )
                        else:
                            # Minervini (EMA10/SMA20), Qullamaggie (SMA10/SMA20), Institucional (SMA50)
                            if comp_ma is not None and c_close_val < float(comp_ma):
                                trailing_triggered = True
                                exit_type = f"TRAILING_{ma_mode}"
                                exit_reason = (
                                    f"Fecho diário ({_fmt_px(c_close_val)}) abaixo da {ma_mode} ({_fmt_px(float(comp_ma))}): "
                                    f"restante encerrado para proteger tendência."
                                )

                if trailing_triggered:
                    closed_rec, tg_payload = self._close_position_in_tx(
                        conn, pos, live_px, exit_type, exit_reason, slip, now_ts
                    )
                    closed_done.append(closed_rec)
                    pending_telegram.append(tg_payload)
                    touched_bots.add(bid)
                    continue

                # --- Otherwise update mark-to-market & trailing counters ---
                rem_val_eur = (qty * live_px * (1.0 - slip)) / fx
                total_cur_val_eur = partial_proceeds_eur + rem_val_eur
                unr_pnl_eur = round(total_cur_val_eur - alloc_eur, 2)
                unr_pnl_pct = round((unr_pnl_eur / max(alloc_eur, 0.01)) * 100.0, 2)

                conn.execute(
                    """
                    UPDATE bot_positions
                    SET quantity = ?, current_price = ?, current_stop_price = ?, target_2r_price = ?,
                        partial_2r_taken = ?, partial_2r_price = ?, partial_2r_pnl_eur = ?,
                        partial_2r_proceeds_eur = ?, partial_2r_at = ?, fees_eur = ?,
                        trailing_ma_value = ?, hold_8w_rule_active = ?,
                        consecutive_ma_closes_below = ?, last_trailing_check_date = ?,
                        unrealized_pnl_eur = ?, unrealized_pnl_pct = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        qty, live_px, stop_px, target_2r,
                        partial_taken, partial_price, partial_pnl_eur,
                        partial_proceeds_eur, partial_at, fees_acc,
                        latest_ma, hold_8w, consec_below, last_check_dt,
                        unr_pnl_eur, unr_pnl_pct, now_ts, pos["id"],
                    ),
                )

            for bid in target_bots:
                conn.execute("UPDATE bot_config SET last_monitor_at = ?, updated_at = ? WHERE bot_id = ?", (now_ts, now_ts, bid))
                self._record_daily_equity(conn, bot_id=bid)

        for n_item in pending_telegram:
            self.notifier.dispatch(**n_item, persist_alert=True)

        if (partials_done or pyramids_done or closed_done or hold_8w_events) and self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_exit_{'_'.join(sorted(touched_bots))}")

        return {
            "checked": len(snapshots),
            "partials": partials_done,
            "pyramids": pyramids_done,
            "closed": closed_done,
            "hold_8w_activated": hold_8w_events,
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
        bid = pos["bot_id"]
        meta = BOT_META[bid]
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
        hold_8w = int(pos.get("hold_8w_rule_active") or 0)
        pyr_units = int(pos.get("pyramid_units") or 1)
        max_pyr_units = int(pos.get("max_pyramid_units") or 1)
        donchian_sys = int(pos.get("donchian_system") or 1)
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

        cur_cash = float(conn.execute("SELECT cash_eur FROM bot_config WHERE bot_id = ?", (bid,)).fetchone()["cash_eur"])
        new_cash = round(cur_cash + net_rem_eur, 2)
        conn.execute("UPDATE bot_config SET cash_eur = ?, updated_at = ? WHERE bot_id = ?", (new_cash, now_ts, bid))
        conn.execute("DELETE FROM bot_positions WHERE id = ?", (pos["id"],))

        cur = conn.execute(
            """
            INSERT INTO bot_trades_history (
                bot_id, ticker, asset_type, setup_type, currency, fx_rate_eurusd,
                entry_price, exit_price, initial_quantity, allocated_eur,
                initial_stop_price, initial_risk_pct, target_2r_price,
                partial_2r_taken, partial_2r_price, partial_2r_pnl_eur, hold_8w_rule_active,
                pyramid_units,
                net_pnl_eur, net_pnl_pct, fees_eur, r_multiple,
                exit_type, exit_reason, duration_hours,
                vcp_score, priority_score, sector, macro_regime, entry_reason, entry_snapshot_json,
                opened_at, closed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bid, tk, pos["asset_type"], str(pos.get("setup_type") or "VCP"), pos["currency"], fx,
                entry_px, effective_exit, init_qty, alloc_eur,
                float(pos["initial_stop_price"]), float(pos["initial_risk_pct"]), float(pos["target_2r_price"]),
                partial_taken, partial_price, partial_pnl, hold_8w,
                pyr_units,
                net_pnl_eur, net_pnl_pct, total_fees, r_mult,
                exit_type, exit_reason, duration_h,
                float(pos["vcp_score"] or 0.0), float(pos.get("priority_score") or 0.0),
                str(pos.get("sector") or "Outro"), str(pos.get("macro_regime") or ""),
                pos["entry_reason"], pos["entry_snapshot_json"],
                float(pos["opened_at"]), now_ts,
            ),
        )
        trade_rec = dict(conn.execute("SELECT * FROM bot_trades_history WHERE id = ?", (cur.lastrowid,)).fetchone())
        try:
            trade_rec["entry_snapshot"] = json.loads(trade_rec.get("entry_snapshot_json") or "{}")
        except Exception:
            trade_rec["entry_snapshot"] = {}

        self._insert_log(
            conn, tk, pos["asset_type"], "EXECUTED_SELL",
            f"[{exit_type}] {exit_reason} Resultado líquido: {net_pnl_eur:+.2f}€ ({net_pnl_pct:+.2f}%).",
            pos["macro_regime"], effective_exit, None, float(pos["initial_risk_pct"]), float(pos["vcp_score"] or 0.0),
            {"exit_type": exit_type, "net_pnl_eur": net_pnl_eur, "r_multiple": r_mult, "pyramid_units": pyr_units}, bot_id=bid,
        )
        eq_now, cash_now, _, _ = self._compute_equity_snapshot(conn, bot_id=bid)

        exit_labels = {
            "STOP_LOSS": "Stop-Loss",
            "STOP_LOSS_GAP": "Stop-Loss (Gap Real)",
            "BREAKEVEN": "Breakeven",
            "TRAILING_EMA10": "Trailing Stop (EMA 10)",
            "TRAILING_EMA10_2D": "Trailing Stop (2d EMA 10)",
            "TRAILING_SMA10": "Trailing Stop (SMA 10)",
            "TRAILING_SMA20": "Trailing Stop (SMA 20)",
            "TRAILING_SMA50": "Trailing Stop (SMA 50)",
            "TRAILING_SMA150": "Trailing Stop (SMA 150)",
            "TRAILING_AVWAP": "Trailing Stop (AVWAP)",
            "TRAILING_STAGE3_4": "Transição Stage 3/4",
            "CONNORS_SMA5_EXIT": "SMA 5",
            "CONNORS_TIME_STOP": "Time Stop",
            "TURTLE_DONCHIAN_EXIT": f"Donchian {20 if donchian_sys == 2 else 10}d",
            "MANUAL_CLOSE": "Fecho Manual",
        }
        tg_level = "success" if net_pnl_eur > 0 else ("info" if abs(net_pnl_eur) < 0.25 else "danger")

        if bid == "connors_rsi2":
            if exit_type == "CONNORS_SMA5_EXIT":
                tg_title = f"✅ [CONNORS RSI2] FECHO (SMA 5): {tk}"
            elif exit_type in ("STOP_LOSS", "STOP_LOSS_GAP"):
                tg_title = f"🔴 [CONNORS RSI2] STOP CATÁSTROFE: {tk}"
            elif exit_type == "CONNORS_TIME_STOP":
                tg_title = f"⏱️ [CONNORS RSI2] TIME STOP: {tk}"
            else:
                tg_title = f"🩸 [CONNORS RSI2] FECHO ({exit_labels.get(exit_type, exit_type)}): {tk}"
        elif bid == "turtle_pyramid":
            dl_days = 20 if donchian_sys == 2 else 10
            if exit_type == "TURTLE_DONCHIAN_EXIT":
                tg_title = f"🏁 [TURTLE] FECHO (DONCHIAN {dl_days}D): {tk}"
            elif exit_type in ("STOP_LOSS", "STOP_LOSS_GAP"):
                tg_title = f"🏁 [TURTLE] FECHO (STOP 2N): {tk}"
            else:
                tg_title = f"🏁 [TURTLE] FECHO ({exit_labels.get(exit_type, exit_type)}): {tk}"
        else:
            tg_title = f"{meta['emoji']} {meta['tg_prefix']} FECHO ({exit_labels.get(exit_type, exit_type)}): {tk}"

        units_line = f"Unidades Piramidadas: {pyr_units}/{max_pyr_units} (Total alocado {alloc_eur:.2f}€)\n" if bid == "turtle_pyramid" else ""
        tg_payload = {
            "title": tg_title,
            "message": (
                f"{units_line}"
                f"Entrada: {_fmt_px(entry_px)} → Saída: {_fmt_px(effective_exit)} {pos['currency']}\n"
                f"Resultado Líquido: {net_pnl_eur:+.2f}€ ({net_pnl_pct:+.2f}% | {r_mult:+.2f}R)\n"
                f"Taxas/Slippage totais: -{total_fees:.2f}€ | Duração: {_format_duration_pt(duration_h)}\n"
                f"Motivo: {exit_reason}\n"
                f"Carteira {meta['short_label']}: Saldo {cash_now:.2f}€ | Equity {eq_now:.2f}€"
            ),
            "level": tg_level,
            "category": "BOT_SELL",
            "ticker": tk,
        }
        return trade_rec, tg_payload

    def manual_close_position(self, position_id: int, exit_price_override: Optional[float] = None) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM bot_positions WHERE id = ?", (position_id,)).fetchone()
            if not row:
                raise KeyError(f"Posição #{position_id} não encontrada.")
            pos = dict(row)

        bid = pos["bot_id"]
        cfg = self.get_config(bid)
        slip = float(cfg["slippage_fee_pct"]) / 100.0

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
                "Encerramento manual de emergência acionado pelo utilizador.", slip, now_ts,
            )
            self._record_daily_equity(conn, bot_id=bid)

        self.notifier.dispatch(**tg_payload, persist_alert=True)
        if self.db is default_db:
            cloud_backup_service.schedule_sync(f"bot_manual_close_{bid}_{closed_rec['ticker']}")
        return closed_rec

    # ------------------------------------------------------------------
    # 1-Fetch -> 4-Brains Shared Arena Cycle (Critical for Render Free Tier!)
    # ------------------------------------------------------------------
    def _collect_shared_market_snapshot(
        self,
        asset_type: Optional[str],
        respect_market_hours: bool,
        now_dt: datetime,
        ohlcv_period: str = "15mo",
    ) -> dict[str, Any]:
        """Performs ONE shared data fetch (Watchlist + ~7,000 US Discovery + Live OHLCV + Benchmarks) for all active bots."""
        macro = compute_macro_and_rotation(force_refresh=False)
        macro_light = macro.get("macro_traffic_light") or {}
        fx_rate, _ = get_eurusd_rate(force_refresh=False)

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
            # Cover Stage 2 leaders, live volume breakouts/gaps, and small/mid high-ADR momentum gems
            for preset_id, lim in (("sepa_leaders", 60), ("volume_breakouts", 35), ("small_mid_growth", 30)):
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
                            if float(item.get("score") or 0) > float(prev.get("score") or 0):
                                if not item.get("sector") and prev.get("sector"):
                                    item = {**item, "sector": prev["sector"]}
                                merged_by_ticker[tk] = item
                            elif not prev.get("sector") and item.get("sector"):
                                merged_by_ticker[tk] = {**prev, "sector": item["sector"]}
                except Exception as exc:
                    logger.warning("[Arena] Falha na descoberta ~7.000 EUA (%s): %s", preset_id, exc)

        # Select promising candidates across ALL 6 strategy lenses to live-refresh in 1 single batch!
        promising_breakout: list[dict[str, Any]] = []
        promising_connors: list[dict[str, Any]] = []
        for cand in merged_by_ticker.values():
            c_type = cand.get("asset_type") or "stock"
            if asset_type and c_type != asset_type:
                continue
            if c_type == "stock" and respect_market_hours and not is_us_stock_market_hours_lisbon(now_dt):
                continue

            vcp = cand.get("vcp") or {}
            tt = cand.get("trend_template") or {}
            tt_m = tt.get("metrics") or {}
            quant = cand.get("quant") or {}
            score = float(cand.get("score") or 0)
            price_c = float(cand.get("price") or 0)
            sma200_c = float(tt_m.get("sma200") or 0)
            day_chg_c = float(cand.get("daily_change_pct") or 0)
            dist = float(vcp.get("distance_to_pivot_pct") if vcp.get("distance_to_pivot_pct") is not None else -99)

            is_minervini_watch = bool(tt.get("passed") and score >= 55 and -4.0 <= dist <= 4.5)
            is_qulla_watch = bool(
                (quant.get("episodic_pivot") or {}).get("detected")
                or (quant.get("high_tight_flag") or {}).get("detected")
                or (float(quant.get("adr_pct_20d") or 0) >= 4.0 and score >= 55)
            )
            is_inst_watch = bool(
                (quant.get("pocket_pivot") or {}).get("detected")
                or (quant.get("three_weeks_tight") or {}).get("detected")
                or (score >= 60 and tt.get("passed_count", 0) >= 6)
            )
            is_weinstein_watch = bool(
                (quant.get("ttm_squeeze") or {}).get("squeeze_fire_long")
                or (quant.get("ttm_squeeze") or {}).get("squeeze_on")
                or (int((quant.get("weinstein") or {}).get("stage") or 0) == 2 and float(quant.get("mansfield_rs") or -1) > 0)
            )
            is_turtle_watch = bool(
                dist >= -2.5
                or score >= 55
                or c_type == "crypto"
                or (tt_m.get("pct_from_52w_high") is not None and float(tt_m.get("pct_from_52w_high")) >= -12.0)
            )
            is_connors_watch = bool(
                ((sma200_c > 0 and price_c > sma200_c) or tt.get("passed_count", 0) >= 4 or c_type == "crypto")
                and (day_chg_c < -0.5 or dist < -1.0 or c_type == "crypto")
            )

            if is_minervini_watch or is_qulla_watch or is_inst_watch or is_weinstein_watch or is_turtle_watch:
                promising_breakout.append(cand)
            if is_connors_watch:
                promising_connors.append(cand)

        # Reserve up to 12 deepest pullbacks above SMA200 for Connors + 43 breakout/momentum leaders (cap 55 unique in 1 batch!)
        promising_breakout.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        promising_connors.sort(key=lambda x: float(x.get("daily_change_pct") or 0))
        seen_tks: set[str] = set()
        promising: list[dict[str, Any]] = []
        for cand in promising_connors[:12]:
            tk_u = str(cand["ticker"]).upper()
            if tk_u not in seen_tks:
                seen_tks.add(tk_u)
                promising.append(cand)
        for cand in promising_breakout:
            if len(promising) >= 55:
                break
            tk_u = str(cand["ticker"]).upper()
            if tk_u not in seen_tks:
                seen_tks.add(tk_u)
                promising.append(cand)

        fresh_ohlcv_map: dict[str, pd.DataFrame] = {}
        updated_candidates: list[dict[str, Any]] = []

        if promising:
            batch_tickers = [str(c["ticker"]).upper() for c in promising]
            live_dfs, _, _ = get_batch_ohlcv(batch_tickers, period=ohlcv_period, force_refresh=True)
            for cand in promising:
                tk = str(cand["ticker"]).upper()
                vcp = dict(cand.get("vcp") or {})
                pivot = float(vcp.get("pivot_price") or (cand.get("trade_plan") or {}).get("entry_pivot") or 0.0)
                df_live = live_dfs.get(tk)
                if df_live is not None and not df_live.empty:
                    fresh_ohlcv_map[tk] = df_live
                    live_price = float(df_live["close"].iloc[-1])
                    live_dist = round(((live_price - pivot) / pivot) * 100.0, 2) if pivot > 0 else vcp.get("distance_to_pivot_pct")
                    live_chg = cand.get("daily_change_pct")
                    if len(df_live) >= 2:
                        p_prev = float(df_live["close"].iloc[-2])
                        if p_prev > 0:
                            live_chg = round(((live_price - p_prev) / p_prev) * 100.0, 2)
                    updated_candidates.append(
                        {
                            **cand,
                            "price": live_price,
                            "daily_change_pct": live_chg,
                            "vcp": {**vcp, "distance_to_pivot_pct": live_dist},
                        }
                    )
                else:
                    updated_candidates.append(cand)

        # Benchmarks fetched ONCE (cached) for Mansfield RS (always include SPY if BTC-USD is present)
        benchmark_map: dict[str, pd.DataFrame] = {}
        if any((c.get("asset_type") or "stock") == "stock" or c.get("ticker") == "BTC-USD" for c in updated_candidates):
            spy_df, _, _ = get_ohlcv("SPY", period="15mo", force_refresh=False)
            if spy_df is not None and not spy_df.empty:
                benchmark_map["SPY"] = spy_df
        if any((c.get("asset_type") or "stock") == "crypto" for c in updated_candidates):
            btc_df, _, _ = get_ohlcv("BTC-USD", period="15mo", force_refresh=False)
            if btc_df is not None and not btc_df.empty:
                benchmark_map["BTC-USD"] = btc_df

        return {
            "macro": macro,
            "macro_light": macro_light,
            "fx_rate": fx_rate,
            "candidates": updated_candidates,
            "ohlcv_map": fresh_ohlcv_map,
            "benchmark_map": benchmark_map,
            "us_discovery_added": us_discovery_added,
            "live_checked": len(promising),
        }

    def run_arena_cycle(
        self,
        asset_type: Optional[str] = None,
        respect_market_hours: bool = True,
        force_when_paused: bool = False,
        now_utc: Optional[datetime] = None,
        target_bot_ids: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """
        Executes 1 SINGLE market data fetch and feeds the same in-memory dataset sequentially
        to all active bots (or `target_bot_ids` when triggered manually).
        """
        now_dt = now_utc or datetime.now(timezone.utc)
        if asset_type == "stock" and respect_market_hours and not is_us_stock_market_hours_lisbon(now_dt):
            return {"status": "market_closed", "asset_type": "stock", "bots": {}, "opened": [], "rejected": 0}

        candidate_bot_ids = [validate_bot_id(b) for b in target_bot_ids] if target_bot_ids else list(BOT_IDS)
        active_bots: list[str] = []
        for bid in candidate_bot_ids:
            cfg = self.get_config(bid)
            if cfg["enabled"] or force_when_paused:
                active_bots.append(bid)

        if not active_bots:
            return {"status": "paused", "bots": {}, "opened": [], "rejected": 0}

        # 1. Monitor open positions ONCE across target bots
        mon = self.monitor_open_positions(
            asset_filter=asset_type,
            force_refresh=False,
            respect_market_hours=respect_market_hours,
            now_utc=now_dt,
            bot_id=active_bots[0] if len(active_bots) == 1 else None,
        )

        # 2. ONE shared market data fetch for ALL active bots!
        ohlcv_period = "3mo" if active_bots == ["minervini"] else "15mo"
        shared = self._collect_shared_market_snapshot(
            asset_type=asset_type,
            respect_market_hours=respect_market_hours,
            now_dt=now_dt,
            ohlcv_period=ohlcv_period,
        )

        now_ts = time.time()
        with self.db.connect() as conn:
            for bid in active_bots:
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
                vals.append(bid)
                conn.execute(f"UPDATE bot_config SET {', '.join(cols)} WHERE bot_id = ?", vals)

        # Shared lazy caches reused across all 4 strategy brains in memory!
        shared_fund_cache: dict[str, Any] = {}
        shared_news_cache: dict[str, Any] = {}
        shared_inst_cache: dict[str, Any] = {}
        shared_vol_cache: dict[str, float] = {}

        per_bot_results: dict[str, Any] = {}
        all_opened: list[dict[str, Any]] = []
        total_rejected = 0

        for bid in active_bots:
            try:
                res = self.rank_and_execute_candidates(
                    candidates=shared["candidates"],
                    macro_light=shared["macro_light"],
                    fx_rate_eurusd=shared["fx_rate"],
                    macro_overview=shared["macro"],
                    ohlcv_map=shared["ohlcv_map"],
                    fundamentals_map=shared_fund_cache,
                    news_map=shared_news_cache,
                    projected_vol_map=shared_vol_cache,
                    bot_id=bid,
                    benchmark_map=shared["benchmark_map"],
                    institutional_map=shared_inst_cache,
                    now_utc=now_dt,
                )
                per_bot_results[bid] = res
                all_opened.extend(res["opened"])
                total_rejected += res["rejected"]
            except Exception as exc:
                logger.exception("[Arena] Erro isolado ao avaliar bot '%s' (restantes bots continuam): %s", bid, exc)
                per_bot_results[bid] = {
                    "bot_id": bid,
                    "opened": [],
                    "rejected": 0,
                    "qualified_count": 0,
                    "ranking": [],
                    "error": f"{type(exc).__name__}: {exc}",
                }

        return {
            "status": "ok",
            "active_bots": active_bots,
            "monitor": mon,
            "us_discovery_added": shared["us_discovery_added"],
            "live_checked": shared["live_checked"],
            "opened": all_opened,
            "rejected": total_rejected,
            "bots": per_bot_results,
        }

    def run_trading_cycle(
        self,
        asset_type: Optional[str] = None,
        respect_market_hours: bool = True,
        force_when_paused: bool = False,
        now_utc: Optional[datetime] = None,
        bot_id: Optional[str] = "minervini",
    ) -> dict[str, Any]:
        """Single-bot or all-active-bots entry point (when bot_id is None, runs Arena 1-fetch -> all active bots)."""
        if bot_id is None:
            return self.run_arena_cycle(
                asset_type=asset_type,
                respect_market_hours=respect_market_hours,
                force_when_paused=force_when_paused,
                now_utc=now_utc,
            )
        bid = validate_bot_id(bot_id)
        arena_res = self.run_arena_cycle(
            asset_type=asset_type,
            respect_market_hours=respect_market_hours,
            force_when_paused=force_when_paused,
            now_utc=now_utc,
            target_bot_ids=[bid],
        )
        if arena_res["status"] in ("paused", "market_closed"):
            return arena_res
        bot_res = (arena_res.get("bots") or {}).get(bid) or {}
        return {
            "status": "ok",
            "bot_id": bid,
            "monitor": arena_res.get("monitor"),
            "us_discovery_added": arena_res.get("us_discovery_added", 0),
            "live_checked": arena_res.get("live_checked", 0),
            "opened": bot_res.get("opened") or [],
            "rejected": bot_res.get("rejected") or 0,
            "qualified_count": bot_res.get("qualified_count") or 0,
            "ranking": bot_res.get("ranking") or [],
        }

    # ------------------------------------------------------------------
    # Dashboard APIs (Individual Bot & Comparative 4-Bot Arena)
    # ------------------------------------------------------------------
    def get_dashboard(self, bot_id: str = "minervini", include_extended_quotes: bool = True) -> dict[str, Any]:
        bid = validate_bot_id(bot_id)
        meta = BOT_META[bid]
        cfg = self.get_config(bid)
        clock = get_us_market_session()
        with self.db.connect() as conn:
            equity_eur, cash_eur, invested_eur, open_cnt = self._compute_equity_snapshot(conn, bot_id=bid)
            today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            existing_today = conn.execute(
                "SELECT equity_eur FROM bot_equity_history WHERE bot_id = ? AND date = ? LIMIT 1",
                (bid, today_str),
            ).fetchone()
            # Only write SQLite if today's point is missing or equity actually changed (keeps 30s polls read-only!)
            if not existing_today or abs(float(existing_today["equity_eur"]) - equity_eur) >= 0.01:
                self._record_daily_equity(conn, bot_id=bid)

            open_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_positions WHERE bot_id = ? ORDER BY opened_at DESC", (bid,)).fetchall()
            ]
            history_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_trades_history WHERE bot_id = ? ORDER BY closed_at DESC LIMIT 100", (bid,)).fetchall()
            ]
            equity_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_equity_history WHERE bot_id = ? ORDER BY date ASC", (bid,)).fetchall()
            ]
            decision_rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM bot_decision_log WHERE bot_id = ? ORDER BY created_at DESC LIMIT 120", (bid,)).fetchall()
            ]

        ext_quotes: dict[str, dict[str, Any]] = {}
        if include_extended_quotes and clock.get("is_extended_hours"):
            us_open_tickers = [p["ticker"] for p in open_rows if p.get("asset_type") == "stock"]
            if us_open_tickers:
                ext_quotes = get_extended_quotes_batch(us_open_tickers, session_hint=clock["session"])

        for p in open_rows:
            try:
                p["entry_snapshot"] = json.loads(p.get("entry_snapshot_json") or "{}")
            except Exception:
                p["entry_snapshot"] = {}
            eq_info = ext_quotes.get(str(p.get("ticker") or "").upper())
            if eq_info:
                stop_val = float(p.get("current_stop_price") or 0.0)
                ext_px = float(eq_info["extended_price"])
                p["extended_quote"] = {
                    **eq_info,
                    "gap_stop_risk": bool(stop_val > 0.0 and ext_px < stop_val),
                }
            else:
                p["extended_quote"] = None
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

        eq_points = [{"label": "Início", "equity": init_cap, "pnl": 0.0}]
        peak = init_cap
        max_dd_pct = 0.0
        for row in equity_rows:
            eq_val = float(row["equity_eur"])
            if eq_val > peak:
                peak = eq_val
            dd = ((peak - eq_val) / peak * 100.0) if peak > 0 else 0.0
            max_dd_pct = max(max_dd_pct, dd)
            eq_points.append({"label": row["date"], "equity": eq_val, "pnl": float(row["cumulative_pnl_eur"])})

        decision_rows = [d for d in decision_rows if d.get("ticker") != "MACRO"]
        rejected_logs = [d for d in decision_rows if d["decision"] == "REJECTED"]

        open_units_cnt = sum(int(p.get("pyramid_units") or 1) for p in open_rows)
        max_total_units_cfg = int(cfg.get("max_total_units") or (12 if bid == "turtle_pyramid" else int(cfg["max_positions"])))

        return {
            "bot_id": bid,
            "meta": {
                **meta,
                "allowed_trailing_modes": list(meta["allowed_trailing_modes"]),
            },
            "config": {
                **cfg,
                "enabled": bool(cfg["enabled"]),
                "partial_exit_pct": float(cfg.get("partial_exit_pct") or meta["default_partial_pct"]),
                "max_positions_per_sector": int(cfg.get("max_positions_per_sector") or 2),
                "max_crypto_positions": int(cfg.get("max_crypto_positions") or (4 if bid == "turtle_pyramid" else 3)),
                "rsi2_threshold": float(cfg.get("rsi2_threshold") if cfg.get("rsi2_threshold") is not None else 10.0),
                "connors_pure_no_stop": bool(cfg.get("connors_pure_no_stop")),
                "max_hold_days": int(cfg.get("max_hold_days") or 0),
                "risk_per_unit_pct": float(cfg.get("risk_per_unit_pct") or 2.0),
                "max_pyramid_units": int(cfg.get("max_pyramid_units") or (4 if bid == "turtle_pyramid" else 1)),
                "max_total_units": max_total_units_cfg,
                "turtle_system_mode": str(cfg.get("turtle_system_mode") or "S1").upper(),
                "us_market_open_now": bool(clock["is_regular_open"]),
                "market_clock": clock,
            },
            "metrics": {
                "initial_capital_eur": init_cap,
                "risk_tier": meta.get("risk_tier", "PADRAO"),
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
                "open_units_count": open_units_cnt,
                "max_total_units": max_total_units_cfg,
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

    def get_arena_dashboard(self) -> dict[str, Any]:
        """Aggregates Leaderboard (sorted by P&L %), 6 overlaid Equity Curves (% normalized & € absolute), and chronological Arena Feed."""
        clock = get_us_market_session()
        dashboards = {bid: self.get_dashboard(bid, include_extended_quotes=False) for bid in BOT_IDS}

        leaderboard: list[dict[str, Any]] = []
        all_dates_set: set[str] = set()
        per_bot_date_eq: dict[str, dict[str, float]] = {}

        for bid in BOT_IDS:
            d = dashboards[bid]
            m = d["metrics"]
            c = d["config"]
            meta = d["meta"]
            leaderboard.append(
                {
                    "bot_id": bid,
                    "label": meta["label"],
                    "short_label": meta["short_label"],
                    "color": meta["color"],
                    "emoji": meta["emoji"],
                    "risk_tier": meta.get("risk_tier", "PADRAO"),
                    "initial_capital_eur": m["initial_capital_eur"],
                    "enabled": bool(c["enabled"]),
                    "equity_eur": m["equity_eur"],
                    "cash_eur": m["cash_eur"],
                    "invested_eur": m["invested_eur"],
                    "total_pnl_eur": m["total_pnl_eur"],
                    "total_pnl_pct": m["total_pnl_pct"],
                    "win_rate_pct": m["win_rate_pct"],
                    "profit_factor": m["profit_factor"],
                    "max_drawdown_pct": m["max_drawdown_pct"],
                    "open_positions_count": m["open_positions_count"],
                    "max_positions": m["max_positions"],
                    "open_units_count": m["open_units_count"],
                    "max_total_units": m["max_total_units"],
                    "closed_trades_count": m["closed_trades_count"],
                    "wins": m["wins"],
                    "losses": m["losses"],
                    "last_cycle_at": c.get("last_cycle_at"),
                }
            )
            dmap: dict[str, float] = {}
            for pt in d["equity_curve"]:
                if pt["label"] != "Início":
                    all_dates_set.add(pt["label"])
                    dmap[pt["label"]] = float(pt["equity"])
            per_bot_date_eq[bid] = dmap

        # Fair ranking across 500€ vs 1.000€ capital bases: sort by P&L % DESC first!
        leaderboard.sort(key=lambda x: (-x["total_pnl_pct"], -x["equity_eur"], x["bot_id"]))
        for idx, row in enumerate(leaderboard, start=1):
            row["rank"] = idx

        # Build aligned multi-curve overlay in BOTH normalized % Return (from 0.0%) and absolute € Equity
        sorted_dates = sorted(all_dates_set)
        labels = ["Início"] + sorted_dates
        series_eur: dict[str, list[float]] = {}
        series_pct: dict[str, list[float]] = {}
        for bid in BOT_IDS:
            init_cap = float(dashboards[bid]["metrics"]["initial_capital_eur"])
            vals_eur = [init_cap]
            vals_pct = [0.0]
            last_val = init_cap
            dmap = per_bot_date_eq[bid]
            for dt in sorted_dates:
                if dt in dmap:
                    last_val = dmap[dt]
                vals_eur.append(round(last_val, 2))
                vals_pct.append(round(((last_val - init_cap) / max(init_cap, 0.01)) * 100.0, 2))
            series_eur[bid] = vals_eur
            series_pct[bid] = vals_pct

        # Chronological Arena Feed (latest 15 non-rejection actions across all 6 bots, including PYRAMID_ADD)
        with self.db.connect() as conn:
            feed_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM bot_decision_log
                    WHERE decision IN ('EXECUTED_BUY', 'PYRAMID_ADD', 'PARTIAL_2R', 'HOLD_8W_RULE', 'EXECUTED_SELL', 'SYSTEM')
                    ORDER BY created_at DESC LIMIT 15
                    """
                ).fetchall()
            ]
        recent_feed: list[dict[str, Any]] = []
        for fr in feed_rows:
            bid = fr.get("bot_id") or "minervini"
            meta = BOT_META.get(bid, BOT_META["minervini"])
            recent_feed.append(
                {
                    **fr,
                    "bot_label": meta["short_label"],
                    "bot_color": meta["color"],
                    "bot_emoji": meta["emoji"],
                }
            )

        active_cnt = sum(1 for row in leaderboard if row["enabled"])
        last_cycles = [row["last_cycle_at"] for row in leaderboard if row.get("last_cycle_at")]
        last_monitors = [dashboards[b]["config"].get("last_monitor_at") for b in BOT_IDS if dashboards[b]["config"].get("last_monitor_at")]

        return {
            "summary": {
                "active_bots_count": active_cnt,
                "total_bots_count": len(BOT_IDS),
                "total_equity_eur": round(sum(r["equity_eur"] for r in leaderboard), 2),
                "total_initial_eur": round(sum(dashboards[b]["metrics"]["initial_capital_eur"] for b in BOT_IDS), 2),
                "total_open_positions": sum(r["open_positions_count"] for r in leaderboard),
                "us_market_open_now": bool(clock["is_regular_open"]),
                "market_clock": clock,
                "last_cycle_at": max(last_cycles) if last_cycles else None,
                "last_monitor_at": max(last_monitors) if last_monitors else None,
            },
            "leaderboard": leaderboard,
            "overlay_equity_curves": {
                "labels": labels,
                "series": series_eur,
                "series_eur": series_eur,
                "series_pct": series_pct,
                "meta": {
                    bid: {
                        "label": BOT_META[bid]["short_label"],
                        "color": BOT_META[bid]["color"],
                        "emoji": BOT_META[bid]["emoji"],
                        "initial_capital_eur": float(dashboards[bid]["metrics"]["initial_capital_eur"]),
                        "risk_tier": BOT_META[bid].get("risk_tier", "PADRAO"),
                    }
                    for bid in BOT_IDS
                },
            },
            "recent_feed": recent_feed,
            "bots_meta": {
                bid: {**BOT_META[bid], "allowed_trailing_modes": list(BOT_META[bid]["allowed_trailing_modes"])}
                for bid in BOT_IDS
            },
            "telegram_status": self.notifier.get_channel_status(),
            "cloud_backup": cloud_backup_service.get_status(),
        }


bot_trader_service = AutonomousBotTraderService()
