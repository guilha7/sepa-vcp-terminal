"""
Central US Market Clock & Official NYSE/Nasdaq Calendar (Native America/New_York + 23/5 Regime).

Replaces all hardcoded Europe/Lisbon hours with dynamic ZoneInfo("America/New_York") calculations,
automatically eliminating Portugal/US DST drift weeks, honoring official NYSE/Nasdaq holidays and
13:00 ET early-close half-days, and classifying the full 23/5 US trading cycle:

- REGULAR        : Mon–Fri 09:30–16:00 ET (or 09:30–13:00 ET on half-days) -> ONLY window for bot execution!
- PRE_MARKET     : Mon–Fri 04:00–09:30 ET (indicative only; bots wait)
- AFTER_HOURS    : Mon–Fri 16:00–20:00 ET (or 13:00–17:00 ET on half-days; indicative only; bots wait)
- OVERNIGHT_23_5 : Sun–Thu 21:00–04:00 ET (Nasdaq / NYSE Arca / Cboe EDGX; 03:55–04:00 5m technical pause)
- DAILY_PAUSE    : Mon–Thu 20:00–21:00 ET (1h daily technical pause) & 03:55–04:00 ET (5m transition)
- WEEKEND_CLOSED : Fri 20:00 ET (or 17:00 ET on half-day Fri) until Sun 21:00 ET
- HOLIDAY_CLOSED : Official NYSE/Nasdaq full-day market holidays
"""

from datetime import date, datetime, time as dtime, timedelta, timezone
from functools import lru_cache
from typing import Any, Optional
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
LISBON_TZ = ZoneInfo("Europe/Lisbon")

REGULAR_OPEN_MIN = 9 * 60 + 30        # 09:30 ET
REGULAR_CLOSE_MIN = 16 * 60           # 16:00 ET (normal)
HALF_DAY_CLOSE_MIN = 13 * 60          # 13:00 ET (early close)
PRE_MARKET_OPEN_MIN = 4 * 60          # 04:00 ET
OVERNIGHT_TECH_PAUSE_MIN = 3 * 60 + 55  # 03:55 ET (5m tech pause before 04:00 Pre-Market)
AFTER_HOURS_CLOSE_MIN = 20 * 60       # 20:00 ET (normal)
HALF_DAY_AFTER_CLOSE_MIN = 17 * 60    # 17:00 ET (early close extended end)
OVERNIGHT_OPEN_MIN = 21 * 60          # 21:00 ET


