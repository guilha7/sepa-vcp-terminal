import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Ban,
  Bot,
  CheckCircle2,
  Clock,
  Cloud,
  CloudOff,
  ExternalLink,
  Eye,
  Lock,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  Settings2,
  ShieldAlert,
  SlidersHorizontal,
  TrendingDown,
  TrendingUp,
  Trophy,
  X,
  Zap,
} from 'lucide-react'
import { api, formatPct, formatPrice, formatTimestamp } from '../services/api'
import { EquityCurveChart } from '../components/EquityCurveChart'
import { MultiEquityCurveChart } from '../components/MultiEquityCurveChart'
import { MarketClockBadge } from '../components/MarketClockBadge'

const ARENA_TABS = [
  { id: 'arena', label: '🏆 Arena (6 Bots)', short: 'Arena', color: '#38bdf8' },
  { id: 'minervini', label: 'Minervini SEPA', short: 'Minervini', color: '#10b981', capLabel: '500€' },
  { id: 'qullamaggie', label: 'Qullamaggie', short: 'Qullamaggie', color: '#06b6d4', capLabel: '500€' },
  { id: 'institucional', label: 'Institucional', short: 'Institucional', color: '#a855f7', capLabel: '500€' },
  { id: 'weinstein_squeeze', label: 'Weinstein & Squeeze', short: 'Weinstein', color: '#f59e0b', capLabel: '500€' },
  { id: 'connors_rsi2', label: 'Connors RSI(2)', short: 'Connors', color: '#f43f5e', capLabel: '1.000€', highRisk: true },
  { id: 'turtle_pyramid', label: 'Turtle Piramidação', short: 'Turtle', color: '#14b8a6', capLabel: '1.000€', highRisk: true },
]

const TRAILING_LABELS = {
  EMA10: 'EMA 10',
  SMA5: 'SMA 5',
  SMA10: 'SMA 10',
  SMA20: 'SMA 20',
  EMA10_2D: '2× EMA 10',
  SMA50: 'SMA 50',
  SMA150: 'SMA 150',
  AVWAP: 'AVWAP',
  DONCHIAN10: 'Donchian 10d',
  DONCHIAN20: 'Donchian 20d',
}

