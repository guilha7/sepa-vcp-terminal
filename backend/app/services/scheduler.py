import gc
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
from app.services.market_clock import NY_TZ, is_us_post_close_window, is_us_regular_open
from app.services.notifications import notification_service
from app.services.paper_trading import paper_trading_service
from app.services.scanner_service import run_sepa_vcp_scan

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None
_warmup_started = False
# Serialize heavy pandas/yfinance background jobs so Render Free Tier (512 MB RAM) never OOM-spikes on overlap
_HEAVY_JOB_LOCK = threading.Lock()


def _run_startup_warmup() -> None:
    """Silently pre-warms Macro & Scanner SQLite cache right after server boot (especially helpful on Render Free Tier)."""
    if not _HEAVY_JOB_LOCK.acquire(timeout=1):
        return
    try:
        logger.info("[Warmup] A pré-carregar Macro & Scanner em background após arranque...")
        compute_macro_and_rotation(force_refresh=False)
        run_sepa_vcp_scan(asset_type=None, force_refresh=False)
        logger.info("[Warmup] Cache inicial Macro + Scanner pronta!")
    except Exception as exc:
        logger.warning("[Warmup] Pré-aquecimento inicial incompleto: %s", exc)
    finally:
        gc.collect()
        _HEAVY_JOB_LOCK.release()


def _job_refresh_macro() -> None:
    if not _HEAVY_JOB_LOCK.acquire(timeout=2):
        return
    try:
        logger.info("[Scheduler] A atualizar ambiente macro e rotação setorial...")
        compute_macro_and_rotation(force_refresh=True)
    except Exception as exc:
        logger.warning("[Scheduler] Falha na atualização macro: %s", exc)
    finally:
        gc.collect()
        _HEAVY_JOB_LOCK.release()


def _job_refresh_paper_trading() -> None:
    try:
        logger.info("[Scheduler] A verificar P&L, Alvo 2R/Breakeven, Stop-Loss e Alertas de Preço...")
        paper_trading_service.update_open_positions_with_prices(force_refresh=True)
        notification_service.check_price_alerts(force_refresh=True)
    except Exception as exc:
        logger.warning("[Scheduler] Falha na atualização de Paper Trading/Alertas: %s", exc)


def _job_refresh_scanner() -> None:
    if not _HEAVY_JOB_LOCK.acquire(timeout=2):
        return
    try:
        logger.info("[Scheduler] A executar scan automático SEPA/VCP...")
        run_sepa_vcp_scan(asset_type=None, force_refresh=True)
        db.cache_purge_expired()
    except Exception as exc:
        logger.warning("[Scheduler] Falha no scan automático SEPA/VCP: %s", exc)
    finally:
        gc.collect()
        _HEAVY_JOB_LOCK.release()


def _job_bot_scan_stocks() -> None:
    """
    Runs strictly during US Regular Session (`America/New_York`: 09:30–16:00 ET, or 09:30–13:00 ET half-days).
    NEVER runs on NYSE/Nasdaq holidays, Pre-Market, After-Hours, or 23/5 Overnight!
    """
    if not is_us_regular_open():
        return
    if not _HEAVY_JOB_LOCK.acquire(timeout=45):
        logger.info("[Arena Scheduler] Ciclo Ações adiado — outro job pesado em curso.")
        return
    try:
        res = bot_trader_service.run_arena_cycle(
            asset_type="stock",
            respect_market_hours=True,
            force_when_paused=False,
        )
        if res.get("status") not in ("paused", "market_closed"):
            logger.info(
                "[Arena Scheduler] Ciclo Ações NY (%s) concluído: %d abertas, %d rejeitadas.",
                ", ".join(res.get("active_bots") or []),
                len(res.get("opened") or []),
                res.get("rejected") or 0,
            )
    except Exception as exc:
        logger.warning("[Arena Scheduler] Falha no ciclo autónomo de Ações: %s", exc)
    finally:
        gc.collect()
        _HEAVY_JOB_LOCK.release()


def _job_bot_scan_crypto() -> None:
    if not _HEAVY_JOB_LOCK.acquire(timeout=45):
        logger.info("[Arena Scheduler] Ciclo Cripto adiado — outro job pesado em curso.")
        return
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
    finally:
        gc.collect()
        _HEAVY_JOB_LOCK.release()


