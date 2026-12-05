import React, { useMemo, useState } from 'react'

const DEFAULT_ORDER = ['minervini', 'qullamaggie', 'institucional', 'weinstein_squeeze']

export function MultiEquityCurveChart({ overlay }) {
  const labels = overlay?.labels || []
  const series = overlay?.series || {}
  const meta = overlay?.meta || {}

  const [hidden, setHidden] = useState({})
  const [hoverIdx, setHoverIdx] = useState(null)

  const botIds = useMemo(() => {
    const keys = Object.keys(series)
    return DEFAULT_ORDER.filter((k) => keys.includes(k)).concat(
      keys.filter((k) => !DEFAULT_ORDER.includes(k)),
    )
  }, [series])

  const visibleIds = botIds.filter((id) => !hidden[id])

  const toggleLine = (id) => {
    setHidden((prev) => ({ ...prev, [id]: !prev[id] }))
  }

  if (!labels.length || !botIds.length) {
    return (
      <div className="h-56 flex items-center justify-center text-xs text-slate-500 border border-dashed border-terminal-border rounded-xl">
        Sem dados de curva de capital ainda. Liga os bots para comparar a evolução a partir dos 500,00 €.
      </div>
    )
  }

  // Ensure at least 2 x-axis points so baseline 500€ always renders smoothly
  const effLabels = labels.length === 1 ? ['Início', 'Hoje'] : labels
  const effSeries = {}
  for (const id of botIds) {
    const arr = series[id] || [500]
    effSeries[id] = arr.length === 1 ? [arr[0], arr[0]] : arr
  }

  const allVals = [500.0]
  for (const id of visibleIds.length ? visibleIds : botIds) {
    for (const v of effSeries[id] || []) allVals.push(Number(v || 500))
  }
  const minVal = Math.min(...allVals)
  const maxVal = Math.max(...allVals)
  const pad = Math.max((maxVal - minVal) * 0.18, 8)
  const low = minVal - pad
  const high = maxVal + pad
  const span = high - low || 1

  const W = 760
  const H = 220
  const padL = 52
  const padR = 20
  const padT = 18
  const padB = 28
  const plotW = W - padL - padR
  const plotH = H - padT - padB

  const xFor = (idx) => padL + (idx / Math.max(effLabels.length - 1, 1)) * plotW
  const yFor = (val) => padT + (1 - (Number(val) - low) / span) * plotH

  const base500Y = yFor(500.0)
  const activeIdx = hoverIdx !== null ? hoverIdx : effLabels.length - 1

  return (
    <div className="space-y-3">
      {/* Clickable Legend */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {botIds.map((id) => {
            const m = meta[id] || { label: id, color: '#38bdf8', emoji: '•' }
            const vals = effSeries[id] || [500]
            const latest = Number(vals[activeIdx] ?? vals[vals.length - 1] ?? 500)
            const pnl = latest - 500.0
            const isHidden = Boolean(hidden[id])
            return (
              <button
                key={id}
                type="button"
                onClick={() => toggleLine(id)}
                title="Clica para mostrar/ocultar esta linha"
                className={`inline-flex items-center gap-2 px-2.5 py-1 rounded-lg border text-[11px] font-mono transition ${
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
                <span className={pnl >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
                  {latest.toFixed(2)}€ ({pnl >= 0 ? '+' : ''}
                  {((pnl / 500) * 100).toFixed(1)}%)
                </span>
              </button>
            )
          })}
        </div>
        <span className="text-[10px] font-mono text-slate-400">
          Ponto: <strong className="text-slate-200">{effLabels[activeIdx]}</strong>
        </span>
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
            return (
              <g key={i}>
                <line x1={padL} y1={y} x2={W - padR} y2={y} stroke="#1e293b" strokeWidth="1" />
                <text x={padL - 6} y={y + 3} textAnchor="end" fill="#64748b" fontSize="9.5" fontFamily="JetBrains Mono">
                  {val.toFixed(0)}€
                </text>
              </g>
            )
          })}

          {/* 500€ Reference Baseline */}
          <line
            x1={padL}
            y1={base500Y}
            x2={W - padR}
            y2={base500Y}
            stroke="#475569"
            strokeWidth="1.2"
            strokeDasharray="4 4"
          />
          <text
            x={W - padR}
            y={base500Y - 4}
            textAnchor="end"
            fill="#94a3b8"
            fontSize="9"
            fontFamily="JetBrains Mono"
          >
            Base 500€
          </text>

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

          {/* Strategy Lines */}
          {visibleIds.map((id) => {
            const m = meta[id] || { color: '#38bdf8' }
            const vals = effSeries[id] || []
            const d = vals
              .map((v, idx) => `${idx === 0 ? 'M' : 'L'} ${xFor(idx).toFixed(1)} ${yFor(v).toFixed(1)}`)
              .join(' ')
            const activeVal = vals[activeIdx]
            return (
              <g key={id}>
                <path d={d} fill="none" stroke={m.color} strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" />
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

          {/* X-axis labels (first, middle, last) */}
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
