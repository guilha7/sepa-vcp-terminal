import React from 'react'

const COLOR_STYLES = {
  emerald: 'bg-emerald-500/15 border-emerald-500/40 text-emerald-200',
  indigo: 'bg-indigo-500/15 border-indigo-400/45 text-indigo-200',
  amber: 'bg-amber-500/15 border-amber-400/45 text-amber-200',
  purple: 'bg-purple-500/15 border-purple-400/45 text-purple-200',
  rose: 'bg-rose-500/15 border-rose-500/40 text-rose-200',
  slate: 'bg-slate-800/80 border-terminal-border text-slate-300',
}

export function MarketClockBadge({ clock, compact = false, showCountdown }) {
  if (!clock) return null

  const cls = COLOR_STYLES[clock.color] || COLOR_STYLES.slate
  const displayFullCountdown = showCountdown !== undefined ? Boolean(showCountdown) && !compact : !compact
  const displayCompactCountdown = showCountdown !== undefined ? Boolean(showCountdown) && compact : compact
  const tooltipLines = [
    clock.tooltip || '',
    `Nova Iorque: ${clock.ny_time} ${clock.ny_tz || 'ET'} • Lisboa: ${clock.lisbon_time} ${clock.lisbon_tz || 'WET'}`,
    `Sessão Regular: ${clock.regular_hours_lisbon} (${clock.regular_hours_ny})`,
    clock.countdown_text || '',
    clock.is_half_day && clock.half_day_name ? `⚠️ ${clock.half_day_name}` : '',
    clock.is_holiday && clock.holiday_name ? `🏖️ Feriado: ${clock.holiday_name}` : '',
  ]
    .filter(Boolean)
    .join('\n')

  return (
    <span
      title={tooltipLines}
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border font-mono text-[10px] font-semibold cursor-help transition ${cls}`}
    >
      <span className="truncate max-w-[260px] sm:max-w-none">{clock.badge_text}</span>
      {displayFullCountdown && clock.countdown_text && (
        <span className="opacity-80 font-normal hidden md:inline">• {clock.countdown_text}</span>
      )}
      {displayCompactCountdown && clock.countdown_short && (
        <span className="opacity-80 font-normal hidden xl:inline">
          ({clock.next_regular_event === 'close' ? 'fecha' : 'abre'} {clock.countdown_short})
        </span>
      )}
      {clock.is_half_day && !clock.badge_text?.includes('Meia-Sessão') && (
        <span className="px-1 py-0.2 rounded bg-amber-500/20 border border-amber-400/45 text-amber-200 text-[9px]">
          MEIA-SESSÃO 13h ET
        </span>
      )}
    </span>
  )
}
