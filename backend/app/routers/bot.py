from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.services.bot_strategies import BOT_META, validate_bot_id
from app.services.bot_trader import bot_trader_service
from app.services.cloud_backup import cloud_backup_service
from app.services.notifications import notification_service

router = APIRouter(prefix="/api/bot", tags=["Bot Trader Autónomo (Arena 6 Estratégias)"])


class BotConfigUpdateRequest(BaseModel):
    bot_id: Optional[str] = None
    enabled: Optional[bool] = None
    slippage_fee_pct: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    trailing_ma_mode: Optional[str] = None
    partial_exit_pct: Optional[float] = Field(default=None, ge=25.0, le=100.0)
    max_stop_pct: Optional[float] = Field(default=None, ge=2.0, le=25.0)
    cooldown_days: Optional[int] = Field(default=None, ge=0, le=30)
    min_vcp_score: Optional[float] = Field(default=None, ge=30.0, le=95.0)
    max_positions: Optional[int] = Field(default=None, ge=1, le=15)
    max_positions_per_sector: Optional[int] = Field(default=None, ge=1, le=7)
    max_crypto_positions: Optional[int] = Field(default=None, ge=1, le=7)
    # Connors RSI(2) specific
    rsi2_threshold: Optional[float] = Field(default=None, ge=2.0, le=15.0)
    connors_pure_no_stop: Optional[bool] = None
    max_hold_days: Optional[int] = Field(default=None, ge=0, le=60)
    # Turtle Trading with Pyramiding specific
    risk_per_unit_pct: Optional[float] = Field(default=None, ge=0.5, le=5.0)
    max_pyramid_units: Optional[int] = Field(default=None, ge=1, le=4)
    max_total_units: Optional[int] = Field(default=None, ge=2, le=24)
    turtle_system_mode: Optional[str] = None


class BotToggleRequest(BaseModel):
    bot_id: Optional[str] = None
    enabled: Optional[bool] = None


class BotToggleAllRequest(BaseModel):
    enabled: bool


class BotResetRequest(BaseModel):
    bot_id: Optional[str] = None
    initial_capital_eur: Optional[float] = Field(default=None, ge=50.0, le=1_000_000.0)


class BotRunCycleRequest(BaseModel):
    bot_id: Optional[str] = None  # None or 'all' => all 6 bots in 1 shared fetch
    asset_type: Optional[str] = None
    ignore_market_hours: bool = False