def _job_bot_monitor_positions() -> None:
    """
    5-minute deduplicated monitor across all 6 bots:
    - Crypto: 24/7
    - US Stocks: STRICTLY during `is_us_regular_open()` OR `is_us_post_close_window()` (16:00–16:25 ET / 13:00–13:25 ET half-days).
      NEVER executes stops/pyramids on Overnight 23/5, Pre-Market, or After-Hours!
    """
    try:
        all_cfgs = bot_trader_service.get_all_configs()
        if not any(c.get("enabled") for c in all_cfgs.values()):
            return
        stocks_eligible = is_us_regular_open() or is_us_post_close_window()
        asset_scope = None if stocks_eligible else "crypto"
        if not _HEAVY_JOB_LOCK.acquire(timeout=25):
            return
        try:
            res = bot_trader_service.monitor_open_positions(
                asset_filter=asset_scope,
                force_refresh=True,
                respect_market_hours=True,
                bot_id=None,  # 1 fetch per unique open ticker across all 6 bots!
            )
            if res.get("partials") or res.get("pyramids") or res.get("closed"):
                logger.info(
                    "[Arena Scheduler] Monitorização 5m (%s): %d parciais, %d piramidações, %d fechos.",
                    asset_scope or "all",
                    len(res.get("partials") or []),
                    len(res.get("pyramids") or []),
                    len(res.get("closed") or []),
                )
        finally:
            gc.collect()
            _HEAVY_JOB_LOCK.release()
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

    # Native America/New_York scheduler timezone (DST-proof across Portugal <-> US switches!)
    # Heavy jobs are explicitly staggered across distinct minutes so they NEVER collide on _HEAVY_JOB_LOCK:
    # - bot_scan_stocks      : :00, :15, :30, :45 (Mon-Fri 09-15 ET, gated by is_us_regular_open)
    # - bot_scan_crypto      : :05, :20, :35, :50 (24/7 — permanently offset +5m from stocks & macro!)
    # - macro_refresh        : :09, :24, :39, :54 (or configured interval, offset from stocks & crypto!)
    # - bot_monitor_positions: :02, :07, :12, :17, ... (5m offset +2m from scans)
    _scheduler = BackgroundScheduler(timezone=NY_TZ)
    macro_mins = max(settings.scheduler_macro_minutes, 5)
    if macro_mins == 15:
        _scheduler.add_job(
            _job_refresh_macro,
            "cron",
            minute="9,24,39,54",
            timezone=NY_TZ,
            id="macro_refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    else:
        _scheduler.add_job(
            _job_refresh_macro,
            "interval",
            minutes=macro_mins,
            id="macro_refresh",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    _scheduler.add_job(
        _job_refresh_paper_trading,
        "interval",
        minutes=max(settings.scheduler_paper_minutes, 2),
        id="paper_trading_monitor",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    _scheduler.add_job(
        _job_refresh_scanner,
        "interval",
        hours=max(settings.scheduler_scan_hours, 1),
        id="sepa_vcp_scanner",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # US Equities scan: strictly Mon-Fri during America/New_York Regular Session hours (gated by is_us_regular_open)
    _scheduler.add_job(
        _job_bot_scan_stocks,
        "cron",
        day_of_week="mon-fri",
        hour="9-15",
        minute="0,15,30,45",
        timezone=NY_TZ,
        id="bot_scan_stocks",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Crypto 24/7 scan: permanently staggered at :05/:20/:35/:50 so it NEVER collides with stocks (:00) or macro (:09)!
    _scheduler.add_job(
        _job_bot_scan_crypto,
        "cron",
        minute="5,20,35,50",
        timezone=NY_TZ,
        id="bot_scan_crypto",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # 5-minute position monitor staggered at :02/:07/:12/... so it stays out of scan lock windows
    _scheduler.add_job(
        _job_bot_monitor_positions,
        "cron",
        minute="2,7,12,17,22,27,32,37,42,47,52,57",
        timezone=NY_TZ,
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
        "[Scheduler] APScheduler iniciado em America/New_York (Macro: %sm | Paper: %sm | Scanner: %sh | Bot Stocks: 09:30-16:00 ET / 15m | Crypto: 24/7 / 15m | Monitor: 5m).",
        settings.scheduler_macro_minutes,
        settings.scheduler_paper_minutes,
        settings.scheduler_scan_hours,
    )

    global _warmup_started
    is_test_env = bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)
    if not _warmup_started and not is_test_env:
        _warmup_started = True
        threading.Thread(target=_run_startup_warmup, name="startup-warmup", daemon=True).start()


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("[Scheduler] APScheduler parado.")
    _scheduler = None


def restart_scheduler() -> None:
    stop_scheduler()
    start_scheduler()
