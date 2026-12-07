import React, { useMemo, useState } from 'react'

const DEFAULT_ORDER = [
  'minervini',
  'qullamaggie',
  'institucional',
  'weinstein_squeeze',
  'connors_rsi2',
  'turtle_pyramid',
]

export function MultiEquityCurveChart({ overlay }) {
  const labels = overlay?.labels || []
  const rawSeriesEur = overlay?.series_eur || overlay?.series || {}
  const rawSeriesPct = overlay?.series_pct || null
  const meta = overlay?.meta || {}

  // Default strictly to normalized % Return so 500€ and 1.000€ bots compare fairly from 0.0%
  const [mode, setMode] = useState('pct') // 'pct' | 'eur'
  const [hidden, setHidden] = useState({})
  const [hoverIdx, setHoverIdx] = useState(null)

  const botIds = useMemo(() => {
    const keys = Object.keys(rawSeriesEur)
    return DEFAULT_ORDER.filter((k) => keys.includes(k)).concat(
      keys.filter((k) => !DEFAULT_ORDER.includes(k)),
    )
  }, [rawSeriesEur])

  const visibleIds = botIds.filter((id) => !hidden[id])

  const toggleLine = (id) => {
    setHidden((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  if (!labels.length || !botIds.length) {
    return (
      <div className="h-56 flex items-center justify-center text-xs text-slate-500 border border-dashed border-terminal-border rounded-xl">
        Sem dados de curva de capital ainda. Liga os bots para comparar o retorno normalizado (%) desde o dia 1.
      </div>
    )
  }

  // Build aligned EUR and % arrays with at least 2 points so baseline renders smoothly
  const effLabels = labels.length === 1 ? ['Início', 'Hoje'] : labels
  const effEur = {}
  const effPct = {}

  for (const id of botIds) {
    const initCap = Number(meta[id]?.initial_capital_eur || (id === 'connors_rsi2' || id === 'turtle_pyramid' ? 1000 : 500))
    const eurArr = rawSeriesEur[id] || [initCap]
    effEur[id] = eurArr.length === 1 ? [eurArr[0], eurArr[0]] : eurArr

    if (rawSeriesPct && Array.isArray(rawSeriesPct[id])) {
      const pArr = rawSeriesPct[id]
      effPct[id] = pArr.length === 1 ? [pArr[0], pArr[0]] : pArr
    } else {
      effPct[id] = effEur[id].map((v) => Number((((Number(v) - initCap) / Math.max(initCap, 1)) * 100).toFixed(2)))
    }
  }

  const activeSeries = mode === 'pct' ? effPct : effEur
  const activeIds = visibleIds.length ? visibleIds : botIds

  const allVals = mode === 'pct' ? [0.0] : []
  for (const id of activeIds) {
    const initCap = Number(meta[id]?.initial_capital_eur || 500)
    if (mode === 'eur') allVals.push(initCap)
    for (const v of activeSeries[id] || []) allVals.push(Number(v ?? 0))
  }

  const minVal = Math.min(...allVals)
  const maxVal = Math.max(...allVals)
  const minPad = mode === 'pct' ? 2.0 : 12.0
  const pad = Math.max((maxVal - minVal) * 0.18, minPad)
  const low = minVal - pad
  const high = maxVal + pad
  const span = high - low || 1

  const W = 780
  const H = 232
  const padL = 56
  const padR = 22
  const padT = 18
  const padB = 28
  const plotW = W - padL - padR
  const plotH = H - padT - padB

  const xFor = (idx) => padL + (idx / Math.max(effLabels.length - 1, 1)) * plotW
  const yFor = (val) => padT + (1 - (Number(val) - low) / span) * plotH

  const activeIdx = hoverIdx !== null ? hoverIdx : effLabels.length - 1

  const showRef500 = mode === 'eur' && activeIds.some((id) => Number(meta[id]?.initial_capital_eur || 500) <= 600)
  const showRef1000 = mode === 'eur' && activeIds.some((id) => Number(meta[id]?.initial_capital_eur || 500) >= 900)

  return (
    <div className="space-y-3">
      {/* Top Bar: Clickable Legend + % Retorno / € Equity Toggle */}
      <div className="flex flex-wrap items-start justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {botIds.map((id) => {
            const m = meta[id] || { label: id, color: '#38bdf8', emoji: '•', initial_capital_eur: 500 }
            const initCap = Number(m.initial_capital_eur || 500)
            const curEur = Number((effEur[id] || [initCap])[activeIdx] ?? initCap)
            const curPct = Number((effPct[id] || [0])[activeIdx] ?? 0)
            const isHidden = Boolean(hidden[id])
            const isHighRisk = m.risk_tier === 'ALTO_RISCO' || initCap >= 1000
            return (
              <button
                key={id}
                type="button"
                onClick={() => toggleLine(id)}
                title="Clica para mostrar/ocultar esta linha"
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11px] font-mono transition ${
                  isHidden
                    ? 'bg-terminal-panel/40 border-terminal-border/60 text-slate-500 opacity-50 line-through'
                    : 'bg-terminal-panel border-terminal-border text-slate-200 hover:border-slate-500'
                }`}
              >
                <span
                  className="w-2.5 h-2.5 rounded-full shrink-0"
                  style={{ backgroundColor: m.color }}
                />
                <span className="font-semibold">{m.label}</span>
                {isHighRisk && (
                  <span className="px-1 py-0.2 rounded bg-rose-500/15 border border-rose-500/35 text-[9px] text-rose-200">
                    1k€
                  </span>
                )}
                <span className={curPct >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
                  {mode === 'pct'
                    ? `${curPct >= 0 ? '+' : ''}${curPct.toFixed(2)}% (${curEur.toFixed(0)}€)`
                    : `${curEur.toFixed(2)}€ (${curPct >= 0 ? '+' : ''}${curPct.toFixed(1)}%)`}
                </span>
              </button>
            )
          })}
        </div>

        {/* Mode Toggle + Active Date */}
        <div className="flex items-center gap-2 shrink-0">
          <span className="text-[10px] font-mono text-slate-400 hidden sm:inline">
            Ponto: <strong className="text-slate-200">{effLabels[activeIdx]}</strong>
          </span>
          <div className="inline-flex items-center p-0.5 rounded-lg bg-terminal-panel border border-terminal-border text-[11px] font-mono">
            <button
              type="button"
              onClick={() => setMode('pct')}
              className={`px-2.5 py-1 rounded-md font-semibold transition ${
                mode === 'pct'
                  ? 'bg-cyan-500/25 text-cyan-100 border border-cyan-400/40'
                  : 'text-slate-400 hover:text-slate-200 border border-transparent'
              }`}
            >
              % Retorno
            </button>
            <button
              type="button"
              onClick={() => setMode('eur')}
              className={`px-2.5 py-1 rounded-md font-semibold transition ${
                mode === 'eur'
                  ? 'bg-emerald-500/25 text-emerald-100 border border-emerald-400/40'
                  : 'text-slate-400 hover:text-slate-200 border border-transparent'
              }`}
            >
              € Equity
            </button>
          </div>
        </div>
      </div>

      {/* Interactive SVG Chart */}
      <div className="w-full overflow-x-auto">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="w-full h-56 select-none"
          onMouseLeave={() => setHoverIdx(null)}
        >
          {/* Horizontal grid lines */}
          {[0, 0.25, 0.5, 0.75, 1].map((t, i) => {
            const y = padT + t * plotH
            const val = high - t * span
            const tickLabel =
              mode === 'pct'
                ? `${val >= 0 ? '+' : ''}${val.toFixed(1)}%`
                : `${val.toFixed(0)}€`
            return (
              <g key={i}>
                <line x1={padL} y1={y} x2={W - padR} y2={y} stroke="#1e293b" strokeWidth="1" />
                <text x={padL - 6} y={y + 3} textAnchor="end" fill="#64748b" fontSize="9.5" fontFamily="JetBrains Mono">
                  {tickLabel}
                </text>
              </g>
            )
          })}

          {/* Reference Baselines */}
          {mode === 'pct' ? (
            <>
              <line
                x1={padL}
                y1={yFor(0.0)}
                x2={W - padR}
                y2={yFor(0.0)}
                stroke="#475569"
                strokeWidth="1.2"
                strokeDasharray="4 4"
              />
              <text
                x={W - padR}
                y={yFor(0.0) - 4}
                textAnchor="end"
                fill="#94a3b8"
                fontSize="9"
                fontFamily="JetBrains Mono"
              >
                Base 0,0%
              </text>
            </>
          ) : (
            <>
              {showRef500 && (
                <>
                  <line
                    x1={padL}
                    y1={yFor(500.0)}
                    x2={W - padR}
                    y2={yFor(500.0)}
                    stroke="#475569"
                    strokeWidth="1.1"
                    strokeDasharray="4 4"
                  />
                  <text
                    x={W - padR}
                    y={yFor(500.0) - 4}
                    textAnchor="end"
                    fill="#94a3b8"
                    fontSize="9"
                    fontFamily="JetBrains Mono"
                  >
                    Base 500€
                  </text>
                </>
              )}
              {showRef1000 && (
                <>
                  <line
                    x1={padL}
                    y1={yFor(1000.0)}
                    x2={W - padR}
                    y2={yFor(1000.0)}
                    stroke="#f43f5e"
                    strokeOpacity="0.45"
                    strokeWidth="1.1"
                    strokeDasharray="4 4"
                  />
                  <text
                    x={W - padR}
                    y={yFor(1000.0) - 4}
                    textAnchor="end"
                    fill="#fda4af"
                    fontSize="9"
                    fontFamily="JetBrains Mono"
                  >
                    Base 1.000€ (Alto Risco)
                  </text>
                </>
              )}
            </>
          )}

          {/* Hover vertical guide */}
          {hoverIdx !== null && (
            <line
              x1={xFor(hoverIdx)}
              y1={padT}
              x2={xFor(hoverIdx)}
              y2={H - padB}
              stroke="#334155"
              strokeWidth="1"
              strokeDasharray="2 3"
            />
          )}

          {/* 6 Strategy Lines */}
          {visibleIds.map((id) => {
            const m = meta[id] || { color: '#38bdf8' }
            const vals = activeSeries[id] || []
            const d = vals
              .map((v, idx) => `${idx === 0 ? 'M' : 'L'} ${xFor(idx).toFixed(1)} ${yFor(v).toFixed(1)}`)
              .join(' ')
            const activeVal = vals[activeIdx]
            return (
              <g key={id}>
                <path d={d} fill="none" stroke={m.color} strokeWidth="2.4" strokeLinejoin="round" strokeLinecap="round" />
                {activeVal !== undefined && (
                  <circle
                    cx={xFor(activeIdx)}
                    cy={yFor(activeVal)}
                    r="4.2"
                    fill={m.color}
                    stroke="#060a14"
                    strokeWidth="1.5"
                  />
                )}
              </g>
            )
          })}

          {/* X-axis labels */}
          {effLabels.map((lbl, idx) => {
            const show =
              effLabels.length <= 6 ||
              idx === 0 ||
              idx === effLabels.length - 1 ||
              idx === Math.floor(effLabels.length / 2)
            if (!show) return null
            return (
              <text
                key={idx}
                x={xFor(idx)}
                y={H - 8}
                textAnchor={idx === 0 ? 'start' : idx === effLabels.length - 1 ? 'end' : 'middle'}
                fill="#64748b"
                fontSize="9.5"
                fontFamily="JetBrains Mono"
              >
                {lbl}
              </text>
            )
          })}

          {/* Invisible hover columns */}
          {effLabels.map((_, idx) => {
            const colW = plotW / Math.max(effLabels.length, 1)
            const x = Math.max(padL, xFor(idx) - colW / 2)
            return (
              <rect
                key={idx}
                x={x}
                y={padT}
                width={Math.max(colW, 12)}
                height={plotH}
                fill="transparent"
                onMouseEnter={() => setHoverIdx(idx)}
              />
            )
          })}
        </svg>
      </div>
    </div>
  )
}