const EXIT_BADGE_MAP = {
  STOP_LOSS: { label: 'Stop-Loss', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/35' },
  STOP_LOSS_GAP: { label: 'Stop-Loss (Gap)', cls: 'bg-rose-600/20 text-rose-200 border-rose-500/45' },
  BREAKEVEN: { label: 'Breakeven', cls: 'bg-slate-500/20 text-slate-200 border-slate-400/35' },
  TRAILING_EMA10: { label: 'Trailing EMA 10', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  TRAILING_EMA10_2D: { label: '2 Fechos < EMA 10', cls: 'bg-purple-500/15 text-purple-200 border-purple-400/35' },
  TRAILING_SMA10: { label: 'Trailing SMA 10', cls: 'bg-cyan-500/15 text-cyan-200 border-cyan-400/35' },
  TRAILING_SMA20: { label: 'Trailing SMA 20', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  TRAILING_SMA50: { label: 'Trailing SMA 50', cls: 'bg-amber-500/15 text-amber-200 border-amber-400/35' },
  TRAILING_SMA150: { label: 'Trailing SMA 150', cls: 'bg-amber-500/15 text-amber-200 border-amber-400/35' },
  TRAILING_AVWAP: { label: 'Trailing AVWAP', cls: 'bg-amber-500/15 text-amber-200 border-amber-400/35' },
  TRAILING_STAGE3_4: { label: 'Stage 3/4 Weinstein', cls: 'bg-rose-500/15 text-rose-200 border-rose-400/35' },
  CONNORS_SMA5_EXIT: { label: 'Fecho > SMA 5', cls: 'bg-emerald-500/15 text-emerald-200 border-emerald-400/40' },
  CONNORS_TIME_STOP: { label: 'Time Stop Connors', cls: 'bg-amber-500/15 text-amber-200 border-amber-400/40' },
  TURTLE_DONCHIAN_EXIT: { label: 'Canal Donchian', cls: 'bg-teal-500/20 text-teal-200 border-teal-400/45' },
  MANUAL_CLOSE: { label: 'Fecho Manual', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/35' },
}

const DECISION_BADGE_MAP = {
  EXECUTED_BUY: { label: 'COMPRA', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  PYRAMID_ADD: { label: '🐢 PIRAMIDAÇÃO', cls: 'bg-teal-500/20 text-teal-200 border-teal-400/45' },
  PARTIAL_2R: { label: 'PARCIAL', cls: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/35' },
  HOLD_8W_RULE: { label: '8-WEEK HOLD', cls: 'bg-amber-500/20 text-amber-200 border-amber-400/45' },
  EXECUTED_SELL: { label: 'FECHO', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/35' },
  REJECTED: { label: 'REJEITADA', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/35' },
  SYSTEM: { label: 'SISTEMA', cls: 'bg-slate-500/15 text-slate-300 border-slate-500/35' },
}

const SETUP_BADGE_MAP = {
  VCP: 'bg-emerald-500/15 text-emerald-200 border-emerald-500/35',
  EP: 'bg-cyan-500/20 text-cyan-200 border-cyan-400/45',
  HTF: 'bg-sky-500/15 text-sky-200 border-sky-400/40',
  PP: 'bg-purple-500/20 text-purple-200 border-purple-400/45',
  '3WT': 'bg-fuchsia-500/15 text-fuchsia-200 border-fuchsia-400/40',
  SQUEEZE_FIRE: 'bg-amber-500/20 text-amber-200 border-amber-400/45',
  STAGE_1_2: 'bg-orange-500/15 text-orange-200 border-orange-400/40',
  RSI2_PANIC: 'bg-rose-500/20 text-rose-200 border-rose-400/45',
  DONCHIAN_20: 'bg-teal-500/20 text-teal-200 border-teal-400/45',
  DONCHIAN_55: 'bg-emerald-500/20 text-emerald-200 border-emerald-400/45',
}

function formatDurationPt(hours) {
  const h = Number(hours || 0)
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} min`
  if (h < 24) return `${h.toFixed(1)}h`
  const d = Math.floor(h / 24)
  const rem = Math.round(h % 24)
  return rem > 0 ? `${d}d ${rem}h` : `${d}d`
}

function StopTargetBar({ position, trailingMode, botId }) {
  const bid = botId || position.bot_id || 'minervini'
  const stop = Number(position.current_stop_price || 0)
  const entry = Number(position.entry_price || 0)
  const current = Number(position.current_price || 0)
  const target = Number(position.target_2r_price || 0)
  const partialTaken = Boolean(position.partial_2r_taken)
  const hold8w = Boolean(position.hold_8w_rule_active)
  const snap = position.entry_snapshot || {}

  // Specialized Turtle Trading + Pyramiding View
  if (bid === 'turtle_pyramid') {
    const units = Number(position.pyramid_units || 1)
    const maxUnits = Number(position.max_pyramid_units || 4)
    const atrN = Number(position.entry_atr || snap.entry_atr_n || 0)
    const lastAdd = Number(position.last_add_price || entry)
    const nextAddPx = atrN > 0 ? lastAdd + 0.5 * atrN : 0
    const donchianDays = Number(position.donchian_system || 1) === 2 ? 20 : 10
    const exitLevel = position.trailing_ma_value || snap.exit_channel_level

    return (
      <div className="min-w-[235px] space-y-1.5 font-mono text-[10px]">
        <div className="flex items-center justify-between gap-2">
          <span className="text-rose-300" title="Stop Conjunto 2N">
            Stop 2N: {formatPrice(stop)}
          </span>
          <span className="text-teal-300 font-semibold">
            {units < maxUnits && nextAddPx > 0
              ? `Próx +0.5N: ${formatPrice(nextAddPx)}`
              : `Pirâmide ${units}/${maxUnits} ✓`}
          </span>
        </div>
        {/* 4-Unit Pyramid Step Bar */}
        <div className="grid gap-1" style={{ gridTemplateColumns: `repeat(${Math.max(maxUnits, 1)}, minmax(0, 1fr))` }}>
          {Array.from({ length: maxUnits }).map((_, i) => (
            <div
              key={i}
              className={`h-2 rounded-full border ${
                i < units
                  ? 'bg-gradient-to-r from-teal-500 to-emerald-400 border-teal-300/60'
                  : 'bg-slate-800/90 border-terminal-border'
              }`}
              title={`Unidade ${i + 1}/${maxUnits}`}
            />
          ))}
        </div>
        <div className="flex items-center justify-between text-slate-400">
          <span>N={atrN > 0 ? formatPrice(atrN) : '—'}</span>
          <span className="text-cyan-300">
            Donchian {donchianDays}d: {exitLevel ? formatPrice(exitLevel) : '—'}
          </span>
        </div>
      </div>
    )
  }

  // Specialized Connors RSI(2) Mean Reversion View
  if (bid === 'connors_rsi2') {
    const sma5Target = Number(position.trailing_ma_value || target || snap.sma5 || 0)
    const distToSma5 = sma5Target > 0 ? ((sma5Target - current) / Math.max(current, 1e-6)) * 100 : 0
    const noStop = stop <= 0

    return (
      <div className="min-w-[225px] space-y-1.5 font-mono text-[10px]">
        <div className="flex items-center justify-between gap-2">
          <span className={noStop ? 'text-amber-300' : 'text-rose-300'}>
            {noStop ? 'Sem Stop (Puro)' : `Catástrofe: ${formatPrice(stop)}`}
          </span>
          <span className="text-emerald-300 font-semibold">
            Alvo SMA 5: {sma5Target > 0 ? formatPrice(sma5Target) : '—'}
          </span>
        </div>
        <div className="flex items-center justify-between text-slate-300 bg-slate-900/70 border border-terminal-border rounded-md px-2 py-1">
          <span>
            RSI(2) ent.: <strong className="text-rose-300">{snap.rsi2 ?? '—'}</strong>
          </span>
          <span className={distToSma5 <= 0 ? 'text-emerald-300 font-bold' : 'text-cyan-300'}>
            {distToSma5 <= 0
              ? `Acima SMA 5 (+${Math.abs(distToSma5).toFixed(1)}%)`
              : `Faltam +${distToSma5.toFixed(1)}% p/ SMA 5`}
          </span>
        </div>
        <div className="flex items-center justify-between text-slate-400">
          <span>SMA 200: {snap.sma200 ? formatPrice(snap.sma200) : '—'}</span>
          <span>Fecha 100% &gt; SMA 5</span>
        </div>
      </div>
    )
  }

  const low = Math.min(stop, entry)
  const high = Math.max(target, current * 1.02, entry * 1.05)
  const span = Math.max(high - low, 1e-6)
  const clampPct = (v) => Math.max(0, Math.min(100, ((v - low) / span) * 100))

  const curPos = clampPct(current)
  const entryPos = clampPct(entry)
  const targetPos = clampPct(target)
  const isPositive = current >= entry

  return (
    <div className="min-w-[205px] space-y-1.5">
      <div className="flex items-center justify-between text-[10px] font-mono">
        <span className="text-rose-300" title="Stop Atual">
          Stop {formatPrice(stop)}
        </span>
        <span className="text-emerald-300" title="Alvo Parcial">
          Alvo {formatPrice(target)}
        </span>
      </div>
      <div className="relative h-2 rounded-full bg-slate-800/90 border border-terminal-border overflow-visible">
        <div
          className={`h-full rounded-full transition-all ${
            isPositive ? 'bg-gradient-to-r from-cyan-500/70 to-emerald-400' : 'bg-gradient-to-r from-rose-500 to-amber-400'
          }`}
          style={{ width: `${curPos}%` }}
        />
        <div
          title={`Entrada: ${formatPrice(entry)}`}
          className="absolute top-[-2px] bottom-[-2px] w-[2px] bg-slate-200/80"
          style={{ left: `${entryPos}%` }}
        />
        <div
          title={`Alvo: ${formatPrice(target)}`}
          className="absolute top-[-2px] bottom-[-2px] w-[2px] bg-emerald-300/80"
          style={{ left: `${targetPos}%` }}
        />
        <div
          title={`Atual: ${formatPrice(current)}`}
          className={`absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-2.5 h-2.5 rounded-full border border-slate-950 shadow ${
            isPositive ? 'bg-emerald-300' : 'bg-rose-400'
          }`}
          style={{ left: `${curPos}%` }}
        />
      </div>
      <div className="flex items-center justify-between text-[10px] text-slate-400 font-mono">
        <span>Risco {Number(position.initial_risk_pct || 0).toFixed(1)}%</span>
        {hold8w ? (
          <span className="text-amber-300 font-semibold">🏆 8-Week Hold (SMA 50)</span>
        ) : partialTaken ? (
          <span className="text-cyan-300 font-semibold">
            Parcial ✓ • {TRAILING_LABELS[trailingMode] || trailingMode}
            {position.trailing_ma_value ? ` (${formatPrice(position.trailing_ma_value)})` : ''}
          </span>
        ) : (
          <span>A aguardar parcial</span>
        )}
      </div>
    </div>
  )
}

function SnapshotModal({ trade, onClose, onOpenXRay }) {
  if (!trade) return null
  const snap = trade.entry_snapshot || {}
  const sent = snap.news_sentiment || {}
  const contractions = snap.contractions_pct || []
  const headlines = snap.top_headlines || []
  const botId = trade.bot_id || snap.bot_id || 'minervini'
  const setupType = trade.setup_type || snap.setup_type || 'VCP'

  return (
    <div
      onClick={onClose}
      className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4"
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl rounded-2xl border border-cyan-500/35 bg-[#0a1222] shadow-2xl overflow-hidden max-h-[90vh] flex flex-col"
      >
        <div className="px-5 py-4 border-b border-terminal-border flex items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-base font-bold text-white">{trade.ticker}</span>
              <span className={`px-2 py-0.5 text-[10px] font-mono font-bold rounded-md border ${SETUP_BADGE_MAP[setupType] || 'bg-cyan-500/15 border-cyan-500/35 text-cyan-200'}`}>
                {setupType}
              </span>
              {Boolean(trade.hold_8w_rule_active) && (
                <span className="px-2 py-0.5 text-[10px] font-mono font-bold rounded-md bg-amber-500/20 border border-amber-400/45 text-amber-200">
                  🏆 8-WEEK HOLD
                </span>
              )}
              <span className="px-2 py-0.5 text-[10px] font-mono rounded-md bg-slate-800 border border-terminal-border text-slate-300">
                {botId}
              </span>
            </div>
            <p className="text-[11px] text-slate-400 mt-0.5">
              Aberta em {formatTimestamp(trade.opened_at)} • Fechada em {formatTimestamp(trade.closed_at)} ({formatDurationPt(trade.duration_hours)})
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => {
                onClose()
                onOpenXRay?.(trade.ticker)
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/35 text-cyan-200 transition"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              Raio-X
            </button>
            <button
              onClick={onClose}
              className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-terminal-hover transition"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="p-5 overflow-y-auto space-y-4 text-xs">
          {/* Resultado */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <div className="p-3 rounded-xl bg-terminal-panel border border-terminal-border">
              <div className="text-[10px] text-slate-400 uppercase font-mono">Resultado Líquido</div>
              <div className={`text-sm font-mono font-bold mt-1 ${Number(trade.net_pnl_eur) >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                {Number(trade.net_pnl_eur) >= 0 ? '+' : ''}
                {Number(trade.net_pnl_eur).toFixed(2)}€ ({formatPct(trade.net_pnl_pct)})
              </div>
            </div>
            <div className="p-3 rounded-xl bg-terminal-panel border border-terminal-border">
              <div className="text-[10px] text-slate-400 uppercase font-mono">R-Múltiplo</div>
              <div className="text-sm font-mono font-bold text-cyan-200 mt-1">
                {Number(trade.r_multiple) >= 0 ? '+' : ''}
                {Number(trade.r_multiple).toFixed(2)}R
              </div>
            </div>
            <div className="p-3 rounded-xl bg-terminal-panel border border-terminal-border">
              <div className="text-[10px] text-slate-400 uppercase font-mono">Entrada → Saída</div>
              <div className="text-xs font-mono font-semibold text-white mt-1">
                {formatPrice(trade.entry_price)} → {formatPrice(trade.exit_price)} {trade.currency}
              </div>
            </div>
            <div className="p-3 rounded-xl bg-terminal-panel border border-terminal-border">
              <div className="text-[10px] text-slate-400 uppercase font-mono">Taxas + Slippage</div>
              <div className="text-sm font-mono font-semibold text-amber-300 mt-1">
                -{Number(trade.fees_eur || 0).toFixed(2)}€
              </div>
            </div>
          </div>

          {/* Motivos */}
          <div className="space-y-2">
            <div className="p-3 rounded-xl bg-emerald-500/5 border border-emerald-500/25">
              <div className="text-[10px] uppercase font-mono text-emerald-300 mb-1">Motivo da Entrada ({setupType})</div>
              <p className="text-slate-200 leading-relaxed">{trade.entry_reason || '—'}</p>
            </div>
            <div className="p-3 rounded-xl bg-amber-500/5 border border-amber-500/25">
              <div className="text-[10px] uppercase font-mono text-amber-300 mb-1">Motivo da Saída ({trade.exit_type})</div>
              <p className="text-slate-200 leading-relaxed">{trade.exit_reason || '—'}</p>
            </div>
          </div>

          {/* Snapshot Indicadores específicos da estratégia */}
          <div className="p-3.5 rounded-xl bg-terminal-panel border border-terminal-border space-y-2.5">
            <div className="text-[10px] uppercase font-mono text-cyan-300">
              Snapshot de Indicadores na Entrada ({botId})
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 font-mono text-[11px]">
              <div>
                <span className="text-slate-400">Priority Score: </span>
                <span className="text-cyan-200 font-semibold">
                  {Number(snap.priority_score ?? trade.priority_score ?? 0).toFixed(1)}/100
                </span>
              </div>
              <div>
                <span className="text-slate-400">Setor: </span>
                <span className="text-white font-semibold">{snap.sector || trade.sector || 'Outro'}</span>
              </div>
              <div>
                <span className="text-slate-400">Stop Técnico: </span>
                <span className="text-rose-300 font-semibold">
                  {formatPrice(trade.initial_stop_price)} (-{Number(trade.initial_risk_pct || 0).toFixed(2)}%)
                </span>
              </div>
              <div>
                <span className="text-slate-400">Vol. Projetado: </span>
                <span className="text-white font-semibold">
                  {snap.projected_volume_ratio ? `${Number(snap.projected_volume_ratio).toFixed(2)}x` : '—'}
                </span>
              </div>
              {snap.rs_rating !== undefined && snap.rs_rating !== null && (
                <div>
                  <span className="text-slate-400">RS Rating: </span>
                  <span className="text-white font-semibold">
                    {snap.rs_rating}{snap.rs_new_high ? ' (RS NH ★)' : ''}
                  </span>
                </div>
              )}
              {snap.macro_regime && (
                <div>
                  <span className="text-slate-400">Macro (auditoria): </span>
                  <span className="text-slate-300">{snap.macro_regime}</span>
                </div>
              )}

              {/* Qullamaggie-specific */}
              {snap.adr_pct !== undefined && (
                <div>
                  <span className="text-slate-400">ADR% (20d): </span>
                  <span className="text-cyan-200 font-semibold">{Number(snap.adr_pct).toFixed(2)}%</span>
                </div>
              )}
              {snap.atr_extension_sma50 !== undefined && snap.atr_extension_sma50 !== null && (
                <div>
                  <span className="text-slate-400">Extensão ATR50: </span>
                  <span className="text-white font-semibold">{Number(snap.atr_extension_sma50).toFixed(2)}x</span>
                </div>
              )}
              {snap.lod_stop !== undefined && (
                <div>
                  <span className="text-slate-400">Stop LOD: </span>
                  <span className="text-rose-300 font-semibold">{formatPrice(snap.lod_stop)}</span>
                </div>
              )}

              {/* Institucional-specific */}
              {snap.volume_rating && (
                <div>
                  <span className="text-slate-400">Volume Rating: </span>
                  <span className="text-purple-200 font-semibold">
                    {snap.volume_rating} (U/D {snap.up_down_volume_ratio_50d ?? '—'})
                  </span>
                </div>
              )}
              {snap.code_33 !== undefined && (
                <div>
                  <span className="text-slate-400">Code 33: </span>
                  <span className="text-white font-semibold">{snap.code_33 ? 'SIM ✓' : 'Não'}</span>
                </div>
              )}
              {snap.insider_signal && (
                <div>
                  <span className="text-slate-400">Insiders: </span>
                  <span className="text-white font-semibold">{snap.insider_signal}</span>
                </div>
              )}

              {/* Weinstein-specific */}
              {snap.weinstein_stage !== undefined && (
                <div>
                  <span className="text-slate-400">Weinstein Stage: </span>
                  <span className="text-amber-200 font-semibold">Stage {snap.weinstein_stage}</span>
                </div>
              )}
              {snap.squeeze_bars !== undefined && (
                <div>
                  <span className="text-slate-400">Squeeze Bars: </span>
                  <span className="text-amber-200 font-semibold">{snap.squeeze_bars}</span>
                </div>
              )}
              {snap.mansfield_rs !== undefined && snap.mansfield_rs !== null && (
                <div>
                  <span className="text-slate-400">Mansfield RS: </span>
                  <span className="text-emerald-300 font-semibold">
                    {Number(snap.mansfield_rs) >= 0 ? '+' : ''}{Number(snap.mansfield_rs).toFixed(2)}
                  </span>
                </div>
              )}
              {snap.avwap !== undefined && (
                <div>
                  <span className="text-slate-400">AVWAP: </span>
                  <span className="text-white font-semibold">{formatPrice(snap.avwap)}</span>
                </div>
              )}

              {/* Connors RSI(2)-specific */}
              {snap.rsi2 !== undefined && snap.rsi2 !== null && (
                <div>
                  <span className="text-slate-400">RSI(2) Entrada: </span>
                  <span className="text-rose-300 font-semibold">
                    {Number(snap.rsi2).toFixed(2)} (&lt; {snap.rsi2_threshold ?? 10})
                  </span>
                </div>
              )}
              {snap.sma5 !== undefined && snap.sma5 !== null && (
                <div>
                  <span className="text-slate-400">SMA 5 Alvo: </span>
                  <span className="text-emerald-300 font-semibold">
                    {formatPrice(snap.sma5)} ({snap.dist_sma5_pct ?? 0}%)
                  </span>
                </div>
              )}
              {snap.sma200 !== undefined && snap.sma200 !== null && (
                <div>
                  <span className="text-slate-400">SMA 200: </span>
                  <span className="text-white font-semibold">
                    {formatPrice(snap.sma200)} (+{snap.dist_sma200_pct ?? 0}%)
                  </span>
                </div>
              )}
              {snap.vader_score !== undefined && (
                <div>
                  <span className="text-slate-400">VADER (Audit): </span>
                  <span className="text-slate-200 font-semibold">
                    {Number(snap.vader_score) >= 0 ? '+' : ''}{Number(snap.vader_score).toFixed(2)}
                  </span>
                </div>
              )}

              {/* Turtle Trading-specific */}
              {snap.entry_atr_n !== undefined && snap.entry_atr_n !== null && (
                <div>
                  <span className="text-slate-400">N = ATR(20): </span>
                  <span className="text-teal-200 font-semibold">
                    {formatPrice(snap.entry_atr_n)} ({snap.atr_pct ?? '—'}%)
                  </span>
                </div>
              )}
              {snap.donchian_high_20 !== undefined && snap.donchian_high_20 !== null && (
                <div>
                  <span className="text-slate-400">Donchian High 20: </span>
                  <span className="text-white font-semibold">{formatPrice(snap.donchian_high_20)}</span>
                </div>
              )}
              {snap.donchian_low_10 !== undefined && snap.donchian_low_10 !== null && (
                <div>
                  <span className="text-slate-400">Donchian Low 10: </span>
                  <span className="text-cyan-200 font-semibold">{formatPrice(snap.donchian_low_10)}</span>
                </div>
              )}
              {snap.donchian_high_55 !== undefined && snap.donchian_high_55 !== null && (
                <div>
                  <span className="text-slate-400">Donchian High 55: </span>
                  <span className="text-emerald-200 font-semibold">{formatPrice(snap.donchian_high_55)}</span>
                </div>
              )}
              {Number(trade.pyramid_units || 0) > 1 && (
                <div>
                  <span className="text-slate-400">Unidades Pirâmide: </span>
                  <span className="text-teal-300 font-bold">🐢 {trade.pyramid_units}/{snap.max_pyramid_units || 4}</span>
                </div>
              )}
            </div>

            {Array.isArray(snap.pyramid_history) && snap.pyramid_history.length > 0 && (
              <div className="pt-2 border-t border-terminal-border/60 space-y-1.5">
                <div className="text-[10px] uppercase font-mono text-teal-300">
                  Histórico de Piramidação Turtle ({snap.pyramid_history.length} unidade(s))
                </div>
                <div className="space-y-1 font-mono text-[10px]">
                  {snap.pyramid_history.map((ph, idx) => (
                    <div
                      key={idx}
                      className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1 rounded-lg bg-slate-900/70 border border-terminal-border/60 text-slate-300"
                    >
                      <span className="text-teal-300 font-bold">Unidade {ph.unit}</span>
                      <span>Preço: {formatPrice(ph.price)}</span>
                      <span>+{Number(ph.allocated_eur || 0).toFixed(2)}€</span>
                      <span>Médio: {formatPrice(ph.avg_entry_after || ph.price)}</span>
                      <span className="text-rose-300">Stop 2N: {formatPrice(ph.stop_after)}</span>
                      <span className="text-slate-500">{ph.at || ''}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {contractions.length > 0 && (
              <div className="text-[11px] font-mono text-slate-300 pt-1">
                <span className="text-slate-400">Contrações VCP: </span>
                {contractions.map((c, i) => `T${i + 1}: -${Number(c).toFixed(1)}%`).join(' → ')}
              </div>
            )}

            {snap.priority_breakdown && (
              <div className="text-[10px] font-mono text-slate-400 pt-1">
                Breakdown:{' '}
                {Object.entries(snap.priority_breakdown)
                  .map(([k, v]) => `${k.replace('_pts', '')}: ${v}`)
                  .join(' • ')}
              </div>
            )}
          </div>

          {/* Notícias */}
          <div className="p-3.5 rounded-xl bg-terminal-panel border border-terminal-border space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[10px] uppercase font-mono text-cyan-300">Notícias & Sentimento na Entrada</span>
              <span className="text-[11px] font-mono text-slate-300">
                {sent.overall || 'Neutro'} (VADER {Number(sent.average_score || 0) >= 0 ? '+' : ''}
                {Number(sent.average_score || 0).toFixed(2)})
              </span>
            </div>
            {headlines.length > 0 ? (
              <ul className="space-y-1 text-[11px] text-slate-300 list-disc pl-4">
                {headlines.map((h, i) => (
                  <li key={i}>{h}</li>
                ))}
              </ul>
            ) : (
              <p className="text-[11px] text-slate-500">Sem manchetes registadas no momento da entrada.</p>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

export function BotTraderModule({ onOpenXRay, isAdmin = true }) {
  const [activeBotTab, setActiveBotTab] = useState('arena') // arena | minervini | qullamaggie | institucional | weinstein_squeeze | connors_rsi2 | turtle_pyramid
  const [arena, setArena] = useState(null)
  const [dashboard, setDashboard] = useState(null)
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [feedback, setFeedback] = useState(null)

  // Individual bot settings form
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [slippagePct, setSlippagePct] = useState('0.15')
  const [trailingMode, setTrailingMode] = useState('EMA10')
  const [partialExitPct, setPartialExitPct] = useState('50')
  const [maxStopPct, setMaxStopPct] = useState('7.0')
  const [cooldownDays, setCooldownDays] = useState('5')
  const [minVcpScore, setMinVcpScore] = useState('65')
  const [maxPositionsCfg, setMaxPositionsCfg] = useState('7')
  const [maxPerSector, setMaxPerSector] = useState('2')
  const [maxCryptoPos, setMaxCryptoPos] = useState('3')
  // Connors RSI(2) specific
  const [rsi2Threshold, setRsi2Threshold] = useState('10.0')
  const [connorsPureNoStop, setConnorsPureNoStop] = useState(false)
  const [maxHoldDays, setMaxHoldDays] = useState('0')
  // Turtle Trading specific
  const [riskPerUnitPct, setRiskPerUnitPct] = useState('2.0')
  const [maxPyramidUnits, setMaxPyramidUnits] = useState('4')
  const [maxTotalUnits, setMaxTotalUnits] = useState('12')
  const [turtleSystemMode, setTurtleSystemMode] = useState('S1')

  const [resetConfirmOpen, setResetConfirmOpen] = useState(false)
  const [closingPosId, setClosingPosId] = useState(null)
  const [activeLogTab, setActiveLogTab] = useState('journal')
  const [selectedTrade, setSelectedTrade] = useState(null)

  const syncFormFromConfig = useCallback((cfg) => {
    if (!cfg) return
    setSlippagePct(String(cfg.slippage_fee_pct ?? 0.15))
    setTrailingMode(String(cfg.trailing_ma_mode || 'EMA10'))
    setPartialExitPct(String(cfg.partial_exit_pct ?? 50))
    setMaxStopPct(String(cfg.max_stop_pct ?? 7.0))
    setCooldownDays(String(cfg.cooldown_days ?? 5))
    setMinVcpScore(String(cfg.min_vcp_score ?? 65))
    setMaxPositionsCfg(String(cfg.max_positions ?? 7))
    setMaxPerSector(String(cfg.max_positions_per_sector ?? 2))
    setMaxCryptoPos(String(cfg.max_crypto_positions ?? 3))
    setRsi2Threshold(String(cfg.rsi2_threshold ?? 10.0))
    setConnorsPureNoStop(Boolean(cfg.connors_pure_no_stop))
    setMaxHoldDays(String(cfg.max_hold_days ?? 0))
    setRiskPerUnitPct(String(cfg.risk_per_unit_pct ?? 2.0))
    setMaxPyramidUnits(String(cfg.max_pyramid_units ?? 4))
    setMaxTotalUnits(String(cfg.max_total_units ?? 12))
    setTurtleSystemMode(String(cfg.turtle_system_mode || 'S1'))
  }, [])

  const loadReqIdRef = useRef(0)

  const loadData = useCallback(
    async (tabId, silent = false) => {
      const reqId = ++loadReqIdRef.current
      if (!silent) setLoading(true)
      try {
        if (tabId === 'arena') {
          const res = await api.getBotArena()
          if (reqId !== loadReqIdRef.current) return
          setArena(res)
        } else {
          const [dashRes, arenaRes] = await Promise.all([
            api.getBotDashboard(tabId),
            api.getBotArena(),
          ])
          if (reqId !== loadReqIdRef.current) return
          setDashboard(dashRes)
          setArena(arenaRes)
          if (!silent) syncFormFromConfig(dashRes.config)
        }
      } catch (err) {
        if (reqId !== loadReqIdRef.current) return
        setFeedback({ type: 'error', text: err.message || 'Erro ao carregar Arena Bot Trader.' })
      } finally {
        if (!silent && reqId === loadReqIdRef.current) setLoading(false)
      }
    },
    [syncFormFromConfig],
  )

  useEffect(() => {
    setSettingsOpen(false)
    setClosingPosId(null)
    setResetConfirmOpen(false)
    loadData(activeBotTab, false)
    const id = setInterval(() => loadData(activeBotTab, true), 30000)
    return () => clearInterval(id)
  }, [activeBotTab, loadData])

  // --- Arena Global Handlers ---
  const handleToggleAll = async (enabled) => {
    if (!isAdmin) return
    setBusyAction(enabled ? 'all-on' : 'all-off')
    setFeedback(null)
    try {
      const res = await api.toggleAllBots(enabled)
      setArena(res.arena)
      setFeedback({
        type: 'success',
        text: enabled
          ? 'Todos os 6 Bots da Arena foram LIGADOS em modo autónomo (1 recolha partilhada → 6 cérebros).'
          : 'Todos os 6 Bots da Arena foram PAUSADOS.',
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleRunArenaCycle = async () => {
    if (!isAdmin) return
    setBusyAction('arena-cycle')
    setFeedback(null)
    try {
      const res = await api.runBotCycle('all', null, false)
      setArena(res.arena)
      const openedN = res.result?.opened?.length || 0
      const rejN = res.result?.rejected || 0
      const liveN = res.result?.live_checked || 0
      const discN = res.result?.us_discovery_added || 0
      setFeedback({
        type: openedN > 0 ? 'success' : 'warning',
        text: `Ciclo Arena (6 Bots em 1 recolha${discN > 0 ? `, +${discN} EUA ~7.000` : ''}, ${liveN} ao vivo): ${openedN} posição(ões) aberta(s), ${rejN} rejeição(ões).`,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  // --- Individual Bot Handlers ---
  const handleToggleBot = async (botId) => {
    if (!isAdmin) return
    setBusyAction(`toggle-${botId}`)
    setFeedback(null)
    try {
      const res = await api.toggleBot(botId)
      if (res.arena) setArena(res.arena)
      if (activeBotTab === botId && res.dashboard) {
        setDashboard(res.dashboard)
        syncFormFromConfig(res.dashboard.config)
      }
      setFeedback({
        type: 'success',
        text: res.enabled
          ? `Bot ${botId} LIGADO em modo autónomo.`
          : `Bot ${botId} PAUSADO.`,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleRunSingleCycle = async (botId) => {
    if (!isAdmin) return
    setBusyAction('cycle')
    setFeedback(null)
    try {
      const res = await api.runBotCycle(botId, null, false)
      if (res.dashboard) setDashboard(res.dashboard)
      if (res.arena) setArena(res.arena)
      const openedN = res.result?.opened?.length || 0
      const rejN = res.result?.rejected || 0
      const liveN = res.result?.live_checked || 0
      setFeedback({
        type: openedN > 0 ? 'success' : 'warning',
        text: `Ciclo ${botId} (${liveN} ao vivo): ${openedN} aberta(s), ${rejN} rejeitada(s).`,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleSaveSettings = async (e) => {
    e.preventDefault()
    if (!isAdmin || activeBotTab === 'arena') return
    setBusyAction('config')
    setFeedback(null)
    try {
      const payload = {
        slippage_fee_pct: Number(slippagePct),
        max_stop_pct: Number(maxStopPct),
        cooldown_days: Number(cooldownDays),
        max_positions: Number(maxPositionsCfg),
        max_positions_per_sector: Number(maxPerSector),
        max_crypto_positions: Number(maxCryptoPos),
      }
      if (activeBotTab === 'connors_rsi2') {
        payload.rsi2_threshold = Number(rsi2Threshold)
        payload.connors_pure_no_stop = Boolean(connorsPureNoStop)
        payload.max_hold_days = Number(maxHoldDays)
      } else if (activeBotTab === 'turtle_pyramid') {
        payload.turtle_system_mode = turtleSystemMode
        payload.risk_per_unit_pct = Number(riskPerUnitPct)
        payload.max_pyramid_units = Number(maxPyramidUnits)
        payload.max_total_units = Number(maxTotalUnits)
      } else {
        payload.trailing_ma_mode = trailingMode
        payload.partial_exit_pct = Number(partialExitPct)
        if (activeBotTab === 'minervini') {
          payload.min_vcp_score = Number(minVcpScore)
        }
      }

      const res = await api.updateBotConfig(payload, activeBotTab)
      setDashboard(res.dashboard)
      if (res.arena) setArena(res.arena)
      syncFormFromConfig(res.dashboard.config)
      setFeedback({ type: 'success', text: `Definições de ${res.dashboard?.meta?.short_label || activeBotTab} guardadas.` })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleResetPortfolio = async () => {
    if (!isAdmin || activeBotTab === 'arena') return
    setBusyAction('reset')
    setFeedback(null)
    const nativeCap = Number(dashboard?.meta?.initial_capital_eur || (activeBotTab === 'connors_rsi2' || activeBotTab === 'turtle_pyramid' ? 1000 : 500))
    try {
      const res = await api.resetBotPortfolio(activeBotTab, nativeCap)
      setDashboard(res.dashboard)
      if (res.arena) setArena(res.arena)
      syncFormFromConfig(res.dashboard.config)
      setResetConfirmOpen(false)
      setFeedback({
        type: 'success',
        text: `Carteira de ${res.dashboard?.meta?.short_label || activeBotTab} reiniciada para ${nativeCap.toFixed(2)}€ (outros 5 bots intactos).`,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleManualClose = async (positionId) => {
    if (!isAdmin) return
    setBusyAction(`close-${positionId}`)
    setFeedback(null)
    try {
      const res = await api.closeBotPosition(positionId)
      if (res.dashboard && activeBotTab !== 'arena') setDashboard(res.dashboard)
      if (res.arena) setArena(res.arena)
      setClosingPosId(null)
      const pnl = Number(res.closed_trade?.net_pnl_eur || 0)
      setFeedback({
        type: pnl >= 0 ? 'success' : 'warning',
        text: `Posição ${res.closed_trade?.ticker} encerrada manualmente (${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}€ líquido).`,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleTestTelegram = async (botId = 'minervini') => {
    if (!isAdmin) return
    setBusyAction('telegram')
    setFeedback(null)
    try {
      const res = await api.testBotTelegram(botId)
      setFeedback({
        type: res.status === 'ok' ? 'success' : res.status === 'not_configured' ? 'warning' : 'error',
        text: res.message,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleSyncCloudBackup = async () => {
    if (!isAdmin) return
    setBusyAction('backup')
    setFeedback(null)
    try {
      const res = await api.syncCloudBackupNow()
      if (res.arena) setArena(res.arena)
      if (activeBotTab !== 'arena' && res.dashboard && activeBotTab === 'minervini') {
        setDashboard(res.dashboard)
      }
      setFeedback({
        type: res.status === 'ok' ? 'success' : res.status === 'not_configured' ? 'warning' : 'error',
        text: res.message,
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const botEnabledMap = {}
  for (const row of arena?.leaderboard || []) {
    botEnabledMap[row.bot_id] = row.enabled
  }

  const cloudBackup = (activeBotTab === 'arena' ? arena?.cloud_backup : dashboard?.cloud_backup) || arena?.cloud_backup || {}
  const tgStatus = (activeBotTab === 'arena' ? arena?.telegram_status : dashboard?.telegram_status) || arena?.telegram_status || {}

  if (loading && !arena && !dashboard) {
    return (
      <div className="p-8 rounded-2xl border border-terminal-border bg-terminal-card text-center text-xs text-slate-400">
        A carregar Arena Multi-Bot (6 Estratégias Autónomas)...
      </div>
    )
  }

  const cfg = dashboard?.config || {}
  const meta = dashboard?.meta || {}
  const metrics = dashboard?.metrics || {}
  const equityCurve = dashboard?.equity_curve || []
  const openPositions = dashboard?.open_positions || []
  const tradesHistory = dashboard?.trades_history || []
  const rejectedList = dashboard?.rejected_opportunities || []
  const decisionLog = dashboard?.decision_log || []
  const botEnabled = Boolean(cfg.enabled)
  const allowedTrailing = meta.allowed_trailing_modes || ['EMA10', 'SMA20']
  const maxStopCeiling = meta.max_stop_ceiling || 7.0
  const nativeCapEur = Number(meta.initial_capital_eur || metrics.initial_capital_eur || 500)
  const nativeCapFmt = nativeCapEur >= 1000 ? `${nativeCapEur.toLocaleString('pt-PT')}€` : `${nativeCapEur.toFixed(0)}€`
  const isHighRiskBot = meta.risk_tier === 'ALTO_RISCO' || activeBotTab === 'connors_rsi2' || activeBotTab === 'turtle_pyramid'

  return (
    <div className="space-y-5">
      {/* Top 7-Tab Arena Switcher */}
      <nav className="flex flex-wrap items-center gap-1.5 p-1.5 rounded-2xl border border-terminal-border bg-terminal-card/90">
        {ARENA_TABS.map((t) => {
          const active = activeBotTab === t.id
          const isRunning = t.id !== 'arena' && Boolean(botEnabledMap[t.id])
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setActiveBotTab(t.id)}
              className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold transition ${
                active
                  ? 'bg-gradient-to-r from-cyan-500/20 to-emerald-500/15 border border-cyan-400/45 text-white shadow-sm'
                  : 'border border-transparent text-slate-400 hover:text-slate-100 hover:bg-terminal-hover/70'
              }`}
            >
              {t.id !== 'arena' && (
                <span
                  className={`w-2 h-2 rounded-full shrink-0 ${isRunning ? 'animate-pulse' : 'opacity-45'}`}
                  style={{ backgroundColor: isRunning ? t.color : '#64748b' }}
                />
              )}
              <span>{t.label}</span>
              {t.capLabel && (
                <span
                  className={`text-[9px] font-mono px-1.5 py-0.2 rounded border ${
                    t.highRisk
                      ? 'bg-rose-500/15 border-rose-500/40 text-rose-200'
                      : 'bg-slate-800/80 border-terminal-border text-slate-400'
                  }`}
                  title={t.highRisk ? 'Estratégia de Alto Risco (Capital Base 1.000€)' : 'Capital Base 500€'}
                >
                  {t.highRisk ? '1k€ · ALTO RISCO' : t.capLabel}
                </span>
              )}
            </button>
          )
        })}
      </nav>

      {/* Shared Read-only / Feedback Banners */}
      {!isAdmin && (
        <div className="flex items-center gap-2 px-3.5 py-2 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200">
          <Lock className="w-4 h-4 shrink-0 text-amber-300" />
          <span>
            Modo só-leitura (Visitante). Podes acompanhar os 6 bots da Arena em tempo real; desbloqueia o modo Admin em <strong>Definições</strong> para controlar os Bots.
          </span>
        </div>
      )}

      {feedback && (
        <div
          className={`flex items-center justify-between gap-2 px-3.5 py-2.5 rounded-xl border text-xs ${
            feedback.type === 'success'
              ? 'bg-emerald-500/10 border-emerald-500/35 text-emerald-200'
              : feedback.type === 'warning'
                ? 'bg-amber-500/10 border-amber-500/35 text-amber-200'
                : 'bg-rose-500/10 border-rose-500/35 text-rose-200'
          }`}
        >
          <span>{feedback.text}</span>
          <button onClick={() => setFeedback(null)} className="text-slate-400 hover:text-white">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* ================================================================= */}
      {/* TAB 1: ARENA COMPARATIVE VIEW (ALL 6 BOTS)                        */}
      {/* ================================================================= */}
      {activeBotTab === 'arena' && arena && (
        <div className="space-y-5">
          {/* Arena Global Control Panel */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-4">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="space-y-1.5">
                <div className="flex items-center gap-2.5">
                  <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-amber-500/25 via-cyan-500/20 to-emerald-500/20 border border-amber-400/35 flex items-center justify-center">
                    <Trophy className="w-5 h-5 text-amber-300" />
                  </div>
                  <div>
                    <h2 className="font-display text-lg font-bold text-white flex flex-wrap items-center gap-2">
                      Arena Multi-Bot (6 Estratégias · 4×500€ + 2×1.000€)
                      <span className="px-2.5 py-0.5 rounded-full text-[11px] font-mono font-bold bg-cyan-500/15 text-cyan-200 border border-cyan-400/35">
                        {arena.summary?.active_bots_count ?? 0} / {arena.summary?.total_bots_count ?? 6} ATIVOS
                      </span>
                    </h2>
                    <p className="text-xs text-slate-400">
                      1 recolha partilhada (Watchlist + ~7.000 Ações EUA + Cripto) → 6 cérebros independentes em paralelo • Semáforo Macro desativado • Inclui 2 estratégias de Alto Risco (1.000€).
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-1 text-[11px] font-mono text-slate-400">
                  <span className="inline-flex items-center gap-1">
                    <Clock className="w-3.5 h-3.5 text-cyan-400" />
                    Último ciclo: <strong className="text-slate-200">{formatTimestamp(arena.summary?.last_cycle_at)}</strong>
                  </span>
                  <span>•</span>
                  {arena.summary?.market_clock ? (
                    <MarketClockBadge clock={arena.summary.market_clock} showCountdown />
                  ) : (
                    <span
                      className={`px-2 py-0.5 rounded-md border text-[10px] ${
                        arena.summary?.us_market_open_now
                          ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                          : 'bg-slate-800/70 border-terminal-border text-slate-400'
                      }`}
                    >
                      {arena.summary?.us_market_open_now ? '🟢 EUA Regular' : '🌙 Fora da Sessão Regular • Cripto 24/7'}
                    </span>
                  )}
                  <span>•</span>
                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[10px] ${
                      cloudBackup.configured
                        ? 'bg-cyan-500/10 border-cyan-500/35 text-cyan-300'
                        : 'bg-slate-800/70 border-terminal-border text-slate-400'
                    }`}
                  >
                    {cloudBackup.configured ? <Cloud className="w-3 h-3" /> : <CloudOff className="w-3 h-3" />}
                    {cloudBackup.configured
                      ? `Backup Cloud: ON${cloudBackup.last_backup_at ? ` (${formatTimestamp(cloudBackup.last_backup_at)})` : ''}`
                      : 'Backup Cloud: OFF'}
                  </span>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={() => handleToggleAll(true)}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-400/50 text-emerald-200 transition disabled:opacity-50"
                >
                  <Play className="w-3.5 h-3.5" />
                  {busyAction === 'all-on' ? 'A ligar...' : 'Ligar Todos'}
                </button>
                <button
                  onClick={() => handleToggleAll(false)}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold bg-amber-500/15 hover:bg-amber-500/25 border border-amber-400/45 text-amber-200 transition disabled:opacity-50"
                >
                  <Pause className="w-3.5 h-3.5" />
                  {busyAction === 'all-off' ? 'A pausar...' : 'Pausar Todos'}
                </button>
                <button
                  onClick={handleRunArenaCycle}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-semibold bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/40 text-cyan-200 transition disabled:opacity-50"
                >
                  <Zap className={`w-3.5 h-3.5 ${busyAction === 'arena-cycle' ? 'animate-pulse' : ''}`} />
                  {busyAction === 'arena-cycle' ? 'A correr 6 Bots...' : 'Executar Ciclo (6 Bots)'}
                </button>
                <button
                  onClick={handleSyncCloudBackup}
                  disabled={!isAdmin || Boolean(busyAction)}
                  title="Guardar backup cloud dos 6 bots agora"
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-400/35 text-indigo-200 transition disabled:opacity-50"
                >
                  <Cloud className="w-3.5 h-3.5" />
                  {busyAction === 'backup' ? '...' : 'Backup'}
                </button>
                <button
                  onClick={() => loadData('arena', false)}
                  disabled={loading}
                  title="Atualizar Arena"
                  className="p-2 rounded-xl bg-terminal-panel border border-terminal-border hover:border-cyan-400/40 text-slate-300 transition"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                </button>
              </div>
            </div>
          </section>

          {/* Overlaid 6-Strategy Normalized Equity Curve Chart */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
            <div>
              <h3 className="font-display text-sm font-bold text-white">
                Curvas Comparativas da Arena (Normalizadas em % Retorno · 6 Bots)
              </h3>
              <p className="text-[11px] text-slate-400">
                Todas as 6 estratégias a partir de 0,0% no dia 1 para comparação justa entre contas de 500 € e 1.000 € (alterna entre <strong>% Retorno</strong> e <strong>€ Equity</strong> no topo direito).
              </p>
            </div>
            <MultiEquityCurveChart overlay={arena.overlay_equity_curves} />
          </section>

          {/* Arena Leaderboard Table */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-display text-sm font-bold text-white">Classificação da Arena (Leaderboard)</h3>
                <p className="text-[11px] text-slate-400">
                  Ordenada por <strong>P&amp;L %</strong> (comparação justa entre contas base de 500 € e 1.000 € de alto risco).
                </p>
              </div>
              <div className="text-[11px] font-mono text-slate-400">
                Equity Combinada:{' '}
                <strong className="text-white">{Number(arena.summary?.total_equity_eur ?? 4000).toFixed(2)}€</strong>
                <span className="text-slate-500"> / Base {Number(arena.summary?.total_initial_eur ?? 4000).toFixed(0)}€</span>
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                    <th className="py-2.5 pr-3">Pos.</th>
                    <th className="py-2.5 px-3">Estratégia</th>
                    <th className="py-2.5 px-3">Capital Base</th>
                    <th className="py-2.5 px-3">Estado</th>
                    <th className="py-2.5 px-3">Equity Atual</th>
                    <th className="py-2.5 px-3">P&L (% / €)</th>
                    <th className="py-2.5 px-3">Win Rate</th>
                    <th className="py-2.5 px-3">Profit Factor</th>
                    <th className="py-2.5 px-3">DD Máx</th>
                    <th className="py-2.5 px-3">Posições</th>
                    <th className="py-2.5 px-3">Fechadas</th>
                    <th className="py-2.5 pl-3 text-right">Aceder</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-terminal-border/60">
                  {(arena.leaderboard || []).map((row) => {
                    const pnl = Number(row.total_pnl_eur || 0)
                    const pnlPct = Number(row.total_pnl_pct || 0)
                    const isWin = pnlPct >= 0
                    const rankMedal = row.rank === 1 ? '🥇' : row.rank === 2 ? '🥈' : row.rank === 3 ? '🥉' : `#${row.rank}`
                    const isHighRisk = row.risk_tier === 'ALTO_RISCO' || Number(row.initial_capital_eur || 500) >= 1000
                    const capBase = Number(row.initial_capital_eur || 500)
                    return (
                      <tr key={row.bot_id} className="hover:bg-terminal-hover/40 transition">
                        <td className="py-3 pr-3 font-mono font-bold text-sm text-white">{rankMedal}</td>
                        <td className="py-3 px-3">
                          <div className="flex items-center gap-2">
                            <span
                              className="w-2.5 h-2.5 rounded-full shrink-0"
                              style={{ backgroundColor: row.color }}
                            />
                            <div>
                              <div className="font-semibold text-white flex flex-wrap items-center gap-1.5">
                                <span>{row.label}</span>
                                {isHighRisk && (
                                  <span className="px-1.5 py-0.2 rounded bg-rose-500/15 border border-rose-500/40 text-[9px] font-mono font-bold text-rose-200">
                                    ALTO RISCO
                                  </span>
                                )}
                              </div>
                              <div className="text-[10px] font-mono text-slate-500">
                                Saldo livre: {Number(row.cash_eur).toFixed(2)}€
                              </div>
                            </div>
                          </div>
                        </td>
                        <td className="py-3 px-3 font-mono text-slate-300 whitespace-nowrap">
                          {capBase >= 1000 ? '1.000€' : `${capBase.toFixed(0)}€`}
                        </td>
                        <td className="py-3 px-3">
                          <button
                            type="button"
                            disabled={!isAdmin || busyAction === `toggle-${row.bot_id}`}
                            onClick={() => handleToggleBot(row.bot_id)}
                            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-mono font-bold border transition disabled:opacity-50 ${
                              row.enabled
                                ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40 hover:bg-emerald-500/25'
                                : 'bg-amber-500/10 text-amber-300 border-amber-500/35 hover:bg-amber-500/20'
                            }`}
                          >
                            <span className={`w-1.5 h-1.5 rounded-full ${row.enabled ? 'bg-emerald-400 animate-pulse' : 'bg-amber-400'}`} />
                            {row.enabled ? 'ATIVO' : 'PAUSADO'}
                          </button>
                        </td>
                        <td className="py-3 px-3 font-mono font-bold text-white">
                          {Number(row.equity_eur).toFixed(2)}€
                        </td>
                        <td className={`py-3 px-3 font-mono font-bold ${isWin ? 'text-emerald-300' : 'text-rose-300'}`}>
                          {formatPct(pnlPct)}{' '}
                          <span className="text-[10px] font-normal">
                            ({pnl >= 0 ? '+' : ''}
                            {pnl.toFixed(2)}€)
                          </span>
                        </td>
                        <td className="py-3 px-3 font-mono text-slate-200">
                          {Number(row.win_rate_pct).toFixed(1)}%
                        </td>
                        <td className="py-3 px-3 font-mono text-emerald-300">
                          {Number(row.profit_factor).toFixed(2)}
                        </td>
                        <td className="py-3 px-3 font-mono text-rose-300">
                          -{Number(row.max_drawdown_pct).toFixed(2)}%
                        </td>
                        <td className="py-3 px-3 font-mono text-amber-200 whitespace-nowrap">
                          {row.open_positions_count} / {row.max_positions}
                          {row.bot_id === 'turtle_pyramid' && (
                            <div className="text-[9px] text-teal-300">
                              🐢 {row.open_units_count ?? 0}/{row.max_total_units ?? 12} un.
                            </div>
                          )}
                        </td>
                        <td className="py-3 px-3 font-mono text-slate-300">{row.closed_trades_count}</td>
                        <td className="py-3 pl-3 text-right">
                          <button
                            type="button"
                            onClick={() => setActiveBotTab(row.bot_id)}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/35 text-cyan-200 transition"
                          >
                            Abrir Bot
                            <ArrowRight className="w-3 h-3" />
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {/* Chronological Recent Feed Across All 6 Bots */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="font-display text-sm font-bold text-white">Feed Recente da Arena (Últimas Ações dos 6 Bots)</h3>
              <span className="text-[10px] font-mono text-slate-500">Execuções, Piramidação, Parciais, 8-Week Hold &amp; Sistema</span>
            </div>
            {(arena.recent_feed || []).length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-500 border border-dashed border-terminal-border rounded-xl">
                Sem execuções recentes na Arena. Clica em <strong>Ligar Todos</strong> ou <strong>Executar Ciclo (6 Bots)</strong> para começar.
              </div>
            ) : (
              <div className="space-y-1.5 max-h-80 overflow-y-auto pr-1">
                {arena.recent_feed.map((ev) => {
                  const decBadge = DECISION_BADGE_MAP[ev.decision] || {
                    label: ev.decision,
                    cls: 'bg-slate-500/15 text-slate-300 border-slate-500/35',
                  }
                  return (
                    <div
                      key={ev.id}
                      className="flex flex-wrap sm:flex-nowrap items-start gap-2.5 px-3 py-2 rounded-xl bg-terminal-panel/70 border border-terminal-border/70 text-xs"
                    >
                      <span className="font-mono text-[10px] text-slate-500 whitespace-nowrap mt-0.5">
                        {formatTimestamp(ev.created_at)}
                      </span>
                      <button
                        type="button"
                        onClick={() => setActiveBotTab(ev.bot_id || 'minervini')}
                        className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border border-terminal-border bg-terminal-card text-[10px] font-mono font-semibold text-slate-200 whitespace-nowrap hover:border-cyan-400/50"
                      >
                        <span className="w-2 h-2 rounded-full" style={{ backgroundColor: ev.bot_color || '#38bdf8' }} />
                        {ev.bot_label}
                      </button>
                      <span className={`px-2 py-0.5 rounded border text-[10px] font-mono font-bold whitespace-nowrap ${decBadge.cls}`}>
                        {decBadge.label}
                      </span>
                      <span className="font-mono font-bold text-white whitespace-nowrap">{ev.ticker}</span>
                      <span className="text-slate-300 flex-1 leading-snug">{ev.reason}</span>
                    </div>
                  )
                })}
              </div>
            )}
          </section>
        </div>
      )}

      {/* ================================================================= */}
      {/* TABS 2-5: INDIVIDUAL BOT VIEW (PARAMETERIZED BY bot_id)           */}
      {/* ================================================================= */}
      {activeBotTab !== 'arena' && dashboard && (
        <div className="space-y-5">
          {/* Individual Bot Control Header */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-4">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2.5">
                  <div
                    className="w-9 h-9 rounded-xl border flex items-center justify-center"
                    style={{
                      backgroundColor: `${meta.color || '#10b981'}20`,
                      borderColor: `${meta.color || '#10b981'}55`,
                    }}
                  >
                    <Bot className="w-5 h-5" style={{ color: meta.color || '#34d399' }} />
                  </div>
                  <div>
                    <h2 className="font-display text-lg font-bold text-white flex flex-wrap items-center gap-2.5">
                      {meta.label || activeBotTab} ({nativeCapFmt})
                      {isHighRiskBot && (
                        <span className="px-2 py-0.5 rounded-md text-[10px] font-mono font-bold bg-rose-500/15 border border-rose-500/40 text-rose-200">
                          ALTO RISCO
                        </span>
                      )}
                      <span
                        className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-bold border ${
                          botEnabled
                            ? 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'
                            : 'bg-amber-500/15 text-amber-300 border-amber-500/40'
                        }`}
                      >
                        <span className={`w-2 h-2 rounded-full ${botEnabled ? 'bg-emerald-400 animate-pulse' : 'bg-amber-400'}`} />
                        {botEnabled ? 'BOT ATIVO' : 'BOT PAUSADO'}
                      </span>
                    </h2>
                    <p className="text-xs text-slate-400">{meta.tagline}</p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-3 pt-1 text-[11px] font-mono text-slate-400">
                  <span className="inline-flex items-center gap-1">
                    <Clock className="w-3.5 h-3.5 text-cyan-400" />
                    Último ciclo: <strong className="text-slate-200">{formatTimestamp(cfg.last_cycle_at)}</strong>
                  </span>
                  <span>•</span>
                  <span className="inline-flex items-center gap-1">
                    <Activity className="w-3.5 h-3.5 text-emerald-400" />
                    Monitor 5m: <strong className="text-slate-200">{formatTimestamp(cfg.last_monitor_at)}</strong>
                  </span>
                  <span>•</span>
                  {cfg.market_clock ? (
                    <MarketClockBadge clock={cfg.market_clock} showCountdown />
                  ) : (
                    <span
                      className={`px-2 py-0.5 rounded-md border text-[10px] ${
                        cfg.us_market_open_now
                          ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                          : 'bg-slate-800/70 border-terminal-border text-slate-400'
                      }`}
                    >
                      {cfg.us_market_open_now ? '🟢 EUA Regular' : '🌙 Fora da Sessão Regular • Cripto 24/7'}
                    </span>
                  )}
                  <span>•</span>
                  <span
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[10px] ${
                      cloudBackup.configured
                        ? 'bg-cyan-500/10 border-cyan-500/35 text-cyan-300'
                        : 'bg-slate-800/70 border-terminal-border text-slate-400'
                    }`}
                  >
                    {cloudBackup.configured ? <Cloud className="w-3 h-3" /> : <CloudOff className="w-3 h-3" />}
                    {cloudBackup.configured ? 'Backup Cloud: ON' : 'Backup Cloud: OFF'}
                  </span>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={() => handleToggleBot(activeBotTab)}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold border transition disabled:opacity-50 ${
                    botEnabled
                      ? 'bg-amber-500/15 hover:bg-amber-500/25 border-amber-400/45 text-amber-200'
                      : 'bg-emerald-500/20 hover:bg-emerald-500/30 border-emerald-400/50 text-emerald-200'
                  }`}
                >
                  {botEnabled ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
                  {busyAction === `toggle-${activeBotTab}` ? 'A atualizar...' : botEnabled ? 'Pausar Bot' : 'Ligar Bot'}
                </button>

                <button
                  onClick={() => handleRunSingleCycle(activeBotTab)}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/40 text-cyan-200 transition disabled:opacity-50"
                >
                  <Zap className={`w-3.5 h-3.5 ${busyAction === 'cycle' ? 'animate-pulse' : ''}`} />
                  {busyAction === 'cycle' ? 'A correr...' : 'Executar Ciclo'}
                </button>

                <button
                  onClick={() => setSettingsOpen((prev) => !prev)}
                  className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium border transition ${
                    settingsOpen
                      ? 'bg-cyan-500/20 border-cyan-400/45 text-cyan-100'
                      : 'bg-terminal-panel border-terminal-border hover:border-cyan-400/40 text-slate-200'
                  }`}
                >
                  <SlidersHorizontal className="w-3.5 h-3.5" />
                  Definições
                </button>

                <button
                  onClick={() => setResetConfirmOpen(true)}
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-medium bg-rose-500/10 hover:bg-rose-500/20 border border-rose-500/35 text-rose-200 transition disabled:opacity-50"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  Reiniciar ({nativeCapFmt})
                </button>

                <button
                  onClick={() => loadData(activeBotTab, false)}
                  disabled={loading}
                  title="Atualizar dados"
                  className="p-2 rounded-xl bg-terminal-panel border border-terminal-border hover:border-cyan-400/40 text-slate-300 transition"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                </button>
              </div>
            </div>

            {/* Strategy-Specific Settings Drawer */}
            {settingsOpen && (
              <form onSubmit={handleSaveSettings} className="pt-3 border-t border-terminal-border space-y-3">
                <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-3 items-end">
                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      Slippage + Taxas (%)
                    </label>
                    <input
                      type="number"
                      step="0.05"
                      min="0"
                      max="2"
                      value={slippagePct}
                      onChange={(e) => setSlippagePct(e.target.value)}
                      disabled={!isAdmin}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                    />
                  </div>

                  {activeBotTab !== 'connors_rsi2' && activeBotTab !== 'turtle_pyramid' && (
                    <div className={allowedTrailing.length >= 3 ? 'col-span-2' : ''}>
                      <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                        Trailing 2.ª Metade
                      </label>
                      <div
                        className="grid gap-1 bg-terminal-panel p-1 rounded-lg border border-terminal-border"
                        style={{ gridTemplateColumns: `repeat(${allowedTrailing.length}, minmax(0, 1fr))` }}
                      >
                        {allowedTrailing.map((m) => (
                          <button
                            key={m}
                            type="button"
                            disabled={!isAdmin}
                            onClick={() => setTrailingMode(m)}
                            className={`py-1 px-1.5 rounded text-[10px] font-mono font-semibold transition ${
                              trailingMode === m
                                ? 'bg-cyan-500/25 text-cyan-200 border border-cyan-400/40'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            {TRAILING_LABELS[m] || m}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {activeBotTab === 'connors_rsi2' && (
                    <>
                      <div>
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Limite RSI(2) (2–15)
                        </label>
                        <input
                          type="number"
                          step="0.5"
                          min="2"
                          max="15"
                          value={rsi2Threshold}
                          onChange={(e) => setRsi2Threshold(e.target.value)}
                          disabled={!isAdmin}
                          className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Time Stop (dias, 0=OFF)
                        </label>
                        <input
                          type="number"
                          min="0"
                          max="60"
                          value={maxHoldDays}
                          onChange={(e) => setMaxHoldDays(e.target.value)}
                          disabled={!isAdmin}
                          className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div className="col-span-2">
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Modo Connors Puro (Sem Stop-Loss)
                        </label>
                        <button
                          type="button"
                          disabled={!isAdmin}
                          onClick={() => setConnorsPureNoStop((prev) => !prev)}
                          className={`w-full px-3 py-1.5 rounded-lg border text-xs font-mono font-semibold transition ${
                            connorsPureNoStop
                              ? 'bg-rose-500/25 border-rose-400/55 text-rose-200'
                              : 'bg-terminal-panel border-terminal-border text-slate-300 hover:border-slate-500'
                          }`}
                        >
                          {connorsPureNoStop ? '⚠️ ATIVO — Sem Stop-Loss (Puro)' : 'DESLIGADO — Com Stop Catástrofe'}
                        </button>
                      </div>
                    </>
                  )}

                  {activeBotTab === 'turtle_pyramid' && (
                    <>
                      <div className="col-span-2">
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Sistema Turtle Donchian
                        </label>
                        <div className="grid grid-cols-3 gap-1 bg-terminal-panel p-1 rounded-lg border border-terminal-border">
                          {[
                            { id: 'S1', label: 'S1 (20d/10d)' },
                            { id: 'S2', label: 'S2 (55d/20d)' },
                            { id: 'S1_S2', label: 'S1 + S2' },
                          ].map((opt) => (
                            <button
                              key={opt.id}
                              type="button"
                              disabled={!isAdmin}
                              onClick={() => setTurtleSystemMode(opt.id)}
                              className={`py-1 px-1.5 rounded text-[10px] font-mono font-semibold transition ${
                                turtleSystemMode === opt.id
                                  ? 'bg-teal-500/25 text-teal-200 border border-teal-400/45'
                                  : 'text-slate-400 hover:text-slate-200'
                              }`}
                            >
                              {opt.label}
                            </button>
                          ))}
                        </div>
                      </div>
                      <div>
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Risco/Unid. (%)
                        </label>
                        <input
                          type="number"
                          step="0.25"
                          min="0.5"
                          max="5"
                          value={riskPerUnitPct}
                          onChange={(e) => setRiskPerUnitPct(e.target.value)}
                          disabled={!isAdmin}
                          className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Máx Un./Ativo
                        </label>
                        <input
                          type="number"
                          min="1"
                          max="4"
                          value={maxPyramidUnits}
                          onChange={(e) => setMaxPyramidUnits(e.target.value)}
                          disabled={!isAdmin}
                          className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                          Máx Un. Carteira
                        </label>
                        <input
                          type="number"
                          min="2"
                          max="24"
                          value={maxTotalUnits}
                          onChange={(e) => setMaxTotalUnits(e.target.value)}
                          disabled={!isAdmin}
                          className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                        />
                      </div>
                    </>
                  )}

                  {activeBotTab === 'qullamaggie' && (
                    <div>
                      <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                        Parcial (%)
                      </label>
                      <div className="grid grid-cols-2 gap-1 bg-terminal-panel p-1 rounded-lg border border-terminal-border">
                        {['40', '50'].map((pct) => (
                          <button
                            key={pct}
                            type="button"
                            disabled={!isAdmin}
                            onClick={() => setPartialExitPct(pct)}
                            className={`py-1 rounded text-[11px] font-mono font-semibold transition ${
                              String(Number(partialExitPct)) === pct
                                ? 'bg-cyan-500/25 text-cyan-200 border border-cyan-400/40'
                                : 'text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            {pct}%
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      {activeBotTab === 'connors_rsi2'
                        ? 'Stop Catástrofe (5–25%)'
                        : `Stop Máx (≤ ${maxStopCeiling}%)`}
                    </label>
                    <input
                      type="number"
                      step="0.5"
                      min={activeBotTab === 'connors_rsi2' ? '5' : '2'}
                      max={maxStopCeiling}
                      value={maxStopPct}
                      onChange={(e) => setMaxStopPct(e.target.value)}
                      disabled={!isAdmin || (activeBotTab === 'connors_rsi2' && connorsPureNoStop)}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400 disabled:opacity-45"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      Cooldown (dias)
                    </label>
                    <input
                      type="number"
                      min="0"
                      max="30"
                      value={cooldownDays}
                      onChange={(e) => setCooldownDays(e.target.value)}
                      disabled={!isAdmin}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                    />
                  </div>

                  {activeBotTab === 'minervini' && (
                    <div>
                      <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                        Score VCP Mín
                      </label>
                      <input
                        type="number"
                        min="40"
                        max="95"
                        value={minVcpScore}
                        onChange={(e) => setMinVcpScore(e.target.value)}
                        disabled={!isAdmin}
                        className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                      />
                    </div>
                  )}

                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      Máx. Posições
                    </label>
                    <input
                      type="number"
                      min="1"
                      max="15"
                      value={maxPositionsCfg}
                      onChange={(e) => setMaxPositionsCfg(e.target.value)}
                      disabled={!isAdmin}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      Máx. Setor
                    </label>
                    <input
                      type="number"
                      min="1"
                      max="7"
                      value={maxPerSector}
                      onChange={(e) => setMaxPerSector(e.target.value)}
                      disabled={!isAdmin}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                      Máx. Cripto
                    </label>
                    <input
                      type="number"
                      min="1"
                      max="7"
                      value={maxCryptoPos}
                      onChange={(e) => setMaxCryptoPos(e.target.value)}
                      disabled={!isAdmin}
                      className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                    />
                  </div>

                  <div className="flex items-center">
                    <button
                      type="submit"
                      disabled={!isAdmin || Boolean(busyAction)}
                      className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-400/45 text-emerald-200 transition disabled:opacity-50"
                    >
                      <Settings2 className="w-3.5 h-3.5" />
                      Guardar
                    </button>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                  <button
                    type="button"
                    onClick={() => handleTestTelegram(activeBotTab)}
                    disabled={!isAdmin || Boolean(busyAction)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/40 text-cyan-200 transition disabled:opacity-50"
                  >
                    <Send className="w-3.5 h-3.5" />
                    {busyAction === 'telegram' ? '...' : 'Testar Telegram'}
                  </button>
                  <button
                    type="button"
                    onClick={handleSyncCloudBackup}
                    disabled={!isAdmin || Boolean(busyAction)}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-400/40 text-indigo-200 transition disabled:opacity-50"
                  >
                    <Cloud className="w-3.5 h-3.5" />
                    {busyAction === 'backup' ? '...' : 'Guardar Backup Cloud'}
                  </button>
                </div>
              </form>
            )}
          </section>

          {/* 7 Performance KPI Cards */}
          <section className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-7 gap-3">
            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">Equity Total</div>
              <div className="text-lg font-mono font-bold text-white mt-1">
                {Number(metrics.equity_eur ?? 500).toFixed(2)}€
              </div>
              <div className="text-[10px] text-slate-500 font-mono">
                Base {Number(metrics.initial_capital_eur ?? 500).toFixed(0)}€
              </div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">Saldo Disponível</div>
              <div className="text-lg font-mono font-bold text-cyan-200 mt-1">
                {Number(metrics.cash_eur ?? 500).toFixed(2)}€
              </div>
              <div className="text-[10px] text-slate-500 font-mono">
                Alocado: {Number(metrics.invested_eur ?? 0).toFixed(2)}€
              </div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">P&L Total</div>
              <div className={`text-lg font-mono font-bold mt-1 ${Number(metrics.total_pnl_eur ?? 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                {Number(metrics.total_pnl_eur ?? 0) >= 0 ? '+' : ''}
                {Number(metrics.total_pnl_eur ?? 0).toFixed(2)}€
              </div>
              <div className={`text-[10px] font-mono ${Number(metrics.total_pnl_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {formatPct(metrics.total_pnl_pct ?? 0)}
              </div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">Win Rate</div>
              <div className="text-lg font-mono font-bold text-white mt-1">
                {Number(metrics.win_rate_pct ?? 0).toFixed(1)}%
              </div>
              <div className="text-[10px] text-slate-500 font-mono">
                {metrics.wins ?? 0}W / {metrics.losses ?? 0}L
              </div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">Profit Factor</div>
              <div className="text-lg font-mono font-bold text-emerald-300 mt-1">
                {Number(metrics.profit_factor ?? 0).toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500 font-mono">
                {metrics.closed_trades_count ?? 0} fechadas
              </div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">Drawdown Máx</div>
              <div className="text-lg font-mono font-bold text-rose-300 mt-1">
                -{Number(metrics.max_drawdown_pct ?? 0).toFixed(2)}%
              </div>
              <div className="text-[10px] text-slate-500 font-mono">Pico → Vale</div>
            </div>

            <div className="rounded-xl border border-terminal-border bg-terminal-card p-3.5">
              <div className="text-[10px] font-mono uppercase text-slate-400">
                {activeBotTab === 'turtle_pyramid' ? 'Unidades / Posições' : 'Posições Abertas'}
              </div>
              {activeBotTab === 'turtle_pyramid' ? (
                <>
                  <div className="text-lg font-mono font-bold text-teal-300 mt-1">
                    🐢 {metrics.open_units_count ?? 0} / {metrics.max_total_units ?? 12} un.
                  </div>
                  <div className="text-[10px] text-slate-400 font-mono">
                    Ativos: {metrics.open_positions_count ?? 0}/{metrics.max_positions ?? 6} • {tgStatus.telegram_configured ? 'TG ON' : 'TG OFF'}
                  </div>
                </>
              ) : (
                <>
                  <div className="text-lg font-mono font-bold text-amber-200 mt-1">
                    {metrics.open_positions_count ?? 0} / {metrics.max_positions ?? 7}
                  </div>
                  <div className="text-[10px] text-slate-500 font-mono">
                    {tgStatus.telegram_configured ? 'Telegram: ON' : 'Telegram: OFF'}
                  </div>
                </>
              )}
            </div>
          </section>

          {/* Individual Equity Curve */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-display text-sm font-bold text-white">
                  Curva de Capital — {meta.short_label || activeBotTab} (Conta {nativeCapFmt})
                </h3>
                <p className="text-[11px] text-slate-400">
                  Evolução diária real com {cfg.slippage_fee_pct ?? 0.15}% de slippage/comissões por ordem e gaps de abertura.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
                {activeBotTab === 'turtle_pyramid' ? (
                  <>
                    <span className="px-2 py-0.5 rounded bg-teal-500/15 border border-teal-500/35 text-teal-200">
                      Sizing: {cfg.risk_per_unit_pct ?? 2}% Risco / 2N (Teto 15%/un.)
                    </span>
                    <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-200">
                      Sistema {cfg.turtle_system_mode || 'S1'} • Pirâmide +0.5N (até {cfg.max_pyramid_units ?? 4}/ativo • {cfg.max_total_units ?? 12} totais)
                    </span>
                  </>
                ) : activeBotTab === 'connors_rsi2' ? (
                  <>
                    <span className="px-2 py-0.5 rounded bg-rose-500/15 border border-rose-500/35 text-rose-200">
                      RSI(2) &lt; {cfg.rsi2_threshold ?? 10} • Preço &gt; SMA 200 • Fecha 100% &gt; SMA 5
                    </span>
                    <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-200">
                      {cfg.connors_pure_no_stop ? 'Modo Puro (Sem Stop)' : `Stop Catástrofe -${cfg.max_stop_pct ?? 12}%`}
                      {Number(cfg.max_hold_days || 0) > 0 ? ` • Time Stop ${cfg.max_hold_days}d` : ''}
                    </span>
                  </>
                ) : (
                  <>
                    <span className="px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-300">
                      Alocação: 1/{metrics.max_positions ?? 7} (~{(100 / Math.max(metrics.max_positions ?? 7, 1)).toFixed(1)}%)
                    </span>
                    <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-200">
                      Stop ≤ {cfg.max_stop_pct ?? 7}% • Trailing {TRAILING_LABELS[cfg.trailing_ma_mode] || cfg.trailing_ma_mode} • Máx {cfg.max_positions_per_sector ?? 2}/Setor • {cfg.max_crypto_positions ?? 3} Cripto
                    </span>
                  </>
                )}
              </div>
            </div>
            <EquityCurveChart points={equityCurve} />
          </section>

          {/* Open Positions Table */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
            <div>
              <h3 className="font-display text-sm font-bold text-white">
                Posições Abertas ({openPositions.length} / {metrics.max_positions ?? 7})
              </h3>
              <p className="text-[11px] text-slate-400">
                Monitorização automática a cada 5 min com saídas autênticas da estratégia {meta.short_label}.
              </p>
            </div>

            {openPositions.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-500 border border-dashed border-terminal-border rounded-xl">
                Sem posições abertas neste bot. Liga-o ou clica em <strong>Executar Ciclo</strong> para avaliar oportunidades.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                      <th className="py-2.5 pr-3">Ativo & Setup</th>
                      <th className="py-2.5 px-3">Entrada (c/ Slip.)</th>
                      <th className="py-2.5 px-3">Atual</th>
                      <th className="py-2.5 px-3">P&L Tempo Real</th>
                      <th className="py-2.5 px-3">Stop → Alvo / Trailing</th>
                      <th className="py-2.5 px-3">Estado</th>
                      <th className="py-2.5 pl-3 text-right">Emergência</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-terminal-border/60">
                    {openPositions.map((pos) => {
                      const pnlEur = Number(pos.unrealized_pnl_eur || 0)
                      const pnlPct = Number(pos.unrealized_pnl_pct || 0)
                      const isWin = pnlEur >= 0
                      const confirming = closingPosId === pos.id
                      const stType = pos.setup_type || 'VCP'

                      return (
                        <tr key={pos.id} className="hover:bg-terminal-hover/40 transition">
                          <td className="py-3 pr-3">
                            <div className="flex items-center gap-1.5">
                              <button
                                onClick={() => onOpenXRay?.(pos.ticker)}
                                className="font-mono font-bold text-cyan-300 hover:text-cyan-200 inline-flex items-center gap-1"
                              >
                                {pos.ticker}
                                <ExternalLink className="w-3 h-3 opacity-60" />
                              </button>
                              <span className={`px-1.5 py-0.2 rounded border text-[9px] font-mono font-bold ${SETUP_BADGE_MAP[stType] || 'bg-slate-700 text-slate-200 border-slate-600'}`}>
                                {stType}
                              </span>
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5 mt-0.5 text-[10px] text-slate-400 font-mono">
                              <span>{pos.asset_type === 'crypto' ? 'Cripto' : 'Ação'}</span>
                              <span>•</span>
                              <span>{pos.sector || 'Outro'}</span>
                              <span>•</span>
                              <span className="text-cyan-300">Rank {Number(pos.priority_score || 0).toFixed(0)}</span>
                              <span>•</span>
                              <span>{Number(pos.allocated_eur || 0).toFixed(2)}€</span>
                            </div>
                          </td>

                          <td className="py-3 px-3 font-mono text-slate-200">
                            <div>
                              {formatPrice(pos.entry_price)}{' '}
                              <span className="text-[10px] text-slate-500">{pos.currency}</span>
                            </div>
                            <div className="text-[10px] text-slate-500">{Number(pos.quantity || 0).toFixed(4)} un.</div>
                          </td>

                          <td className="py-3 px-3 font-mono font-semibold text-white">
                            <div>{formatPrice(pos.current_price)}</div>
                            {pos.extended_quote?.extended_price && (
                              <div
                                title={`Cotação indicativa ${pos.extended_quote.extended_label || '23/5'} (apenas visual — bots não executam fora da Sessão Regular)`}
                                className="text-[10px] font-normal text-amber-300/90 mt-0.5 whitespace-nowrap"
                              >
                                Estendido (23/5): {formatPrice(pos.extended_quote.extended_price)}
                                {pos.extended_quote.extended_change_pct !== null && pos.extended_quote.extended_change_pct !== undefined
                                  ? ` (${pos.extended_quote.extended_change_pct >= 0 ? '+' : ''}${Number(pos.extended_quote.extended_change_pct).toFixed(2)}%)`
                                  : ''}
                              </div>
                            )}
                            {pos.extended_quote?.gap_stop_risk && (
                              <div
                                title="Preço indicativo fora de horas está abaixo do Stop atual. O bot NÃO fecha fora de horas; se abrir abaixo às 09:30 ET, executará STOP_LOSS_GAP ao preço real de abertura."
                                className="inline-flex items-center gap-1 mt-1 px-1.5 py-0.5 rounded bg-rose-500/20 border border-rose-500/45 text-[9px] font-bold text-rose-200 whitespace-nowrap"
                              >
                                ⚠️ Risco de Gap na Abertura
                              </div>
                            )}
                          </td>

                          <td className="py-3 px-3 font-mono">
                            <div className={`font-bold flex items-center gap-1 ${isWin ? 'text-emerald-300' : 'text-rose-300'}`}>
                              {isWin ? <TrendingUp className="w-3.5 h-3.5" /> : <TrendingDown className="w-3.5 h-3.5" />}
                              {isWin ? '+' : ''}
                              {pnlEur.toFixed(2)}€
                            </div>
                            <div className={`text-[10px] ${isWin ? 'text-emerald-400/90' : 'text-rose-400/90'}`}>
                              {formatPct(pnlPct)}
                            </div>
                          </td>

                          <td className="py-3 px-3">
                            <StopTargetBar position={pos} trailingMode={cfg.trailing_ma_mode} botId={activeBotTab} />
                          </td>

                          <td className="py-3 px-3">
                            {activeBotTab === 'turtle_pyramid' ? (
                              <div className="space-y-1">
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-teal-500/20 border border-teal-400/45 text-teal-200 text-[10px] font-mono font-bold">
                                  🐢 {pos.pyramid_units || 1}/{pos.max_pyramid_units || 4} UNIDADES
                                </span>
                                <div className="text-[10px] font-mono text-slate-400">
                                  Sistema S{pos.donchian_system || 1} ({Number(pos.donchian_system || 1) === 2 ? '55d/20d' : '20d/10d'})
                                </div>
                              </div>
                            ) : activeBotTab === 'connors_rsi2' ? (
                              <div className="space-y-1">
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-rose-500/15 border border-rose-400/40 text-rose-200 text-[10px] font-mono font-bold">
                                  🩸 RSI(2) {pos.entry_snapshot?.rsi2 ?? '—'}
                                </span>
                                <div className="text-[10px] font-mono text-slate-400">
                                  {Number(pos.current_stop_price || 0) <= 0 ? 'Modo Puro (Sem Stop)' : 'Alvo Fecho > SMA 5'}
                                </div>
                              </div>
                            ) : Boolean(pos.hold_8w_rule_active) ? (
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-500/20 border border-amber-400/45 text-amber-200 text-[10px] font-mono font-bold">
                                🏆 8-WEEK HOLD
                              </span>
                            ) : pos.partial_2r_taken ? (
                              <div className="space-y-1">
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-500/15 border border-emerald-500/35 text-emerald-300 text-[10px] font-mono font-semibold">
                                  <CheckCircle2 className="w-3 h-3" />
                                  Parcial Feita
                                </span>
                                <div className="text-[10px] font-mono text-slate-400">
                                  1.ª parte: {Number(pos.partial_2r_pnl_eur || 0) >= 0 ? '+' : ''}
                                  {Number(pos.partial_2r_pnl_eur || 0).toFixed(2)}€
                                </div>
                              </div>
                            ) : (
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-cyan-500/10 border border-cyan-500/30 text-cyan-200 text-[10px] font-mono">
                                100% Ativa
                              </span>
                            )}
                          </td>

                          <td className="py-3 pl-3 text-right">
                            {confirming ? (
                              <div className="inline-flex items-center gap-1">
                                <button
                                  onClick={() => handleManualClose(pos.id)}
                                  disabled={busyAction === `close-${pos.id}`}
                                  className="px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-rose-500 text-white hover:bg-rose-400 transition"
                                >
                                  {busyAction === `close-${pos.id}` ? '...' : 'Confirmar'}
                                </button>
                                <button
                                  onClick={() => setClosingPosId(null)}
                                  className="px-2 py-1 rounded-lg text-[11px] bg-terminal-panel border border-terminal-border text-slate-300"
                                >
                                  Não
                                </button>
                              </div>
                            ) : (
                              <button
                                onClick={() => setClosingPosId(pos.id)}
                                disabled={!isAdmin}
                                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-rose-500/15 hover:bg-rose-500/25 border border-rose-500/35 text-rose-200 transition disabled:opacity-40"
                              >
                                <ShieldAlert className="w-3.5 h-3.5" />
                                Fechar Agora
                              </button>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {/* Bottom Tabbed Journal / Rejected / Decision Log */}
          <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-terminal-border pb-3">
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  onClick={() => setActiveLogTab('journal')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                    activeLogTab === 'journal'
                      ? 'bg-cyan-500/20 border border-cyan-400/45 text-cyan-100'
                      : 'text-slate-400 hover:text-slate-200 hover:bg-terminal-hover'
                  }`}
                >
                  Journal de Trades ({tradesHistory.length})
                </button>
                <button
                  onClick={() => setActiveLogTab('rejected')}
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                    activeLogTab === 'rejected'
                      ? 'bg-rose-500/20 border border-rose-400/45 text-rose-100'
                      : 'text-slate-400 hover:text-slate-200 hover:bg-terminal-hover'
                  }`}
                >
                  <Ban className="w-3.5 h-3.5" />
                  Oportunidades Rejeitadas ({rejectedList.length})
                </button>
                <button
                  onClick={() => setActiveLogTab('all')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition ${
                    activeLogTab === 'all'
                      ? 'bg-emerald-500/20 border border-emerald-400/45 text-emerald-100'
                      : 'text-slate-400 hover:text-slate-200 hover:bg-terminal-hover'
                  }`}
                >
                  Log de Decisões ({decisionLog.length})
                </button>
              </div>
              <span className="text-[11px] text-slate-500 font-mono">
                Clica numa trade fechada para ver o snapshot completo da estratégia
              </span>
            </div>

            {activeLogTab === 'journal' && (
              tradesHistory.length === 0 ? (
                <div className="py-8 text-center text-xs text-slate-500">
                  Ainda não há trades fechadas no histórico deste bot.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                        <th className="py-2 pr-3">Fecho</th>
                        <th className="py-2 px-3">Ativo & Setup</th>
                        <th className="py-2 px-3">Tipo Saída</th>
                        <th className="py-2 px-3">Entrada → Saída</th>
                        <th className="py-2 px-3">Líquido (€ / %)</th>
                        <th className="py-2 px-3">R / Duração</th>
                        <th className="py-2 pl-3 text-right">Snapshot</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-terminal-border/60">
                      {tradesHistory.map((tr) => {
                        const pnl = Number(tr.net_pnl_eur || 0)
                        const badge = EXIT_BADGE_MAP[tr.exit_type] || {
                          label: tr.exit_type,
                          cls: 'bg-slate-500/15 text-slate-300 border-slate-500/35',
                        }
                        const stType = tr.setup_type || 'VCP'
                        return (
                          <tr
                            key={tr.id}
                            onClick={() => setSelectedTrade(tr)}
                            className="hover:bg-terminal-hover/50 cursor-pointer transition"
                          >
                            <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-400">
                              {formatTimestamp(tr.closed_at)}
                            </td>
                            <td className="py-2.5 px-3">
                              <div className="flex items-center gap-1.5">
                                <span className="font-mono font-bold text-white">{tr.ticker}</span>
                                <span className={`px-1.5 py-0.2 rounded border text-[9px] font-mono font-bold ${SETUP_BADGE_MAP[stType] || 'bg-slate-700 text-slate-200 border-slate-600'}`}>
                                  {stType}
                                </span>
                                {Boolean(tr.hold_8w_rule_active) && <span title="Regra 8 Semanas">🏆</span>}
                                {Number(tr.pyramid_units || 1) > 1 && (
                                  <span
                                    className="px-1.5 py-0.2 rounded bg-teal-500/15 border border-teal-400/40 text-[9px] font-mono font-bold text-teal-200"
                                    title={`Pirâmide Turtle com ${tr.pyramid_units} unidades`}
                                  >
                                    🐢 {tr.pyramid_units}u
                                  </span>
                                )}
                              </div>
                              <div className="text-[10px] text-slate-500 font-mono">
                                {tr.sector || 'Outro'} • Rank {Number(tr.priority_score || 0).toFixed(0)}
                              </div>
                            </td>
                            <td className="py-2.5 px-3">
                              <span className={`px-2 py-0.5 rounded-md border text-[10px] font-mono font-semibold ${badge.cls}`}>
                                {badge.label}
                              </span>
                            </td>
                            <td className="py-2.5 px-3 font-mono text-slate-200">
                              {formatPrice(tr.entry_price)} → {formatPrice(tr.exit_price)}
                            </td>
                            <td className={`py-2.5 px-3 font-mono font-bold ${pnl >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                              {pnl >= 0 ? '+' : ''}
                              {pnl.toFixed(2)}€{' '}
                              <span className="text-[10px] font-normal">({formatPct(tr.net_pnl_pct)})</span>
                            </td>
                            <td className="py-2.5 px-3 font-mono text-[11px] text-slate-300">
                              {Number(tr.r_multiple || 0) >= 0 ? '+' : ''}
                              {Number(tr.r_multiple || 0).toFixed(2)}R • {formatDurationPt(tr.duration_hours)}
                            </td>
                            <td className="py-2.5 pl-3 text-right">
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation()
                                  setSelectedTrade(tr)
                                }}
                                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/35 text-cyan-200 text-[11px] font-semibold"
                              >
                                <Eye className="w-3 h-3" />
                                Detalhes
                              </button>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )
            )}

            {activeLogTab === 'rejected' && (
              rejectedList.length === 0 ? (
                <div className="py-8 text-center text-xs text-slate-500">
                  Nenhuma oportunidade rejeitada registada para este bot.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                        <th className="py-2 pr-3">Hora</th>
                        <th className="py-2 px-3">Ativo</th>
                        <th className="py-2 px-3">Preço / Pivô</th>
                        <th className="py-2 px-3">Stop Real %</th>
                        <th className="py-2 px-3">Score</th>
                        <th className="py-2 pl-3">Motivo da Rejeição</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-terminal-border/60">
                      {rejectedList.map((item) => (
                        <tr key={item.id} className="hover:bg-terminal-hover/40">
                          <td className="py-2.5 pr-3 font-mono text-[11px] text-slate-400 whitespace-nowrap">
                            {formatTimestamp(item.created_at)}
                          </td>
                          <td className="py-2.5 px-3 font-mono font-bold text-white whitespace-nowrap">
                            {item.ticker !== 'SYSTEM' ? (
                              <button onClick={() => onOpenXRay?.(item.ticker)} className="text-cyan-300 hover:underline">
                                {item.ticker}
                              </button>
                            ) : (
                              item.ticker
                            )}
                          </td>
                          <td className="py-2.5 px-3 font-mono text-[11px] text-slate-300 whitespace-nowrap">
                            {item.price ? formatPrice(item.price) : '—'}
                            {item.pivot_price ? ` / ${formatPrice(item.pivot_price)}` : ''}
                          </td>
                          <td className="py-2.5 px-3 font-mono text-[11px] whitespace-nowrap">
                            {item.technical_stop_pct !== null && item.technical_stop_pct !== undefined ? (
                              <span className={Number(item.technical_stop_pct) > Number(cfg.max_stop_pct ?? 7) ? 'text-rose-300 font-bold' : 'text-slate-300'}>
                                {Number(item.technical_stop_pct).toFixed(2)}%
                              </span>
                            ) : (
                              '—'
                            )}
                          </td>
                          <td className="py-2.5 px-3 font-mono text-[11px] text-slate-300">
                            {item.vcp_score ? Number(item.vcp_score).toFixed(0) : '—'}
                          </td>
                          <td className="py-2.5 pl-3 text-rose-200/95 leading-snug">{item.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            )}

            {activeLogTab === 'all' && (
              decisionLog.length === 0 ? (
                <div className="py-8 text-center text-xs text-slate-500">Sem registos de decisão ainda.</div>
              ) : (
                <div className="space-y-1.5 max-h-96 overflow-y-auto pr-1">
                  {decisionLog.map((lg) => {
                    const badge = DECISION_BADGE_MAP[lg.decision] || {
                      label: lg.decision,
                      cls: 'bg-slate-500/15 text-slate-300 border-slate-500/35',
                    }
                    return (
                      <div
                        key={lg.id}
                        className="flex flex-wrap sm:flex-nowrap items-start gap-2.5 px-3 py-2 rounded-xl bg-terminal-panel/70 border border-terminal-border/70 text-xs"
                      >
                        <span className="font-mono text-[10px] text-slate-500 whitespace-nowrap mt-0.5">
                          {formatTimestamp(lg.created_at)}
                        </span>
                        <span className={`px-2 py-0.5 rounded border text-[10px] font-mono font-bold whitespace-nowrap ${badge.cls}`}>
                          {badge.label}
                        </span>
                        <span className="font-mono font-bold text-white whitespace-nowrap">{lg.ticker}</span>
                        <span className="text-slate-300 flex-1 leading-snug">{lg.reason}</span>
                      </div>
                    )
                  })}
                </div>
              )
            )}
          </section>
        </div>
      )}

      {/* Reset Portfolio Confirmation Modal (Scoped ONLY to activeBotTab!) */}
      {resetConfirmOpen && activeBotTab !== 'arena' && (
        <div
          onClick={() => setResetConfirmOpen(false)}
          className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-2xl border border-rose-500/40 bg-[#0b1222] p-5 space-y-4 shadow-2xl"
          >
            <div className="flex items-start gap-3">
              <div className="w-10 h-10 rounded-xl bg-rose-500/15 border border-rose-500/40 flex items-center justify-center shrink-0">
                <AlertTriangle className="w-5 h-5 text-rose-400" />
              </div>
              <div>
                <h3 className="font-display text-sm font-bold text-white">
                  Reiniciar {meta.short_label || activeBotTab} para {nativeCapEur.toFixed(2)}€?
                </h3>
                <p className="text-xs text-slate-400 mt-1 leading-relaxed">
                  Esta ação limpa apenas a carteira, posições, histórico e logs de <strong>{meta.label || activeBotTab}</strong>, repondo o saldo para <strong>{nativeCapEur.toFixed(2)}€</strong>. Os outros 5 bots da Arena permanecem intactos.
                </p>
              </div>
            </div>
            <div className="flex items-center justify-end gap-2">
              <button
                onClick={() => setResetConfirmOpen(false)}
                className="px-3.5 py-2 rounded-xl text-xs font-medium bg-terminal-panel border border-terminal-border text-slate-300 hover:text-white"
              >
                Cancelar
              </button>
              <button
                onClick={handleResetPortfolio}
                disabled={busyAction === 'reset'}
                className="px-4 py-2 rounded-xl text-xs font-semibold bg-rose-500 hover:bg-rose-400 text-white transition disabled:opacity-50"
              >
                {busyAction === 'reset' ? 'A reiniciar...' : `Sim, Reiniciar ${nativeCapFmt}`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Strategy-Specific Entry Snapshot Modal */}
      <SnapshotModal
        trade={selectedTrade}
        onClose={() => setSelectedTrade(null)}
        onOpenXRay={onOpenXRay}
      />
    </div>
  )
}
