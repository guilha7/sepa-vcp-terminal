import React, { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  AlertTriangle,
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
  X,
  Zap,
} from 'lucide-react'
import { api, formatPct, formatPrice, formatTimestamp } from '../services/api'
import { EquityCurveChart } from '../components/EquityCurveChart'

const EXIT_BADGE_MAP = {
  STOP_LOSS: { label: 'Stop-Loss', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/35' },
  STOP_LOSS_GAP: { label: 'Stop-Loss (Gap)', cls: 'bg-rose-600/20 text-rose-200 border-rose-500/45' },
  BREAKEVEN: { label: 'Breakeven', cls: 'bg-slate-500/20 text-slate-200 border-slate-400/35' },
  TRAILING_EMA10: { label: 'Trailing EMA 10', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  TRAILING_SMA20: { label: 'Trailing SMA 20', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  MANUAL_CLOSE: { label: 'Fecho Manual', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/35' },
}

const DECISION_BADGE_MAP = {
  EXECUTED_BUY: { label: 'COMPRA', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  PARTIAL_2R: { label: 'PARCIAL 2R', cls: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/35' },
  EXECUTED_SELL: { label: 'FECHO', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/35' },
  REJECTED: { label: 'REJEITADA', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/35' },
  SYSTEM: { label: 'SISTEMA', cls: 'bg-slate-500/15 text-slate-300 border-slate-500/35' },
}

const MACRO_BADGE_MAP = {
  VERDE: { label: 'VERDE', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/35' },
  AMARELO: { label: 'AMARELO', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/35' },
  VERMELHO: { label: 'VERMELHO', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/35' },
}

function getMacroBadge(regime) {
  const key = String(regime || '').toUpperCase()
  if (key === 'VERDE' || key === 'RISK_ON') return MACRO_BADGE_MAP.VERDE
  if (key === 'VERMELHO' || key === 'RISK_OFF') return MACRO_BADGE_MAP.VERMELHO
  return MACRO_BADGE_MAP.AMARELO
}

function formatDurationPt(hours) {
  const h = Number(hours || 0)
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} min`
  if (h < 24) return `${h.toFixed(1)}h`
  const d = Math.floor(h / 24)
  const rem = Math.round(h % 24)
  return rem > 0 ? `${d}d ${rem}h` : `${d}d`
}

function StopTargetBar({ position, trailingMode }) {
  const stop = Number(position.current_stop_price || 0)
  const entry = Number(position.entry_price || 0)
  const current = Number(position.current_price || 0)
  const target = Number(position.target_2r_price || 0)
  const partialTaken = Boolean(position.partial_2r_taken)

  const low = Math.min(stop, entry)
  const high = Math.max(target, current * 1.02, entry * 1.05)
  const span = Math.max(high - low, 1e-6)
  const clampPct = (v) => Math.max(0, Math.min(100, ((v - low) / span) * 100))

  const curPos = clampPct(current)
  const entryPos = clampPct(entry)
  const targetPos = clampPct(target)
  const isPositive = current >= entry

  return (
    <div className="min-w-[200px] space-y-1.5">
      <div className="flex items-center justify-between text-[10px] font-mono">
        <span className="text-rose-300" title="Stop Atual">
          Stop {formatPrice(stop)}
        </span>
        <span className="text-emerald-300" title="Alvo Parcial 2R">
          2R {formatPrice(target)}
        </span>
      </div>
      <div className="relative h-2 rounded-full bg-slate-800/90 border border-terminal-border overflow-visible">
        <div
          className={`h-full rounded-full transition-all ${
            isPositive ? 'bg-gradient-to-r from-cyan-500/70 to-emerald-400' : 'bg-gradient-to-r from-rose-500 to-amber-400'
          }`}
          style={{ width: `${curPos}%` }}
        />
        {/* Entry marker */}
        <div
          title={`Entrada: ${formatPrice(entry)}`}
          className="absolute top-[-2px] bottom-[-2px] w-[2px] bg-slate-200/80"
          style={{ left: `${entryPos}%` }}
        />
        {/* 2R target marker */}
        <div
          title={`Alvo 2R: ${formatPrice(target)}`}
          className="absolute top-[-2px] bottom-[-2px] w-[2px] bg-emerald-300/80"
          style={{ left: `${targetPos}%` }}
        />
        {/* Live price dot */}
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
        {partialTaken ? (
          <span className="text-cyan-300 font-semibold">
            2R ✓ • Trailing {trailingMode}
            {position.trailing_ma_value ? ` (${formatPrice(position.trailing_ma_value)})` : ''}
          </span>
        ) : (
          <span>A aguardar 2R (50%)</span>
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
            <div className="flex items-center gap-2">
              <span className="font-mono text-base font-bold text-white">{trade.ticker}</span>
              <span className="px-2 py-0.5 text-[10px] font-mono rounded-md bg-cyan-500/15 border border-cyan-500/35 text-cyan-200">
                Snapshot de Entrada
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
              <div
                className={`text-sm font-mono font-bold mt-1 ${
                  Number(trade.net_pnl_eur) >= 0 ? 'text-emerald-300' : 'text-rose-300'
                }`}
              >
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
              <div className="text-[10px] uppercase font-mono text-emerald-300 mb-1">Motivo da Entrada</div>
              <p className="text-slate-200 leading-relaxed">{trade.entry_reason || '—'}</p>
            </div>
            <div className="p-3 rounded-xl bg-amber-500/5 border border-amber-500/25">
              <div className="text-[10px] uppercase font-mono text-amber-300 mb-1">Motivo da Saída ({trade.exit_type})</div>
              <p className="text-slate-200 leading-relaxed">{trade.exit_reason || '—'}</p>
            </div>
          </div>

          {/* Snapshot Indicadores */}
          <div className="p-3.5 rounded-xl bg-terminal-panel border border-terminal-border space-y-2.5">
            <div className="text-[10px] uppercase font-mono text-cyan-300">Indicadores no Momento da Entrada</div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 font-mono text-[11px]">
              <div>
                <span className="text-slate-400">Score VCP: </span>
                <span className="text-white font-semibold">{Number(snap.score ?? trade.vcp_score ?? 0).toFixed(1)}/100</span>
              </div>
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
                <span className="text-slate-400">Macro: </span>
                <span className="text-white font-semibold">{trade.macro_regime || snap.macro_regime || '—'}</span>
              </div>
              <div>
                <span className="text-slate-400">RS Rating: </span>
                <span className="text-white font-semibold">
                  {snap.rs_rating ?? '—'}{snap.rs_new_high ? ' (RS NH ★)' : ''}
                </span>
              </div>
              <div>
                <span className="text-slate-400">Pivô VCP: </span>
                <span className="text-white font-semibold">{snap.pivot_price ? formatPrice(snap.pivot_price) : '—'}</span>
              </div>
              <div>
                <span className="text-slate-400">Vol. Projetado: </span>
                <span className="text-white font-semibold">
                  {snap.projected_volume_ratio ? `${Number(snap.projected_volume_ratio).toFixed(2)}x` : '—'}
                </span>
              </div>
              <div>
                <span className="text-slate-400">Stop Técnico: </span>
                <span className="text-rose-300 font-semibold">
                  {formatPrice(trade.initial_stop_price)} (-{Number(trade.initial_risk_pct || 0).toFixed(2)}%)
                </span>
              </div>
            </div>
            {snap.priority_breakdown && (
              <div className="text-[10px] font-mono text-slate-400 pt-1">
                Ranking: RS {snap.priority_breakdown.rs_pts}/35 • Stop {snap.priority_breakdown.risk_pts}/25 • Vol{' '}
                {snap.priority_breakdown.volume_pts}/20 • Setor {snap.priority_breakdown.sector_pts}/15 • Pivô{' '}
                {snap.priority_breakdown.pivot_pts}/5
              </div>
            )}
            {contractions.length > 0 && (
              <div className="text-[11px] font-mono text-slate-300 pt-1">
                <span className="text-slate-400">Contrações VCP: </span>
                {contractions.map((c, i) => `T${i + 1}: -${Number(c).toFixed(1)}%`).join(' → ')}
              </div>
            )}
          </div>

          {/* Notícias no momento */}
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
  const [dashboard, setDashboard] = useState(null)
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [feedback, setFeedback] = useState(null) // { type: 'success'|'warning'|'error', text: string }

  // Settings form
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [slippagePct, setSlippagePct] = useState('0.15')
  const [trailingMode, setTrailingMode] = useState('EMA10')
  const [maxStopPct, setMaxStopPct] = useState('7.0')
  const [cooldownDays, setCooldownDays] = useState('5')
  const [minVcpScore, setMinVcpScore] = useState('65')
  const [allowRedTestMode, setAllowRedTestMode] = useState(false)
  const [maxPerSector, setMaxPerSector] = useState('2')
  const [maxCryptoPos, setMaxCryptoPos] = useState('3')

  // Confirm dialogs & tabs
  const [resetConfirmOpen, setResetConfirmOpen] = useState(false)
  const [closingPosId, setClosingPosId] = useState(null)
  const [activeLogTab, setActiveLogTab] = useState('journal') // journal | rejected | all
  const [selectedTrade, setSelectedTrade] = useState(null)

  const syncFormFromConfig = useCallback((cfg) => {
    if (!cfg) return
    setSlippagePct(String(cfg.slippage_fee_pct ?? 0.15))
    setTrailingMode(String(cfg.trailing_ma_mode || 'EMA10'))
    setMaxStopPct(String(cfg.max_stop_pct ?? 7.0))
    setCooldownDays(String(cfg.cooldown_days ?? 5))
    setMinVcpScore(String(cfg.min_vcp_score ?? 65))
    setAllowRedTestMode(Boolean(cfg.allow_red_macro_test_mode))
    setMaxPerSector(String(cfg.max_positions_per_sector ?? 2))
    setMaxCryptoPos(String(cfg.max_crypto_positions ?? 3))
  }, [])

  const loadDashboard = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true)
      try {
        const res = await api.getBotDashboard()
        setDashboard(res)
        if (!silent) syncFormFromConfig(res.config)
      } catch (err) {
        setFeedback({ type: 'error', text: err.message || 'Erro ao carregar Bot Trader.' })
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [syncFormFromConfig],
  )

  useEffect(() => {
    loadDashboard(false)
    const id = setInterval(() => loadDashboard(true), 30000)
    return () => clearInterval(id)
  }, [loadDashboard])

  const handleToggleBot = async () => {
    if (!isAdmin) return
    setBusyAction('toggle')
    setFeedback(null)
    try {
      const res = await api.toggleBot()
      setDashboard(res.dashboard)
      syncFormFromConfig(res.dashboard.config)
      setFeedback({
        type: 'success',
        text: res.enabled
          ? 'Bot Trader LIGADO em modo autónomo (Ações 14:30–21:00 PT / Cripto 24/7).'
          : 'Bot Trader PAUSADO. Nenhuma ordem automática será executada.',
      })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleRunCycleNow = async () => {
    if (!isAdmin) return
    setBusyAction('cycle')
    setFeedback(null)
    try {
      const res = await api.runBotCycle(null, false)
      setDashboard(res.dashboard)
      const openedN = res.result?.opened?.length || 0
      const rejN = res.result?.rejected || 0
      const modeTag = res.result?.red_test_mode ? ' [Modo Teste VERMELHO 1/4]' : ''
      const statusTxt =
        res.result?.status === 'risk_off_blocked'
          ? 'Ciclo concluído: Semáforo Macro Vermelho (Risk-Off) bloqueou novas compras.'
          : `Ciclo concluído${modeTag}: ${openedN} nova(s) posição(ões) aberta(s), ${rejN} oportunidade(s) rejeitada(s).`
      setFeedback({ type: openedN > 0 ? 'success' : 'warning', text: statusTxt })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleToggleRedTestMode = async () => {
    if (!isAdmin || busyAction) return
    const nextVal = !allowRedTestMode
    setAllowRedTestMode(nextVal)
    setBusyAction('red-toggle')
    setFeedback(null)
    try {
      const res = await api.updateBotConfig({ allow_red_macro_test_mode: nextVal })
      setDashboard(res.dashboard)
      syncFormFromConfig(res.dashboard.config)
      setFeedback({
        type: nextVal ? 'warning' : 'success',
        text: nextVal
          ? 'Modo Teste Vermelho ATIVADO e guardado: o Bot pode abrir posições reduzidas (1/4) mesmo em Semáforo Vermelho.'
          : 'Modo Teste Vermelho DESATIVADO: o Semáforo Vermelho volta a bloquear novas compras.',
      })
    } catch (err) {
      setAllowRedTestMode(!nextVal)
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleSaveSettings = async (e) => {
    e.preventDefault()
    if (!isAdmin) return
    setBusyAction('config')
    setFeedback(null)
    try {
      const res = await api.updateBotConfig({
        slippage_fee_pct: Number(slippagePct),
        trailing_ma_mode: trailingMode,
        max_stop_pct: Number(maxStopPct),
        cooldown_days: Number(cooldownDays),
        min_vcp_score: Number(minVcpScore),
        allow_red_macro_test_mode: Boolean(allowRedTestMode),
        max_positions_per_sector: Number(maxPerSector),
        max_crypto_positions: Number(maxCryptoPos),
      })
      setDashboard(res.dashboard)
      syncFormFromConfig(res.dashboard.config)
      setFeedback({ type: 'success', text: 'Definições do Bot guardadas em SQLite.' })
    } catch (err) {
      setFeedback({ type: 'error', text: err.message })
    } finally {
      setBusyAction('')
    }
  }

  const handleResetPortfolio = async () => {
    if (!isAdmin) return
    setBusyAction('reset')
    setFeedback(null)
    try {
      const res = await api.resetBotPortfolio(500.0)
      setDashboard(res.dashboard)
      syncFormFromConfig(res.dashboard.config)
      setResetConfirmOpen(false)
      setFeedback({ type: 'success', text: 'Carteira fictícia reiniciada para 500,00€ (histórico e logs limpos).' })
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
      setDashboard(res.dashboard)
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

  const handleTestTelegram = async () => {
    if (!isAdmin) return
    setBusyAction('telegram')
    setFeedback(null)
    try {
      const res = await api.testBotTelegram()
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
      if (res.dashboard) setDashboard(res.dashboard)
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

  if (loading && !dashboard) {
    return (
      <div className="p-8 rounded-2xl border border-terminal-border bg-terminal-card text-center text-xs text-slate-400">
        A carregar Bot Trader Autónomo...
      </div>
    )
  }

  const cfg = dashboard?.config || {}
  const metrics = dashboard?.metrics || {}
  const equityCurve = dashboard?.equity_curve || []
  const openPositions = dashboard?.open_positions || []
  const tradesHistory = dashboard?.trades_history || []
  const rejectedList = dashboard?.rejected_opportunities || []
  const decisionLog = dashboard?.decision_log || []
  const tgStatus = dashboard?.telegram_status || {}
  const cloudBackup = dashboard?.cloud_backup || {}
  const botEnabled = Boolean(cfg.enabled)

  return (
    <div className="space-y-5">
      {/* Header & Control Panel */}
      <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-emerald-500/25 to-cyan-500/20 border border-emerald-400/35 flex items-center justify-center">
                <Bot className="w-5 h-5 text-emerald-300" />
              </div>
              <div>
                <h2 className="font-display text-lg font-bold text-white flex flex-wrap items-center gap-2.5">
                  Bot Trader Autónomo (Paper 500€)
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
                  {Boolean(cfg.allow_red_macro_test_mode) && (
                    <span
                      title="Modo Teste ativo: permite compras reduzidas (1/4) mesmo com Semáforo Vermelho"
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-rose-500/15 text-rose-200 border border-rose-500/40"
                    >
                      MODO TESTE VERMELHO (1/4)
                    </span>
                  )}
                </h2>
                <p className="text-xs text-slate-400">
                  Execução 100% automática estilo Minervini SEPA/VCP • Semáforo Macro • Stop Técnico Real ≤ {cfg.max_stop_pct ?? 7}% • Parcial 2R + Trailing {cfg.trailing_ma_mode || 'EMA10'}
                </p>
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
                Último monitor 5m: <strong className="text-slate-200">{formatTimestamp(cfg.last_monitor_at)}</strong>
              </span>
              <span>•</span>
              <span
                className={`px-2 py-0.5 rounded-md border text-[10px] ${
                  cfg.us_market_open_now
                    ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                    : 'bg-slate-800/70 border-terminal-border text-slate-400'
                }`}
              >
                {cfg.us_market_open_now ? 'Bolsa EUA Aberta (14:30–21:00 PT)' : 'Bolsa EUA Fechada • Cripto 24/7'}
              </span>
              <span>•</span>
              <span
                title={
                  cloudBackup.configured
                    ? `Persistência Cloud ativa (${cloudBackup.repo} @ ${cloudBackup.branch})${
                        cloudBackup.last_error ? ` • Último erro: ${cloudBackup.last_error}` : ''
                      }`
                    : 'Define GITHUB_BACKUP_TOKEN no Render para guardar dados automaticamente entre deploys'
                }
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[10px] ${
                  cloudBackup.configured
                    ? cloudBackup.last_error
                      ? 'bg-rose-500/10 border-rose-500/35 text-rose-300'
                      : 'bg-cyan-500/10 border-cyan-500/35 text-cyan-300'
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

          {/* Primary Controls */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={handleToggleBot}
              disabled={!isAdmin || Boolean(busyAction)}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold border transition disabled:opacity-50 ${
                botEnabled
                  ? 'bg-amber-500/15 hover:bg-amber-500/25 border-amber-400/45 text-amber-200'
                  : 'bg-emerald-500/20 hover:bg-emerald-500/30 border-emerald-400/50 text-emerald-200'
              }`}
            >
              {botEnabled ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
              {busyAction === 'toggle' ? 'A atualizar...' : botEnabled ? 'Pausar Bot' : 'Ligar Bot'}
            </button>

            <button
              onClick={handleRunCycleNow}
              disabled={!isAdmin || Boolean(busyAction)}
              title="Executar imediatamente um ciclo de scan + monitorização"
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
              Reiniciar (500€)
            </button>

            <button
              onClick={() => loadDashboard(false)}
              disabled={loading}
              title="Atualizar dados"
              className="p-2 rounded-xl bg-terminal-panel border border-terminal-border hover:border-cyan-400/40 text-slate-300 transition"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {!isAdmin && (
          <div className="flex items-center gap-2 px-3.5 py-2 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200">
            <Lock className="w-4 h-4 shrink-0 text-amber-300" />
            <span>
              Modo só-leitura (Visitante). Podes acompanhar a carteira, equity e logs do Bot em tempo real; desbloqueia o modo Admin em <strong>Definições</strong> para controlar o Bot.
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

        {/* Collapsible Settings Drawer */}
        {settingsOpen && (
          <form onSubmit={handleSaveSettings} className="pt-3 border-t border-terminal-border space-y-3">
            {/* Red Macro Test Mode Toggle */}
            <div className="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 rounded-xl bg-terminal-panel/90 border border-terminal-border">
              <div>
                <div className="text-xs font-semibold text-white">
                  Permitir compras em Semáforo Vermelho (Modo Teste)
                </div>
                <p className="text-[11px] text-slate-400">
                  Quando ativo, em ambiente <strong>VERMELHO</strong> o bot abre posições reduzidas a <strong>1/4 (~3,5%)</strong> (igual ao Amarelo) e grava o regime no histórico para comparação.
                </p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={allowRedTestMode}
                disabled={!isAdmin || Boolean(busyAction)}
                onClick={handleToggleRedTestMode}
                className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition disabled:opacity-50 ${
                  allowRedTestMode
                    ? 'bg-rose-500/80 border-rose-400'
                    : 'bg-slate-700/80 border-terminal-border'
                }`}
              >
                <span
                  className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition ${
                    allowRedTestMode ? 'translate-x-6' : 'translate-x-1'
                  }`}
                />
              </button>
            </div>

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

              <div>
                <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                  Trailing 2.ª Metade
                </label>
                <div className="grid grid-cols-2 gap-1 bg-terminal-panel p-1 rounded-lg border border-terminal-border">
                  {['EMA10', 'SMA20'].map((m) => (
                    <button
                      key={m}
                      type="button"
                      disabled={!isAdmin}
                      onClick={() => setTrailingMode(m)}
                      className={`py-1 rounded text-[11px] font-mono font-semibold transition ${
                        trailingMode === m
                          ? 'bg-cyan-500/25 text-cyan-200 border border-cyan-400/40'
                          : 'text-slate-400 hover:text-slate-200'
                      }`}
                    >
                      {m === 'EMA10' ? 'EMA 10' : 'SMA 20'}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                  Stop Técnico Máx (%)
                </label>
                <input
                  type="number"
                  step="0.5"
                  min="2"
                  max="7"
                  value={maxStopPct}
                  onChange={(e) => setMaxStopPct(e.target.value)}
                  disabled={!isAdmin}
                  className="w-full px-3 py-1.5 rounded-lg bg-terminal-panel border border-terminal-border text-xs font-mono text-white focus:outline-none focus:border-cyan-400"
                />
              </div>

              <div>
                <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                  Cooldown Stop (dias)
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

              <div>
                <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                  Score VCP Mínimo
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

              <div>
                <label className="block text-[10px] font-mono uppercase text-slate-400 mb-1">
                  Máx. por Setor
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

              <div className="flex flex-wrap items-center gap-1.5 col-span-2 md:col-span-4 lg:col-span-1">
                <button
                  type="submit"
                  disabled={!isAdmin || Boolean(busyAction)}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg text-xs font-semibold bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-400/45 text-emerald-200 transition disabled:opacity-50"
                >
                  <Settings2 className="w-3.5 h-3.5" />
                  Guardar
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={handleTestTelegram}
                disabled={!isAdmin || Boolean(busyAction)}
                title={
                  tgStatus.telegram_configured
                    ? `Telegram configurado (${tgStatus.telegram_chat_id_masked})`
                    : 'Telegram não configurado (.env)'
                }
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-400/40 text-cyan-200 transition disabled:opacity-50"
              >
                <Send className="w-3.5 h-3.5" />
                {busyAction === 'telegram' ? '...' : 'Testar Telegram'}
              </button>
              <button
                type="button"
                onClick={handleSyncCloudBackup}
                disabled={!isAdmin || Boolean(busyAction)}
                title={
                  cloudBackup.configured
                    ? `Guardar snapshot SQLite agora em ${cloudBackup.repo} (${cloudBackup.branch})`
                    : 'Define GITHUB_BACKUP_TOKEN nas variáveis do Render'
                }
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-400/40 text-indigo-200 transition disabled:opacity-50"
              >
                <Cloud className="w-3.5 h-3.5" />
                {busyAction === 'backup' ? '...' : 'Guardar Backup Cloud'}
              </button>
            </div>
          </form>
        )}
      </section>

      {/* Performance KPI Cards */}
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
          <div
            className={`text-lg font-mono font-bold mt-1 ${
              Number(metrics.total_pnl_eur ?? 0) >= 0 ? 'text-emerald-300' : 'text-rose-300'
            }`}
          >
            {Number(metrics.total_pnl_eur ?? 0) >= 0 ? '+' : ''}
            {Number(metrics.total_pnl_eur ?? 0).toFixed(2)}€
          </div>
          <div
            className={`text-[10px] font-mono ${
              Number(metrics.total_pnl_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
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
          <div className="text-[10px] font-mono uppercase text-slate-400">Posições Abertas</div>
          <div className="text-lg font-mono font-bold text-amber-200 mt-1">
            {metrics.open_positions_count ?? 0} / {metrics.max_positions ?? 7}
          </div>
          <div className="text-[10px] text-slate-500 font-mono">
            {tgStatus.telegram_configured ? 'Telegram: ON' : 'Telegram: OFF'}
          </div>
        </div>
      </section>

      {/* Equity Curve + Active Risk Rules Summary */}
      <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="font-display text-sm font-bold text-white">Curva de Capital (Equity Curve — Conta 500€)</h3>
            <p className="text-[11px] text-slate-400">
              Evolução diária real incluindo {cfg.slippage_fee_pct ?? 0.15}% de slippage/comissões por ordem e gaps de abertura.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
            <span className="px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-300">
              Verde: 1/7 (~14,2%)
            </span>
            <span className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/30 text-amber-300">
              Amarelo: 1/4 (~3,5%)
            </span>
            <span className="px-2 py-0.5 rounded bg-rose-500/10 border border-rose-500/30 text-rose-300">
              {cfg.allow_red_macro_test_mode ? 'Vermelho: 1/4 (Modo Teste)' : 'Vermelho: Bloqueio'}
            </span>
            <span className="px-2 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-200">
              Máx. {cfg.max_positions_per_sector ?? 2}/Setor • {cfg.max_crypto_positions ?? 3} Cripto
            </span>
          </div>
        </div>
        <EquityCurveChart points={equityCurve} />

        {/* Performance Comparison by Macro Regime */}
        {metrics.performance_by_macro && (
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 pt-2 border-t border-terminal-border/70">
            {['VERDE', 'AMARELO', 'VERMELHO'].map((reg) => {
              const st = metrics.performance_by_macro[reg] || { trades: 0, wins: 0, win_rate_pct: 0, net_pnl_eur: 0, avg_r: 0 }
              const badge = MACRO_BADGE_MAP[reg]
              const pnlVal = Number(st.net_pnl_eur || 0)
              return (
                <div key={reg} className="px-3 py-2 rounded-xl bg-terminal-panel/70 border border-terminal-border/80 flex items-center justify-between gap-2 text-xs">
                  <div className="space-y-0.5">
                    <span className={`inline-block px-2 py-0.5 rounded border text-[10px] font-mono font-bold ${badge.cls}`}>
                      {reg}
                    </span>
                    <div className="text-[10px] font-mono text-slate-400">
                      {st.trades} trade(s) • WR {Number(st.win_rate_pct).toFixed(0)}% • {Number(st.avg_r) >= 0 ? '+' : ''}
                      {Number(st.avg_r).toFixed(2)}R
                    </div>
                  </div>
                  <div className={`font-mono font-bold text-sm ${pnlVal >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
                    {pnlVal >= 0 ? '+' : ''}
                    {pnlVal.toFixed(2)}€
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* Open Positions Table */}
      <section className="rounded-2xl border border-terminal-border bg-terminal-card p-5 space-y-3">
        <div className="flex items-center justify-between">
          <div>
            <h3 className="font-display text-sm font-bold text-white">
              Posições Abertas ({openPositions.length} / {metrics.max_positions ?? 7})
            </h3>
            <p className="text-[11px] text-slate-400">
              Monitorização automática a cada 5 min: Stop Técnico (com Gaps reais), Parcial 2R (50% + Breakeven) e Trailing {cfg.trailing_ma_mode || 'EMA10'}.
            </p>
          </div>
        </div>

        {openPositions.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-500 border border-dashed border-terminal-border rounded-xl">
            Sem posições abertas de momento. Liga o Bot ou clica em <strong>Executar Ciclo</strong> para avaliar breakouts SEPA/VCP.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                  <th className="py-2.5 pr-3">Ativo</th>
                  <th className="py-2.5 px-3">Entrada (c/ Slip.)</th>
                  <th className="py-2.5 px-3">Atual</th>
                  <th className="py-2.5 px-3">P&L Tempo Real</th>
                  <th className="py-2.5 px-3">Stop → Alvo 2R / Trailing</th>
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

                  return (
                    <tr key={pos.id} className="hover:bg-terminal-hover/40 transition">
                      <td className="py-3 pr-3">
                        <button
                          onClick={() => onOpenXRay?.(pos.ticker)}
                          className="font-mono font-bold text-cyan-300 hover:text-cyan-200 inline-flex items-center gap-1"
                        >
                          {pos.ticker}
                          <ExternalLink className="w-3 h-3 opacity-60" />
                        </button>
                        <div className="flex flex-wrap items-center gap-1.5 mt-0.5 text-[10px] text-slate-400 font-mono">
                          <span>{pos.asset_type === 'crypto' ? 'Cripto' : 'Ação'}</span>
                          <span>•</span>
                          <span>{pos.sector || 'Outro'}</span>
                          <span>•</span>
                          <span className="text-cyan-300" title="Priority Score (0-100)">
                            Rank {Number(pos.priority_score || 0).toFixed(0)}
                          </span>
                          <span>•</span>
                          <span className={`px-1.5 py-0.2 rounded border text-[9px] font-bold ${getMacroBadge(pos.macro_regime).cls}`}>
                            {getMacroBadge(pos.macro_regime).label}
                          </span>
                        </div>
                      </td>

                      <td className="py-3 px-3 font-mono text-slate-200">
                        <div>
                          {formatPrice(pos.entry_price)} <span className="text-[10px] text-slate-500">{pos.currency}</span>
                        </div>
                        <div className="text-[10px] text-slate-500">{Number(pos.quantity || 0).toFixed(4)} un.</div>
                      </td>

                      <td className="py-3 px-3 font-mono font-semibold text-white">
                        {formatPrice(pos.current_price)}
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
                        <StopTargetBar position={pos} trailingMode={cfg.trailing_ma_mode || 'EMA10'} />
                      </td>

                      <td className="py-3 px-3">
                        {pos.partial_2r_taken ? (
                          <div className="space-y-1">
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-500/15 border border-emerald-500/35 text-emerald-300 text-[10px] font-mono font-semibold">
                              <CheckCircle2 className="w-3 h-3" />
                              Parcial 2R Feita
                            </span>
                            <div className="text-[10px] font-mono text-slate-400">
                              Lucro 1.ª ½: {Number(pos.partial_2r_pnl_eur || 0) >= 0 ? '+' : ''}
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

      {/* Bottom Tabbed Panel: Trades Journal / Rejected Opportunities / Full Log */}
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
            Persistência SQLite • Clica numa trade para ver o snapshot completo
          </span>
        </div>

        {/* TAB 1: Closed Trades Journal */}
        {activeLogTab === 'journal' && (
          tradesHistory.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Ainda não há trades fechadas no histórico do Bot.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                    <th className="py-2 pr-3">Fecho</th>
                    <th className="py-2 px-3">Ativo</th>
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
                            <span className={`px-1.5 py-0.2 rounded border text-[9px] font-mono font-bold ${getMacroBadge(tr.macro_regime).cls}`}>
                              {getMacroBadge(tr.macro_regime).label}
                            </span>
                          </div>
                          <div className="text-[10px] text-slate-500 font-mono">
                            {tr.sector || 'Outro'} • Rank {Number(tr.priority_score || 0).toFixed(0)}
                          </div>
                        </td>
                        <td className="py-2.5 px-3">
                          <span className={`px-2 py-0.5 rounded-md border text-[10px] font-mono font-semibold ${badge.cls}`}>
                            {badge.label}
                          </span>
                          {Boolean(tr.partial_2r_taken) && (
                            <span className="ml-1.5 text-[10px] font-mono text-cyan-300">+2R</span>
                          )}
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

        {/* TAB 2: Rejected Opportunities */}
        {activeLogTab === 'rejected' && (
          rejectedList.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Nenhuma oportunidade rejeitada registada até ao momento.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-terminal-border text-[10px] font-mono uppercase text-slate-400">
                    <th className="py-2 pr-3">Hora</th>
                    <th className="py-2 px-3">Ativo</th>
                    <th className="py-2 px-3">Macro</th>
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
                        {item.ticker !== 'MACRO' && item.ticker !== 'SYSTEM' ? (
                          <button
                            onClick={() => onOpenXRay?.(item.ticker)}
                            className="text-cyan-300 hover:underline"
                          >
                            {item.ticker}
                          </button>
                        ) : (
                          item.ticker
                        )}
                      </td>
                      <td className="py-2.5 px-3 font-mono text-[11px] text-slate-300 whitespace-nowrap">
                        {item.macro_regime || '—'}
                      </td>
                      <td className="py-2.5 px-3 font-mono text-[11px] text-slate-300 whitespace-nowrap">
                        {item.price ? formatPrice(item.price) : '—'}
                        {item.pivot_price ? ` / ${formatPrice(item.pivot_price)}` : ''}
                      </td>
                      <td className="py-2.5 px-3 font-mono text-[11px] whitespace-nowrap">
                        {item.technical_stop_pct !== null && item.technical_stop_pct !== undefined ? (
                          <span
                            className={
                              Number(item.technical_stop_pct) > Number(cfg.max_stop_pct ?? 7)
                                ? 'text-rose-300 font-bold'
                                : 'text-slate-300'
                            }
                          >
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

        {/* TAB 3: Full Chronological Decision Log */}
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

      {/* Reset Portfolio Confirmation Modal */}
      {resetConfirmOpen && (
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
                <h3 className="font-display text-sm font-bold text-white">Reiniciar Carteira do Bot para 500,00€?</h3>
                <p className="text-xs text-slate-400 mt-1 leading-relaxed">
                  Esta ação vai fechar/limpar todas as posições abertas, histórico de trades fechadas, curva de capital e log de decisões, repondo o saldo fictício para <strong>500,00€</strong>.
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
                {busyAction === 'reset' ? 'A reiniciar...' : 'Sim, Reiniciar 500€'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Trade Entry Snapshot Modal */}
      <SnapshotModal
        trade={selectedTrade}
        onClose={() => setSelectedTrade(null)}
        onOpenXRay={onOpenXRay}
      />
    </div>
  )
}