def _gregorian_easter(year: int) -> date:
    """Meeus/Jones/Butcher algorithm for Gregorian Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Returns the n-th occurrence (1-indexed) of weekday (0=Mon..6=Sun) in month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return date(year, month, 1 + offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Returns the last occurrence of weekday (0=Mon..6=Sun) in month."""
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _observed_date(d: date) -> Optional[date]:
    """NYSE/Nasdaq observed rule: Saturday -> Friday, Sunday -> Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=16)
def get_us_holidays_for_year(year: int) -> dict[date, str]:
    """Returns official NYSE/Nasdaq full-day market holidays {date: name_pt} for `year`."""
    holidays: dict[date, str] = {}

    # 1. New Year's Day (if Jan 1 is Saturday, NYSE does NOT observe on prior Dec 31)
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "Ano Novo (Observado)"
    elif nyd.weekday() < 5:
        holidays[nyd] = "Ano Novo"

    # 2. Martin Luther King Jr. Day (3rd Monday of Jan)
    holidays[_nth_weekday(year, 1, 0, 3)] = "Dia de Martin Luther King Jr."

    # 3. Washington's Birthday / Presidents' Day (3rd Monday of Feb)
    holidays[_nth_weekday(year, 2, 0, 3)] = "Dia dos Presidentes"

    # 4. Good Friday (Easter - 2 days)
    good_friday = _gregorian_easter(year) - timedelta(days=2)
    holidays[good_friday] = "Sexta-Feira Santa"

    # 5. Memorial Day (Last Monday of May)
    holidays[_last_weekday(year, 5, 0)] = "Memorial Day"

    # 6. Juneteenth (June 19)
    juneteenth = _observed_date(date(year, 6, 19))
    if juneteenth and juneteenth.year == year:
        holidays[juneteenth] = "Juneteenth"

    # 7. Independence Day (July 4)
    july4 = _observed_date(date(year, 7, 4))
    if july4 and july4.year == year:
        holidays[july4] = "Dia da Independência (4 de Julho)"

    # 8. Labor Day (1st Monday of Sep)
    holidays[_nth_weekday(year, 9, 0, 1)] = "Labor Day"

    # 9. Thanksgiving Day (4th Thursday of Nov)
    holidays[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving"

    # 10. Christmas Day (Dec 25)
    xmas = _observed_date(date(year, 12, 25))
    if xmas and xmas.year == year:
        holidays[xmas] = "Dia de Natal"

    return holidays


@lru_cache(maxsize=16)
def get_us_half_days_for_year(year: int) -> dict[date, str]:
    """Returns official NYSE/Nasdaq 13:00 ET early-close half-days {date: name_pt} for `year`."""
    holidays = get_us_holidays_for_year(year)
    half_days: dict[date, str] = {}

    # 1. Day before Independence Day (July 3) if July 3 is Mon–Thu/Fri and not a full holiday
    july4 = date(year, 7, 4)
    july3 = date(year, 7, 3)
    if july4.weekday() in (1, 2, 3, 4) and july3 not in holidays:
        half_days[july3] = "Véspera 4 de Julho (Meia-Sessão 13:00 ET)"

    # 2. Black Friday (Friday after Thanksgiving)
    thanksgiving = _nth_weekday(year, 11, 3, 4)
    black_friday = thanksgiving + timedelta(days=1)
    if black_friday not in holidays:
        half_days[black_friday] = "Black Friday (Meia-Sessão 13:00 ET)"

    # 3. Christmas Eve (Dec 24) if Mon–Thu and not a full holiday
    xmas_eve = date(year, 12, 24)
    if xmas_eve.weekday() in (0, 1, 2, 3) and xmas_eve not in holidays:
        half_days[xmas_eve] = "Véspera de Natal (Meia-Sessão 13:00 ET)"

    return half_days


def is_us_holiday(d: date) -> tuple[bool, Optional[str]]:
    name = get_us_holidays_for_year(d.year).get(d)
    return (name is not None), name


def is_us_half_day(d: date) -> tuple[bool, Optional[str]]:
    name = get_us_half_days_for_year(d.year).get(d)
    return (name is not None), name


def is_us_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    hol, _ = is_us_holiday(d)
    return not hol


def get_us_regular_close_minute(d: date) -> int:
    half, _ = is_us_half_day(d)
    return HALF_DAY_CLOSE_MIN if half else REGULAR_CLOSE_MIN


def get_us_session_duration_minutes(d: date) -> int:
    return get_us_regular_close_minute(d) - REGULAR_OPEN_MIN  # 210 on half-days, 390 normal


def _to_ny(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(NY_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc).astimezone(NY_TZ)
    return now.astimezone(NY_TZ)


def _format_countdown(delta_seconds: float) -> str:
    total_mins = max(1, int((delta_seconds + 30) // 60))
    days, rem_m = divmod(total_mins, 1440)
    hours, mins = divmod(rem_m, 60)
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def _next_regular_open_ny(ny: datetime) -> datetime:
    cur_date = ny.date()
    m = ny.hour * 60 + ny.minute
    if is_us_trading_day(cur_date) and m < REGULAR_OPEN_MIN:
        return datetime.combine(cur_date, dtime(9, 30), tzinfo=NY_TZ)
    probe = cur_date + timedelta(days=1)
    for _ in range(10):
        if is_us_trading_day(probe):
            return datetime.combine(probe, dtime(9, 30), tzinfo=NY_TZ)
        probe += timedelta(days=1)
    return datetime.combine(cur_date + timedelta(days=1), dtime(9, 30), tzinfo=NY_TZ)


def is_us_regular_open(now: Optional[datetime] = None) -> bool:
    """True strictly during US Regular Trading Session (09:30–16:00 ET, or 09:30–13:00 ET on half-days)."""
    ny = _to_ny(now)
    d = ny.date()
    if not is_us_trading_day(d):
        return False
    m = ny.hour * 60 + ny.minute
    close_min = get_us_regular_close_minute(d)
    return REGULAR_OPEN_MIN <= m < close_min


def is_us_post_close_window(now: Optional[datetime] = None) -> bool:
    """True during the 25-min post-close official daily close check (16:00–16:25 ET, or 13:00–13:25 ET on half-days)."""
    ny = _to_ny(now)
    d = ny.date()
    if not is_us_trading_day(d):
        return False
    m = ny.hour * 60 + ny.minute
    close_min = get_us_regular_close_minute(d)
    return close_min <= m <= (close_min + 25)


def has_us_regular_closed_today(now: Optional[datetime] = None) -> bool:
    """True if today is a trading day and Regular Session has already closed (>= 16:00 ET or >= 13:00 ET half-day)."""
    ny = _to_ny(now)
    d = ny.date()
    if not is_us_trading_day(d):
        return True
    m = ny.hour * 60 + ny.minute
    return m >= get_us_regular_close_minute(d)


is_us_after_regular_close_today = has_us_regular_closed_today


is_us_after_regular_close_today = has_us_regular_closed_today


def is_first_us_hour(now: Optional[datetime] = None) -> bool:
    """True during the opening 65 minutes of US Regular Session (09:30–10:35 ET on trading days)."""
    ny = _to_ny(now)
    d = ny.date()
    if not is_us_trading_day(d):
        return False
    m = ny.hour * 60 + ny.minute
    return REGULAR_OPEN_MIN <= m <= (REGULAR_OPEN_MIN + 65)


def get_session_progress_ratio(now: Optional[datetime] = None) -> Optional[float]:
    """
    Returns elapsed fraction (0.0..1.0) of the current US Regular Session:
    - Uses 390 min on normal days (09:30–16:00 ET)
    - Uses 210 min on early-close half-days (09:30–13:00 ET) so Volume Run-Rate is never distorted!
    Returns None outside Regular Session.
    """
    ny = _to_ny(now)
    d = ny.date()
    if not is_us_trading_day(d):
        return None
    m = ny.hour * 60 + ny.minute
    close_min = get_us_regular_close_minute(d)
    if m < REGULAR_OPEN_MIN or m >= close_min:
        return None
    elapsed = (m - REGULAR_OPEN_MIN) + (ny.second / 60.0)
    duration = float(close_min - REGULAR_OPEN_MIN)  # 390.0 or 210.0
    return round(min(max(elapsed / duration, 0.0), 1.0), 4)


def get_us_market_session(now: Optional[datetime] = None) -> dict[str, Any]:
    """
    Returns complete real-time US market clock state under the 23/5 regime (America/New_York native),
    including dynamic Lisbon equivalent hours (handles DST shift weeks automatically!), holiday/half-day
    flags, countdown to next Regular open/close, and ready-to-render UI badge metadata.
    """
    ny = _to_ny(now)
    pt = ny.astimezone(LISBON_TZ)
    today = ny.date()
    tomorrow = today + timedelta(days=1)
    wd = ny.weekday()
    m = ny.hour * 60 + ny.minute

    hol_today, hol_name = is_us_holiday(today)
    half_today, half_name = is_us_half_day(today)
    hol_tomorrow, _ = is_us_holiday(tomorrow)

    close_min = HALF_DAY_CLOSE_MIN if half_today else REGULAR_CLOSE_MIN
    after_close_min = HALF_DAY_AFTER_CLOSE_MIN if half_today else AFTER_HOURS_CLOSE_MIN

    # Determine exact session state
    session: str
    if hol_today:
        session = "HOLIDAY_CLOSED"
    elif wd == 5:
        session = "WEEKEND_CLOSED"
    elif wd == 6:
        if m >= OVERNIGHT_OPEN_MIN:
            session = "HOLIDAY_CLOSED" if hol_tomorrow else "OVERNIGHT_23_5"
        else:
            session = "WEEKEND_CLOSED"
    else:
        # Mon–Fri non-holiday
        if m < OVERNIGHT_TECH_PAUSE_MIN:
            # 00:00–03:55 ET: continuation of Sun–Thu 21:00 ET Overnight 23/5 session
            session = "OVERNIGHT_23_5"
        elif m < PRE_MARKET_OPEN_MIN:
            # 03:55–04:00 ET: 5-minute technical transition pause
            session = "DAILY_PAUSE"
        elif m < REGULAR_OPEN_MIN:
            session = "PRE_MARKET"
        elif m < close_min:
            session = "REGULAR"
        elif m < after_close_min:
            session = "AFTER_HOURS"
        else:
            if wd == 4:
                session = "WEEKEND_CLOSED"
            elif m < OVERNIGHT_OPEN_MIN:
                session = "DAILY_PAUSE"
            else:
                session = "HOLIDAY_CLOSED" if hol_tomorrow else "OVERNIGHT_23_5"

    is_reg = session == "REGULAR"
    is_post_close = is_us_post_close_window(ny)
    is_extended = session in ("OVERNIGHT_23_5", "PRE_MARKET", "AFTER_HOURS")

    # Compute Lisbon dynamic Regular Session window for the active/next trading day
    ref_day = today if is_us_trading_day(today) else _next_regular_open_ny(ny).date()
    ref_half, _ = is_us_half_day(ref_day)
    ref_open_ny = datetime.combine(ref_day, dtime(9, 30), tzinfo=NY_TZ)
    ref_close_ny = datetime.combine(ref_day, dtime(13, 0) if ref_half else dtime(16, 0), tzinfo=NY_TZ)
    ref_open_pt = ref_open_ny.astimezone(LISBON_TZ)
    ref_close_pt = ref_close_ny.astimezone(LISBON_TZ)
    pt_tz_abbr = ref_open_pt.tzname() or "WET"
    ny_tz_abbr = ny.tzname() or "ET"
    reg_hours_lisbon = f"{ref_open_pt.strftime('%H:%M')}–{ref_close_pt.strftime('%H:%M')} {pt_tz_abbr}"
    reg_hours_ny = f"09:30–{'13:00' if ref_half else '16:00'} {ny_tz_abbr}"

    # Countdown strictly to next Regular Session open or close
    if is_reg:
        close_dt = datetime.combine(today, dtime(13, 0) if half_today else dtime(16, 0), tzinfo=NY_TZ)
        delta_s = max(0.0, (close_dt - ny).total_seconds())
        next_event = "close"
        next_event_iso = close_dt.isoformat()
        countdown_short = _format_countdown(delta_s)
        countdown_text = f"Sessão Regular fecha em {countdown_short}"
    else:
        open_dt = _next_regular_open_ny(ny)
        delta_s = max(0.0, (open_dt - ny).total_seconds())
        next_event = "open"
        next_event_iso = open_dt.isoformat()
        countdown_short = _format_countdown(delta_s)
        countdown_text = f"Sessão Regular abre em {countdown_short}"

    # Ready-to-render UI badge strings & tooltips
    badge_specs = {
        "REGULAR": (
            f"🟢 EUA Regular ({reg_hours_lisbon})" + (" · Meia-Sessão" if half_today else ""),
            "emerald",
            f"Sessão Regular oficial NYSE/Nasdaq ativa ({reg_hours_ny}). Os 6 bots executam entradas, piramidação e stops em tempo real.",
        ),
        "OVERNIGHT_23_5": (
            "🌙 EUA Overnight 23/5 (Bots em espera)",
            "indigo",
            f"Sessão Overnight 23/5 ativa (Nasdaq/NYSE Arca/EDGX · 21:00–04:00 ET). Preços apenas informativos — os 6 bots aguardam a abertura regular ({reg_hours_lisbon}) para evitar ruído e spreads largos.",
        ),
        "PRE_MARKET": (
            "🌅 EUA Pre-Market (Bots em espera)",
            "amber",
            f"Sessão Pre-Market ativa (04:00–09:30 ET). Preços apenas informativos — os 6 bots entram apenas na abertura regular ({reg_hours_lisbon}).",
        ),
        "AFTER_HOURS": (
            "🌆 EUA After-Hours (Bots em espera)",
            "purple",
            f"Sessão After-Hours ativa ({'13:00–17:00' if half_today else '16:00–20:00'} ET). Fechos diários oficiais monitorizados até 25 min após fecho regular; novas entradas aguardam próxima Sessão Regular.",
        ),
        "DAILY_PAUSE": (
            "⏸️ Pausa Técnica EUA",
            "slate",
            "Pausa técnica diária das bolsas EUA (20:00–21:00 ET ou transição 03:55–04:00 ET). Cripto permanece ativa 24/7.",
        ),
        "WEEKEND_CLOSED": (
            "🔴 Bolsa EUA Fim de Semana",
            "rose",
            "Mercado acionista EUA fechado (Sex 20:00 ET – Dom 21:00 ET). Os 6 bots continuam ativos em Cripto 24/7.",
        ),
        "HOLIDAY_CLOSED": (
            f"🏖️ Feriado EUA ({hol_name or 'Fechado'})",
            "rose",
            f"Bolsa EUA encerrada por feriado oficial ({hol_name or 'NYSE/Nasdaq'}). Os 6 bots continuam ativos em Cripto 24/7.",
        ),
    }
    badge_text, color, tooltip = badge_specs[session]

    return {
        "session": session,
        "badge_text": badge_text,
        "color": color,
        "tooltip": tooltip,
        "is_regular_open": is_reg,
        "is_post_close_window": is_post_close,
        "is_extended_hours": is_extended,
        "is_half_day": half_today,
        "half_day_name": half_name,
        "is_holiday": hol_today,
        "holiday_name": hol_name,
        "ny_time": ny.strftime("%H:%M"),
        "ny_date": today.isoformat(),
        "ny_tz": ny_tz_abbr,
        "lisbon_time": pt.strftime("%H:%M"),
        "lisbon_date": pt.date().isoformat(),
        "lisbon_tz": pt_tz_abbr,
        "regular_hours_lisbon": reg_hours_lisbon,
        "regular_hours_ny": reg_hours_ny,
        "next_regular_event": next_event,
        "next_regular_event_iso": next_event_iso,
        "countdown_short": countdown_short,
        "countdown_text": countdown_text,
        "session_duration_minutes": get_us_session_duration_minutes(today) if is_us_trading_day(today) else 390,
        "progress_ratio": get_session_progress_ratio(ny),
        "bots_stocks_active": is_reg,
        "bots_crypto_active": True,
    }