def _resolve_bot_id(body_bot_id: Optional[str], query_bot_id: Optional[str]) -> str:
    raw = body_bot_id or query_bot_id or "minervini"
    try:
        return validate_bot_id(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/arena")
def get_bot_arena():
    return bot_trader_service.get_arena_dashboard()


@router.get("/dashboard")
def get_bot_dashboard(bot_id: str = Query(default="minervini")):
    bid = _resolve_bot_id(None, bot_id)
    return bot_trader_service.get_dashboard(bot_id=bid)


@router.put("/config")
def update_bot_config(payload: BotConfigUpdateRequest, bot_id: Optional[str] = Query(default=None)):
    bid = _resolve_bot_id(payload.bot_id, bot_id)
    updates = payload.model_dump(exclude_none=True, exclude={"bot_id"})
    try:
        cfg = bot_trader_service.update_config(updates, bot_id=bid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "ok",
        "bot_id": bid,
        "config": {**cfg, "enabled": bool(cfg["enabled"])},
        "dashboard": bot_trader_service.get_dashboard(bot_id=bid),
        "arena": bot_trader_service.get_arena_dashboard(),
    }


@router.post("/toggle")
def toggle_bot(payload: Optional[BotToggleRequest] = None, bot_id: Optional[str] = Query(default=None)):
    bid = _resolve_bot_id(payload.bot_id if payload else None, bot_id)
    cur = bot_trader_service.get_config(bot_id=bid)
    if payload is not None and payload.enabled is not None:
        target = bool(payload.enabled)
    else:
        target = not bool(cur["enabled"])
    cfg = bot_trader_service.update_config({"enabled": target}, bot_id=bid)
    return {
        "status": "ok",
        "bot_id": bid,
        "enabled": bool(cfg["enabled"]),
        "dashboard": bot_trader_service.get_dashboard(bot_id=bid),
        "arena": bot_trader_service.get_arena_dashboard(),
    }


@router.post("/toggle-all")
def toggle_all_bots(payload: BotToggleAllRequest):
    arena = bot_trader_service.toggle_all_bots(enabled=payload.enabled)
    return {
        "status": "ok",
        "enabled": bool(payload.enabled),
        "arena": arena,
    }


@router.post("/reset")
def reset_bot_portfolio(payload: Optional[BotResetRequest] = None, bot_id: Optional[str] = Query(default=None)):
    bid = _resolve_bot_id(payload.bot_id if payload else None, bot_id)
    cap = payload.initial_capital_eur if (payload is not None and payload.initial_capital_eur is not None) else None
    dash = bot_trader_service.reset_portfolio(initial_capital_eur=cap, bot_id=bid)
    return {
        "status": "ok",
        "bot_id": bid,
        "dashboard": dash,
        "arena": bot_trader_service.get_arena_dashboard(),
    }


@router.post("/run-cycle")
def run_bot_cycle_manual(payload: Optional[BotRunCycleRequest] = None, bot_id: Optional[str] = Query(default=None)):
    req_bid = (payload.bot_id if payload else None) or bot_id
    asset_type = payload.asset_type if payload is not None else None
    ignore_hours = payload.ignore_market_hours if payload is not None else False
    if asset_type not in (None, "stock", "crypto"):
        raise HTTPException(status_code=400, detail="asset_type inválido (usa 'stock', 'crypto' ou null).")

    if not req_bid or req_bid.strip().lower() == "all":
        res = bot_trader_service.run_arena_cycle(
            asset_type=asset_type,
            respect_market_hours=not ignore_hours,
            force_when_paused=True,
        )
        return {
            "status": "ok",
            "mode": "arena",
            "result": res,
            "arena": bot_trader_service.get_arena_dashboard(),
        }

    bid = _resolve_bot_id(req_bid, None)
    res = bot_trader_service.run_trading_cycle(
        asset_type=asset_type,
        respect_market_hours=not ignore_hours,
        force_when_paused=True,
        bot_id=bid,
    )
    return {
        "status": "ok",
        "mode": "single",
        "bot_id": bid,
        "result": res,
        "dashboard": bot_trader_service.get_dashboard(bot_id=bid),
        "arena": bot_trader_service.get_arena_dashboard(),
    }


@router.post("/positions/{position_id}/close")
def manual_close_bot_position(position_id: int):
    try:
        closed = bot_trader_service.manual_close_position(position_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    bid = closed.get("bot_id") or "minervini"
    return {
        "status": "ok",
        "bot_id": bid,
        "closed_trade": closed,
        "dashboard": bot_trader_service.get_dashboard(bot_id=bid),
        "arena": bot_trader_service.get_arena_dashboard(),
    }


@router.post("/test-telegram")
def test_bot_telegram(bot_id: str = Query(default="minervini")):
    bid = _resolve_bot_id(None, bot_id)
    meta = BOT_META[bid]
    channels = notification_service.get_channel_status()
    if not channels["telegram_configured"]:
        return {
            "status": "not_configured",
            "sent": {"telegram": False, "discord": False, "errors": []},
            "channels": channels,
            "message": (
                "Telegram não configurado (fallback silencioso ativo). "
                "Define TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no .env ou em Alertas."
            ),
        }

    dash = bot_trader_service.get_dashboard(bot_id=bid)
    m = dash["metrics"]
    cfg = dash["config"]
    state_str = "ATIVO" if cfg["enabled"] else "PAUSADO"
    sent = notification_service.dispatch(
        title=f"{meta['emoji']} {meta['tg_prefix']} Teste Arena Bot Trader",
        message=(
            f"Ligação Telegram confirmada!\n"
            f"Bot: {meta['label']} | Estado: {state_str} | Trailing: {cfg['trailing_ma_mode']}\n"
            f"Equity: {m['equity_eur']:.2f}€ | Saldo: {m['cash_eur']:.2f}€ | Posições: {m['open_positions_count']}/{m['max_positions']}"
        ),
        level="info",
        category="BOT_TEST",
        persist_alert=True,
    )
    return {
        "status": "ok" if sent.get("telegram") else "error",
        "sent": sent,
        "channels": channels,
        "message": (
            "Mensagem de teste enviada para o Telegram com sucesso!"
            if sent.get("telegram")
            else f"Falha no envio Telegram: {', '.join(sent.get('errors') or ['erro desconhecido'])}"
        ),
    }


@router.post("/backup/sync")
def trigger_cloud_backup_sync():
    if not cloud_backup_service.is_configured():
        return {
            "status": "not_configured",
            "cloud_backup": cloud_backup_service.get_status(),
            "message": (
                "Persistência Cloud não configurada. Define GITHUB_BACKUP_TOKEN nas Environment Variables do Render "
                "(Fine-Grained PAT com permissão Contents: Read & Write)."
            ),
        }
    res = cloud_backup_service.sync_to_cloud(reason="manual_ui", force=True)
    return {
        "status": res.get("status", "error"),
        "result": res,
        "cloud_backup": cloud_backup_service.get_status(),
        "dashboard": bot_trader_service.get_dashboard("minervini"),
        "arena": bot_trader_service.get_arena_dashboard(),
        "message": (
            f"Backup cloud dos 6 bots guardado na branch '{cloud_backup_service.branch}' com sucesso!"
            if res.get("status") == "ok"
            else f"Falha no backup cloud: {res.get('error', 'erro desconhecido')}"
        ),
    }


@router.post("/backup/restore")
def trigger_cloud_backup_restore():
    if not cloud_backup_service.is_configured():
        return {
            "status": "not_configured",
            "cloud_backup": cloud_backup_service.get_status(),
            "message": "Persistência Cloud não configurada (GITHUB_BACKUP_TOKEN em falta).",
        }
    res = cloud_backup_service.restore_from_cloud(force=True)
    return {
        "status": res.get("status", "error"),
        "result": res,
        "cloud_backup": cloud_backup_service.get_status(),
        "dashboard": bot_trader_service.get_dashboard("minervini"),
        "arena": bot_trader_service.get_arena_dashboard(),
        "message": (
            "Estado dos 6 bots restaurado a partir do backup cloud com sucesso!"
            if res.get("restored")
            else (
                "Nenhum backup cloud encontrado ainda na branch de backup."
                if res.get("status") == "empty_remote"
                else f"Falha no restauro cloud: {res.get('error', 'erro desconhecido')}"
            )
        ),
    }
