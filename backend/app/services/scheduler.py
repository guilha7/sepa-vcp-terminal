import logging
import os
import sys
import threading
from apscheduler.schedulers.background import BackgroundScheduler

from app.config import settings
from app.database import db
from app.services.bot_trader import bot_trader_service
from app.services.cloud_backup import cloud_backup_service
from app.services.macro_rotation import compute_macro_and_rotation
from app.services.notifications import notification_service
from app.services.paper_trading import paper_trading_service
from app.services.scanner_service import run_sepa_vcp_scan

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None
_warmup_started = False


def _run_startup_warmup() -> None:
    """Silently pre-warms Macro & Scanner SQLite cache right after server boot (especially helpful on Render Free Tier)."""
    try:
        logger.info("[Warmup] A pré-carregar Macro & Scanner em background após arranque...")
        compute_macro_and_rotation(force_refresh=False)
        run_sepa_vcp_scan(asset_type=None, force_refresh=False)
        logger.info("[Warmup] Cache inicial Macro + Scanner pronta!")
    except Exception as exc:
        logger.warning("[Warmup] Pré-aquecimento inicial incompleto: %s", exc)


def _job_refresh_macro() -> None:
    try:
        logger.info("[Scheduler] A atualizar ambiente macro e rotação setorial...")
        compute_macro_and_rotation(force_refresh=True)
    except Exception as exc:
        logger.warning("[Scheduler] Falha na atualização macro: %s", exc)


def _job_refresh_paper_trading() -> None:
    try:
        logger.info("[Scheduler] A verificar P&L, Alvo 2R/Breakeven, Stop-Loss e Alertas de Preço...")
        paper_trading_service.update_open_positions_with_prices(force_refresh=True)
        notification_service.check_price_alerts(force_refresh=True)
    except Exception as exc:
        logger.warning("[Scheduler] Falha na atualização de Paper Trading/Alertas: %s", exc)


def _job_refresh_scanner() -> None:
    try:
        logger.info("[Scheduler] A executar scan automático SEPA/VCP...")
        run_sepa_vcp_scan(asset_type=None, force_refresh=True)
        db.cache_purge_expired()
    except Exception as exc:
        logger.warning("[Scheduler] Falha no scan automático SEPA/VCP: %s", exc)


def _job_bot_scan_stocks() -> None:
    try:
        res = bot_trader_service.run_arena_cycle(
            asset_type="stock",
            respect_market_hours=True,
            force_when_paused=False,
        )
        if res.get("status") not in ("paused", "market_closed"):
            logger.info(
                "[Arena Scheduler] Ciclo Ações (%s) concluído: %d abertas, %d rejeitadas.",
                ", ".join(res.get("active_bots") or []),
                len(res.get("opened") or []),
                res.get("rejected") or 0,
            )
    except Exception as exc:
        logger.warning("[Arena Scheduler] Falha no ciclo autónomo de Ações: %s", exc)


def _job_bot_scan_crypto() -> None:
    try:
        res = bot_trader_service.run_arena_cycle(
            asset_type="crypto",
            respect_market_hours=False,
            force_when_paused=False,
        )
        if res.get("status") != "paused":
            logger.info(
                "[Arena Scheduler] Ciclo Cripto 24/7 (%s) concluído: %d abertas, %d rejeitadas.",
                ", ".join(res.get("active_bots") or []),
                len(res.get("opened") or []),
                res.get("rejected") or 0,
            )
    except Exception as exc:
        logger.warning("[Arena Scheduler] Falha no ciclo autónomo de Cripto: %s", exc)


def _job_bot_monitor_positions() -> None:
    try:
        all_cfgs = bot_trader_service.get_all_configs()
        if not any(c.get("enabled") for c in all_cfgs.values()):
            return
        res = bot_trader_service.monitor_open_positions(
            asset_filter=None,
            force_refresh=True,
            respect_market_hours=True,
            bot_id=None,  # 1 fetch per unique open ticker across all 4 bots!
        )
        if res.get("partials") or res.get("closed"):
            logger.info(
                "[Arena Scheduler] Monitorização 5m: %d parciais, %d fechos.",
                len(res.get("partials") or []),
                len(res.get("closed") or []),
            )
    except Exception as exc:
        logger.warning("[Arena Scheduler] Falha na monitorização de posições da Arena: %s", exc)


def _job_cloud_backup_sync() -> None:
    try:
        cloud_backup_service.sync_to_cloud(reason="periodic_15m", force=False)
    except Exception as exc:
        logger.warning("[CloudBackup] Falha na sincronização periódica: %s", exc)


def start_scheduler() -> None:
    global _scheduler
    if not settings.scheduler_enabled:
        logger.info("[Scheduler] Desativado via .env (SCHEDULER_ENABLED=false).")
        return
    if _scheduler is not None and _scheduler.running:
        return

    _scheduler = BackgroundScheduler(timezone="UTC")
    _scheduler.add_job(
        _job_refresh_macro,
        "interval",
        minutes=max(settings.scheduler_macro_minutes, 5),
        id="macro_refresh",
        replace_existing=True,
    )
    _scheduler.add_job(
        _job_refresh_paper_trading,
        "interval",
        minutes=max(settings.scheduler_paper_minutes, 2),
        id="paper_trading_monitor",
        replace_existing=True,
    )
    _scheduler.add_job(
        _job_refresh_scanner,
        "interval",
        hours=max(settings.scheduler_scan_hours, 1),
        id="sepa_vcp_scanner",
        replace_existing=True,
    )
    _scheduler.add_job(
        _job_bot_scan_stocks,
        "interval",
        minutes=15,
        id="bot_scan_stocks",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.add_job(
        _job_bot_scan_crypto,
        "interval",
        minutes=15,
        id="bot_scan_crypto",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.add_job(
        _job_bot_monitor_positions,
        "interval",
        minutes=5,
        id="bot_monitor_positions",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.add_job(
        _job_cloud_backup_sync,
        "interval",
        minutes=15,
        id="cloud_backup_sync",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.start()
    logger.info(
        "[Scheduler] APScheduler iniciado (Macro: %sm | Paper Stop: %sm | Scanner: %sh | Bot Stocks/Crypto: 15m | Bot Monitor: 5m).",
        settings.scheduler_macro_minutes,
        settings.scheduler_paper_minutes,
        settings.scheduler_scan_hours,
    )

    global _warmup_started
    is_test_env = bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)
    if not _warmup_started and not is_test_env:
        _warmup_started = True
        timer = threading.Timer(3.0, _run_startup_warmup)
        timer.daemon = True
        timer.start()


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("[Scheduler] APScheduler parado.")
    _scheduler = None


def restart_scheduler() -> None:
    stop_scheduler()
    start_scheduler()
