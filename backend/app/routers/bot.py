from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.bot_trader import bot_trader_service
from app.services.cloud_backup import cloud_backup_service
from app.services.notifications import notification_service

router = APIRouter(prefix="/api/bot", tags=["Bot Trader Autónomo"])


class BotConfigUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    slippage_fee_pct: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    trailing_ma_mode: Optional[str] = None
    max_stop_pct: Optional[float] = Field(default=None, ge=2.0, le=7.0)
    cooldown_days: Optional[int] = Field(default=None, ge=0, le=30)
    min_vcp_score: Optional[float] = Field(default=None, ge=40.0, le=95.0)
    max_positions: Optional[int] = Field(default=None, ge=1, le=15)
    allow_red_macro_test_mode: Optional[bool] = None
    max_positions_per_sector: Optional[int] = Field(default=None, ge=1, le=7)
    max_crypto_positions: Optional[int] = Field(default=None, ge=1, le=7)


class BotToggleRequest(BaseModel):
    enabled: Optional[bool] = None


class BotResetRequest(BaseModel):
    initial_capital_eur: float = Field(default=500.0, ge=50.0, le=1_000_000.0)


class BotRunCycleRequest(BaseModel):
    asset_type: Optional[str] = None
    ignore_market_hours: bool = False


@router.get("/dashboard")
def get_bot_dashboard():
    return bot_trader_service.get_dashboard()


@router.put("/config")
def update_bot_config(payload: BotConfigUpdateRequest):
    try:
        cfg = bot_trader_service.update_config(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "ok",
        "config": {
            **cfg,
            "enabled": bool(cfg["enabled"]),
            "allow_red_macro_test_mode": bool(cfg.get("allow_red_macro_test_mode", 0)),
        },
        "dashboard": bot_trader_service.get_dashboard(),
    }


@router.post("/toggle")
def toggle_bot(payload: Optional[BotToggleRequest] = None):
    cur = bot_trader_service.get_config()
    if payload is not None and payload.enabled is not None:
        target = bool(payload.enabled)
    else:
        target = not bool(cur["enabled"])
    cfg = bot_trader_service.update_config({"enabled": target})
    return {
        "status": "ok",
        "enabled": bool(cfg["enabled"]),
        "dashboard": bot_trader_service.get_dashboard(),
    }


@router.post("/reset")
def reset_bot_portfolio(payload: Optional[BotResetRequest] = None):
    cap = payload.initial_capital_eur if payload is not None else 500.0
    bot_trader_service.reset_portfolio(initial_capital_eur=cap)
    return {
        "status": "ok",
        "dashboard": bot_trader_service.get_dashboard(),
    }


@router.post("/run-cycle")
def run_bot_cycle_manual(payload: Optional[BotRunCycleRequest] = None):
    asset_type = payload.asset_type if payload is not None else None
    ignore_hours = payload.ignore_market_hours if payload is not None else False
    if asset_type not in (None, "stock", "crypto"):
        raise HTTPException(status_code=400, detail="asset_type inválido (usa 'stock', 'crypto' ou null).")
    res = bot_trader_service.run_trading_cycle(
        asset_type=asset_type,
        respect_market_hours=not ignore_hours,
        force_when_paused=True,
    )
    return {
        "status": "ok",
        "result": res,
        "dashboard": bot_trader_service.get_dashboard(),
    }


@router.post("/positions/{position_id}/close")
def manual_close_bot_position(position_id: int):
    try:
        closed = bot_trader_service.manual_close_position(position_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "status": "ok",
        "closed_trade": closed,
        "dashboard": bot_trader_service.get_dashboard(),
    }


@router.post("/test-telegram")
def test_bot_telegram():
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

    dash = bot_trader_service.get_dashboard()
    m = dash["metrics"]
    cfg = dash["config"]
    state_str = "ATIVO" if cfg["enabled"] else "PAUSADO"
    sent = notification_service.dispatch(
        title="Teste Bot Trader Autónomo (SEPA/VCP)",
        message=(
            f"Ligação Telegram confirmada!\n"
            f"Estado: {state_str} | Trailing: {cfg['trailing_ma_mode']} | Slippage: {cfg['slippage_fee_pct']:.2f}%\n"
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
        "dashboard": bot_trader_service.get_dashboard(),
        "message": (
            f"Backup cloud guardado na branch '{cloud_backup_service.branch}' com sucesso!"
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
        "dashboard": bot_trader_service.get_dashboard(),
        "message": (
            "Estado restaurado a partir do backup cloud com sucesso!"
            if res.get("restored")
            else (
                "Nenhum backup cloud encontrado ainda na branch de backup."
                if res.get("status") == "empty_remote"
                else f"Falha no restauro cloud: {res.get('error', 'erro desconhecido')}"
            )
        ),
    }
