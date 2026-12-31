import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AudioLines, BellRing, Command, ExternalLink, Eye, EyeOff, Moon, Settings2, Sun, WandSparkles, X } from 'lucide-react'
import { api, errorText, fmt, sourceNames, type AlertDraft, type AlertEvent, type AlertItem, type CandleSeries, type CrossPrediction, type DefenseLineEvaluation, type DefenseLineEvent, type Interval, type Plan, type Position, type Quote, type QuoteUpdate, type Settings, type WatchlistItem, type HsbcStatus } from './api'
import { AlertsPanel, Snapshot, SourceBadge, Watchlist } from './components/MarketPanels'
import SettingsModal from './components/SettingsModal'
import ConfirmationDialog from './components/ConfirmationDialog'
import CommandPalette from './components/CommandPalette'
import GlassNavPill, { type AppPage } from './components/GlassNavPill'
import type { WatchRuleEvent, WatchRuleHit, WatchRuleItem } from './rules/types'
import { hitToOverlay, type ChartOverlay } from './rules/overlay'
import { readSlowCache, writeSlowCache } from './utils/slowCache'
import RuleAlertsPanel from './components/RuleAlertsPanel'
import ConnorsExitAlertPanel from './components/ConnorsExitAlertPanel'
import MarketVerdictBar from './components/MarketVerdictBar'
import StockChart from './components/StockChart'
import IndicatorCardsPanel from './components/IndicatorCardsPanel'
import TradingWorkspace, { openHsbc } from './components/TradingWorkspace'
import TradePreviewModal, { requireHsbcConnection, type TradeTarget } from './components/TradePreviewModal'
import HsbcConnectionStatus from './components/HsbcConnectionStatus'
import OrdersPanel from './components/OrdersPanel'
import PendingOrdersCard from './components/PendingOrdersCard'
import { chime, enableAudio } from './utils/audio'
import { createChartSyncStore } from './utils/chartSync'
import { candleKey, mergeCandles, mergeQuotes } from './utils/marketUpdates'
import './terminal-motion.css'

const NotificationsPage = lazy(() => import('./components/NotificationsPage'))
const RulesPage = lazy(() => import('./components/RulesPage'))
const ScannerPage = lazy(() => import('./components/ScannerPage'))
const StrategyPage = lazy(() => import('./components/StrategyPage'))
const ReviewPage = lazy(() => import('./components/ReviewPage'))
const RuleReplayPage = lazy(() => import('./components/RuleReplayPage'))

const PageFallback = () => (
  <div className="mx-auto max-w-[1600px] p-6">
    <div className="panel p-6 text-sm text-slate-400">正在加载页面…</div>
  </div>
)

const initialSettings: Settings = { proxy_url: 'http://127.0.0.1:7890', finnhub_api_key: '', alpaca_api_key: '', alpaca_api_secret: '', data_source: 'auto', refresh_interval_sec: 3, color_scheme: 'us', time_zone: 'et', hsbc_commission_min: 18, hsbc_trade25_enabled: false, hsbc_trade25_remaining_usd: 32000 }
const encoded = encodeURIComponent

// 按规则+标的+周期+版本+收盘柱+阶段去重，保留触发时间最新的记录并倒序排列。
function mergeRuleEvents(incoming: WatchRuleEvent[], existing: WatchRuleEvent[]): WatchRuleEvent[] {
  const map = new Map<string, WatchRuleEvent>()
  for (const ev of [...incoming, ...existing]) {
    const h = ev.hit
    const id = `${h.rule_id}:${h.symbol}:${h.interval}:${h.version}:${h.closed_ts}:${h.stage}`
    const prev = map.get(id)
    if (!prev || new Date(ev.triggered_at).getTime() > new Date(prev.triggered_at).getTime()) {
      map.set(id, ev)
    }
  }
  return Array.from(map.values())
    .sort((a, b) => new Date(b.triggered_at).getTime() - new Date(a.triggered_at).getTime())
    .slice(0, 50)
}

export default function App() {
  const desktop = Boolean(window.screenerDesktop)
  const [activePage, setActivePage] = useState<AppPage>('terminal')
  const [ruleEvents, setRuleEvents] = useState<WatchRuleEvent[]>([])
  const [ruleNames, setRuleNames] = useState<Record<string, string>>({})
  const [refreshingRuleEvents, setRefreshingRuleEvents] = useState(false)
  const [ruleAlertHits, setRuleAlertHits] = useState<WatchRuleEvent[]>([])
  const [activeOverlay, setActiveOverlay] = useState<ChartOverlay | null>(null)
  const [showPalette, setShowPalette] = useState(false)
  const [showConfirmation, setShowConfirmation] = useState(false)
  const [desktopTheme, setDesktopTheme] = useState<'dark' | 'light'>(() => {
    try { return localStorage.getItem('screener_desktop_theme') === 'light' ? 'light' : 'dark' } catch { return 'dark' }
  })
  const [privacyMode, setPrivacyMode] = useState<boolean>(() => {
    try { return localStorage.getItem('screener_privacy_mode') === '1' } catch { return false }
  })
  const toggleTheme = () => setDesktopTheme(current => {
    const next = current === 'dark' ? 'light' : 'dark'
    try { localStorage.setItem('screener_desktop_theme', next) } catch { /* 存储不可用时本次切换仍然生效。 */ }
    return next
  })
  const [settings, setSettings] = useState(initialSettings), [loaded, setLoaded] = useState(false), [showSettings, setShowSettings] = useState(false)
  const [items, setItems] = useState<WatchlistItem[]>([]), [alerts, setAlerts] = useState<AlertItem[]>([]), [plans, setPlans] = useState<Plan[]>([])
  const [positions, setPositions] = useState<Position[]>([])
  const [quotes, setQuotes] = useState<Record<string, Quote>>({}), [selected, setSelected] = useState('AAPL')
  const [loadingQuoteSymbol, setLoadingQuoteSymbol] = useState<string | null>(null)
  const [interval, setInterval] = useState<Interval>('5m')
  const [indicators, setIndicators] = useState<string[]>(['MA5', 'MA20', '成交量'])
  const [chartSync] = useState(createChartSyncStore)
  const [candleCache, setCandleCache] = useState<Record<string, CandleSeries>>({}), [chartError, setChartError] = useState<{ key: string; message: string }>()
  const [prediction, setPrediction] = useState<CrossPrediction | null>(null)
  const [defenseEval, setDefenseEval] = useState<DefenseLineEvaluation | null>(null)
  const [connected, setConnected] = useState(false), [toast, setToast] = useState(''), [bootError, setBootError] = useState(''), [reload, setReload] = useState(0)
  const [hsbcStatus, setHsbcStatus] = useState<HsbcStatus | null>(null), [hsbcStatusUnavailable, setHsbcStatusUnavailable] = useState(false)
  const [tradeTarget, setTradeTarget] = useState<TradeTarget | null>(null)
  const [blockedTradeSymbol, setBlockedTradeSymbol] = useState<string | null>(null)
  const [blockedTradeMessage, setBlockedTradeMessage] = useState('')
  const [checkingBank, setCheckingBank] = useState(false)
  const [hits, setHits] = useState<AlertEvent[]>([]), [defenseHits, setDefenseHits] = useState<DefenseLineEvent[]>([]), [sound, setSound] = useState(false), [switching, setSwitching] = useState(false)
  const toastTimer = useRef(0), lastWs = useRef(0), sourceMode = useRef(settings.data_source)
  const notify = useCallback((text: string) => {
    clearTimeout(toastTimer.current); setToast(text)
    toastTimer.current = window.setTimeout(() => setToast(''), 4300)
  }, [])
  const togglePrivacy = useCallback(() => {
    setPrivacyMode(current => {
      const next = !current
      try { localStorage.setItem('screener_privacy_mode', next ? '1' : '0') } catch { /* 存储不可用时本次切换仍然生效。 */ }
      notify(next ? '已开启防窥模式（Alt+P 退出）' : '已退出防窥模式')
      return next
    })
  }, [notify])
  useEffect(() => () => clearTimeout(toastTimer.current), [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setShowPalette(open => !open)
      } else if (event.altKey && !event.ctrlKey && !event.metaKey && event.key.toLowerCase() === 'p') {
        // Alt+P 老板键：公共场合一键遮盖持仓与 K 线主图。
        event.preventDefault()
        togglePrivacy()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [togglePrivacy])

  useEffect(() => {
    // 仅从白名单慢变缓存预热配置与自选列表，严禁缓存实时报价与持仓。
    const cachedSettings = readSlowCache<Settings>('settings')
    const cachedWatch = readSlowCache<WatchlistItem[]>('watchlist')
    if (cachedSettings) {
      sourceMode.current = cachedSettings.data_source
      setSettings(cachedSettings)
    }
    if (cachedWatch?.length) {
      setItems(cachedWatch)
      setSelected(cachedWatch[0].symbol)
    }
    const controller = new AbortController(), signal = controller.signal
    setBootError('')
    Promise.all([
      api<Settings>('/settings', 'GET', undefined, signal), api<WatchlistItem[]>('/watchlist', 'GET', undefined, signal),
      api<AlertItem[]>('/alerts', 'GET', undefined, signal), api<Plan[]>('/trade-plans', 'GET', undefined, signal),
      api<Position[]>('/positions', 'GET', undefined, signal),
      api<WatchRuleEvent[]>('/watch-rules/events?limit=30', 'GET', undefined, signal).catch(() => []),
      api<WatchRuleItem[]>('/watch-rules', 'GET', undefined, signal).catch(() => []),
    ]).then(([config, watch, alertList, planList, positionList, ruleLogs, ruleList]) => {
      if (signal.aborted) return
      sourceMode.current = config.data_source
      writeSlowCache('settings', config)
      writeSlowCache('watchlist', watch)
      setSettings(config); setItems(watch); setSelected(watch[0]?.symbol ?? 'AAPL'); setAlerts(alertList); setPlans(planList); setPositions(positionList)
      setRuleEvents(prev => mergeRuleEvents(ruleLogs, prev))
      setRuleNames(Object.fromEntries(ruleList.map(r => [r.definition.id, r.definition.name])))
      setLoaded(true)
    }).catch(error => { if (!signal.aborted) setBootError(errorText(error)) })
    return () => controller.abort()
  }, [reload])

  useEffect(() => {
    if (!loaded) return
    const controller = new AbortController(), signal = controller.signal
    let timer = 0
    let checking = false
    async function refreshHsbcStatus() {
      if (checking) return
      checking = true
      window.clearTimeout(timer)
      try {
        const status = await api<HsbcStatus>('/hsbc/status', 'GET', undefined, AbortSignal.any([signal, AbortSignal.timeout(5000)]))
        if (!signal.aborted) { setHsbcStatus(status); setHsbcStatusUnavailable(false) }
      } catch {
        if (!signal.aborted) { setHsbcStatus(null); setHsbcStatusUnavailable(true) }
      } finally {
        checking = false
        if (!signal.aborted) timer = window.setTimeout(refreshHsbcStatus, 60_000)
      }
    }
    void refreshHsbcStatus()
    window.addEventListener('focus', refreshHsbcStatus)
    return () => { controller.abort(); clearTimeout(timer); window.removeEventListener('focus', refreshHsbcStatus) }
  }, [loaded])

  useEffect(() => {
    if (!loaded) return
    let disposed = false, timer = 0, socket: WebSocket | undefined, delay = 1000
    const connect = () => {
      const url = new URL('/ws/hsbc-status', location.href)
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      socket = new WebSocket(url)
      socket.onopen = () => { delay = 1000 }
      socket.onmessage = event => {
        if (disposed) return
        try {
          const status = JSON.parse(event.data) as HsbcStatus
          if (!['connected', 'expired', 'unknown'].includes(status.status)) return
          setHsbcStatus(status); setHsbcStatusUnavailable(false)
        } catch { /* 保留定时读取作为状态推送中断时的兜底。 */ }
      }
      socket.onclose = () => {
        if (disposed) return
        timer = window.setTimeout(connect, delay)
        delay = Math.min(delay * 2, 30_000)
      }
      socket.onerror = () => socket?.close()
    }
    connect()
    return () => { disposed = true; window.clearTimeout(timer); socket?.close() }
  }, [loaded])

  useEffect(() => {
    if (!loaded) return
    let disposed = false, timer = 0, socket: WebSocket | undefined, delay = 700
    function connect() {
      const url = new URL('/ws/quotes', location.href)
      url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      socket = new WebSocket(url)
      socket.onopen = () => { if (!disposed) { delay = 700; setConnected(true) } }
      socket.onmessage = event => {
        if (disposed) return
        const update = JSON.parse(event.data) as QuoteUpdate
        const mode = sourceMode.current
        lastWs.current = Date.now()
        setQuotes(current => mergeQuotes(current, update.quotes, mode))
        if (update.alerts.length) {
          const hitMap = new Map(update.alerts.map(({ alert }) => [alert.id, alert]))
          setAlerts(current => [...hitMap.values(), ...current.filter(alert => !hitMap.has(alert.id))])
          setHits(current => [...update.alerts, ...current].slice(0, 20)); chime('alert')
        }
        if (update.rule_events?.length) {
          const incoming = update.rule_events
          setRuleEvents(current => mergeRuleEvents(incoming, current))
          setRuleAlertHits(current => [...incoming, ...current].slice(0, 20))
          chime('alert')
        }
        if (update.defense_events?.length) {
          setDefenseHits(current => [...(update.defense_events ?? []), ...current].slice(0, 20)); chime('alert')
        }
      }
      socket.onclose = () => {
        if (disposed) return
        setConnected(false); timer = window.setTimeout(connect, delay); delay = Math.min(8000, delay * 2)
      }
    }
    connect()
    return () => { disposed = true; clearTimeout(timer); socket?.close() }
  }, [loaded])

  const watchSymbols = useMemo(() => items.map(item => item.symbol), [items])
  const positionSymbols = useMemo(() => positions.map(item => item.symbol), [positions])
  const watched = watchSymbols.includes(selected)
  const symbols = useMemo(() => Array.from(new Set([selected, ...watchSymbols, ...positionSymbols])), [selected, watchSymbols, positionSymbols])
  const selectedAlerts = useMemo(() => alerts.filter(item => item.symbol === selected), [alerts, selected])
  const selectedPosition = useMemo(() => positions.find(item => item.symbol === selected), [positions, selected])
  const key = candleKey({ symbol: selected, interval })
  const { proxy_url, finnhub_api_key, alpaca_api_key, alpaca_api_secret, data_source, refresh_interval_sec } = settings
  useEffect(() => {
    if (!loaded) return
    const controller = new AbortController(), signal = controller.signal
    let timer = 0
    let requested = false
    setLoadingQuoteSymbol(null)
    async function refresh() {
      const at = Date.now()
      let showLoading = false
      try {
        if (!connected || !watched || at - lastWs.current > Math.max(4500, refresh_interval_sec * 2000)) {
          // 只在此轮首次请求时标记加载，后台轮询继续保留上次报价。
          showLoading = !requested
          requested = true
          if (showLoading) setLoadingQuoteSymbol(selected)
          // 批量接口每次最多 50 个；推送已到达时不覆盖比该请求更新的自选快照。
          const batches = await Promise.all(Array.from({ length: Math.ceil(symbols.length / 50) }, (_, i) =>
            api<Quote[]>(`/quotes?symbols=${encoded(symbols.slice(i * 50, (i + 1) * 50).join(','))}`, 'GET', undefined, signal)))
          if (!signal.aborted && sourceMode.current === data_source) {
            const entries = batches.flat().filter(quote => lastWs.current <= at || (!watched && quote.symbol === selected))
            setQuotes(current => mergeQuotes(current, entries, data_source))
          }
        }
      } catch { /* WebSocket 重连与 REST 轮询各自恢复。 */ }
      finally {
        if (!signal.aborted) {
          if (showLoading) setLoadingQuoteSymbol(null)
          timer = window.setTimeout(refresh, refresh_interval_sec * 1000)
        }
      }
    }
    void refresh()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [loaded, connected, selected, watched, symbols, proxy_url, finnhub_api_key, alpaca_api_key, alpaca_api_secret, data_source, refresh_interval_sec])

  useEffect(() => {
    if (!loaded) return
    const controller = new AbortController(), signalAbort = controller.signal
    let timer = 0
    setChartError(undefined)
    async function refresh() {
      try {
        const higherTf = interval === '1d' ? '' : '&higher_tf=1d'
        const [next, signal, defense] = await Promise.all([
          api<CandleSeries>(`/candles/${encoded(selected)}?interval=${interval}`, 'GET', undefined, signalAbort),
          api<CrossPrediction>(`/signals/${encoded(selected)}?interval=${interval}${higherTf}`, 'GET', undefined, signalAbort).catch(() => null),
          api<DefenseLineEvaluation>(`/defense-lines/${encoded(selected)}?interval=${interval}`, 'GET', undefined, signalAbort).catch(() => null),
        ])
        if (!signalAbort.aborted && sourceMode.current === data_source && candleKey(next) === key) {
          setCandleCache(current => mergeCandles(current, next, data_source))
          setPrediction(signal)
          setDefenseEval(defense)
          setChartError(undefined)
        }
      } catch (error) { if (!signalAbort.aborted) setChartError({ key, message: errorText(error) }) }
      finally { if (!signalAbort.aborted) timer = window.setTimeout(refresh, Math.max(5, refresh_interval_sec) * 1000) }
    }
    void refresh()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [loaded, selected, interval, key, proxy_url, finnhub_api_key, alpaca_api_key, alpaca_api_secret, data_source, refresh_interval_sec])

  useEffect(() => {
    if (!loaded) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void api('/view-state', 'PUT', { symbol: selected, interval, indicators }, controller.signal).catch(() => undefined)
    }, 150)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [loaded, selected, interval, indicators])

  // 当用户在右侧汇丰网页点击油猴脚本同步持仓后，切回本窗口或定时轮询时自动拉取最新持仓与自选。
  const refreshPositions = useCallback(async () => {
    try {
      const [nextPositions, nextWatch] = await Promise.all([
        api<Position[]>('/positions'),
        api<WatchlistItem[]>('/watchlist'),
      ])
      setPositions(nextPositions)
      setItems(nextWatch)
    } catch { /* 静默等待下一次刷新 */ }
  }, [])
  useEffect(() => {
    if (!loaded) return
    const onFocus = () => { void refreshPositions() }
    window.addEventListener('focus', onFocus)
    const timer = window.setInterval(() => { void refreshPositions() }, 15_000)
    return () => { window.removeEventListener('focus', onFocus); clearInterval(timer) }
  }, [loaded, refreshPositions])
  const handlePositionsChange = useCallback((next: Position[], message?: string) => {
    setPositions(next)
    void api<WatchlistItem[]>('/watchlist').then(setItems).catch(() => undefined)
    if (message) notify(message)
  }, [notify])

  const saveSettings = useCallback(async (next: Settings) => {
    const saved = await api<Settings>('/settings', 'PUT', next)
    const oldMode = sourceMode.current
    sourceMode.current = saved.data_source
    if (saved.proxy_url !== proxy_url || saved.finnhub_api_key !== finnhub_api_key || saved.alpaca_api_key !== alpaca_api_key || saved.alpaca_api_secret !== alpaca_api_secret || saved.data_source !== oldMode) lastWs.current = 0
    // Only an explicit switch into or out of demo mode clears the visible feed.
    if ((oldMode === 'mock') !== (saved.data_source === 'mock')) {
      setQuotes({}); setCandleCache({})
    }
    setSettings(saved); writeSlowCache('settings', saved); notify('设置已保存')
  }, [proxy_url, finnhub_api_key, alpaca_api_key, alpaca_api_secret, notify])
  async function toggleColors() {
    setSwitching(true)
    try { await saveSettings({ ...settings, color_scheme: settings.color_scheme === 'us' ? 'cn' : 'us' }) }
    catch (error) { notify(errorText(error)) }
    finally { setSwitching(false) }
  }
  const addSymbol = useCallback(async (symbol: string) => {
    try {
      const item = await api<WatchlistItem>('/watchlist', 'POST', { symbol })
      setItems(current => {
        const next = current.some(row => row.symbol === item.symbol) ? current : [...current, item]
        writeSlowCache('watchlist', next)
        return next
      })
      setSelected(item.symbol)
      return true
    } catch (error) { notify(errorText(error)); return false }
  }, [notify])
  const removeSymbol = useCallback(async (symbol: string) => {
    try {
      await api(`/watchlist/${encoded(symbol)}`, 'DELETE')
      setItems(current => {
        const next = current.filter(item => item.symbol !== symbol)
        writeSlowCache('watchlist', next)
        return next
      })
    }
    catch (error) { notify(errorText(error)) }
  }, [notify])
  const addAlert = useCallback(async (draft: AlertDraft) => {
    try {
      const item = await api<AlertItem>('/alerts', 'POST', draft)
      setAlerts(current => [{ ...item, triggered: item.triggered || current.some(alert => alert.id === item.id && alert.triggered) }, ...current.filter(alert => alert.id !== item.id)])
      return true
    } catch (error) { notify(errorText(error)); return false }
  }, [notify])
  const changeAlert = useCallback(async (id: number, reset: boolean) => {
    try {
      if (reset) {
        const item = await api<AlertItem>(`/alerts/${id}/reset`, 'POST')
        setAlerts(current => current.map(alert => alert.id === id ? item : alert))
      } else {
        await api(`/alerts/${id}`, 'DELETE'); setAlerts(current => current.filter(alert => alert.id !== id))
      }
    } catch (error) { notify(errorText(error)) }
  }, [notify])
  const removePlan = useCallback(async (id: number) => {
    try { await api(`/trade-plans/${id}`, 'DELETE'); setPlans(current => current.filter(plan => plan.id !== id)) }
    catch (error) { notify(errorText(error)) }
  }, [notify])

  const resetAlert = useCallback((id: number) => void changeAlert(id, true), [changeAlert])
  const removeAlert = useCallback((id: number) => void changeAlert(id, false), [changeAlert])
  const closeSettings = useCallback(() => setShowSettings(false), [])
  const quote = quotes[selected]
  const { source } = quote ?? {}
  const latest = hits[0]
  const latestDefense = defenseHits[0]
  const latestRuleAlert = ruleAlertHits[0]
  const unreadNotifCount = hits.length + defenseHits.length
  useEffect(() => {
    if (activePage === 'rules' && ruleAlertHits.length > 0) setRuleAlertHits([])
  }, [activePage, ruleAlertHits.length])
  const jumpToSymbol = useCallback((sym: string) => {
    setSelected(sym)
    setActiveOverlay(current => current && current.symbol !== sym ? null : current)
    setActivePage('terminal')
  }, [])
  const refreshRuleEvents = useCallback(async () => {
    setRefreshingRuleEvents(true)
    try {
      const [logs, list] = await Promise.all([
        api<WatchRuleEvent[]>('/watch-rules/events?limit=30'),
        api<WatchRuleItem[]>('/watch-rules'),
      ])
      setRuleEvents(prev => mergeRuleEvents(logs, prev))
      setRuleNames(Object.fromEntries(list.map(r => [r.definition.id, r.definition.name])))
    } catch (error) {
      notify(`刷新规则提示失败：${errorText(error)}`)
    } finally {
      setRefreshingRuleEvents(false)
    }
  }, [notify])
  const clearRuleUnread = useCallback(() => setRuleAlertHits([]), [])
  const openRulesPage = useCallback(() => setActivePage('rules'), [])
  const openStrategyPage = useCallback(() => setActivePage('strategy'), [])
  const openTrade = useCallback(async (sym: string) => {
    const clean = sym.trim().toUpperCase()
    const pos = positions.find(p => p.symbol === clean)
    const hasPosition = Boolean(pos && pos.shares > 0)
    setCheckingBank(true)
    try {
      await requireHsbcConnection()
      setBlockedTradeSymbol(null)
      setTradeTarget({
        symbol: clean,
        availableShares: pos?.available_shares ?? 0,
        hasPosition,
        hintPrice: quotes[clean]?.price ?? null,
      })
    } catch (error) {
      setBlockedTradeMessage(errorText(error))
      setBlockedTradeSymbol(clean)
    } finally {
      setCheckingBank(false)
    }
  }, [positions, quotes])
  const heldSymbols = useMemo(
    () => new Set(positions.filter(p => p.shares > 0).map(p => p.symbol)),
    [positions],
  )
  const handleOpenTrade = useCallback((sym: string) => { void openTrade(sym) }, [openTrade])
  const inspectRuleHit = useCallback((hit: WatchRuleHit) => {
    setSelected(hit.symbol)
    setInterval(hit.interval)
    setActiveOverlay(hitToOverlay(hit))
    setActivePage('terminal')
  }, [])
  return <div className="min-h-screen" data-scheme={settings.color_scheme} data-desktop-theme={desktop ? desktopTheme : undefined} data-privacy={privacyMode ? 'on' : undefined}>
    <header className="terminal-header">
      <div className="flex items-center gap-3">
        <GlassNavPill
          active={activePage}
          onChange={setActivePage}
          badgeCount={unreadNotifCount}
          ruleBadgeCount={ruleAlertHits.length}
          onReservedClick={notify}
        />
        <div className="flex items-center gap-2">
          <img className="terminal-mark" src="/app-logo.png" width={32} height={32} alt="" />
          <h1 className="text-sm font-semibold tracking-wide text-slate-100">美股看盘</h1>
        </div>
      </div>
      <div className="terminal-status"><SourceBadge source={source} /><span className="connection-status" title="WebSocket 连接状态"><i className={`h-1.5 w-1.5 rounded-full ${connected ? 'bg-[#30d158] shadow-[0_0_8px_rgba(48,209,88,0.7)]' : 'bg-slate-500'}`} />{connected ? '推送已连接' : '推送未连接'}</span><HsbcConnectionStatus status={hsbcStatus} unavailable={hsbcStatusUnavailable} /></div>
      <div className="terminal-actions">
        <button className="button" type="button" onClick={() => setShowPalette(true)} title="打开快捷指令面板 (⌘K / Ctrl+K)" aria-label="打开快捷指令面板"><Command size={14} /> ⌘K</button>
        <button
          className={`button ${privacyMode ? 'privacy-toggle-active' : ''}`}
          type="button"
          aria-pressed={privacyMode}
          onClick={togglePrivacy}
          title="防窥模式：隐藏持仓并用磨砂玻璃遮盖 K 线主图 (Alt+P)"
        >
          {privacyMode ? <EyeOff size={14} /> : <Eye size={14} />}
          {privacyMode ? '防窥中' : '防窥'}
        </button>
        {desktop && <button className="button desktop-theme-toggle" onClick={toggleTheme} aria-label={desktopTheme === 'dark' ? '切换浅色主题' : '切换深色主题'}>{desktopTheme === 'dark' ? <Sun size={14} /> : <Moon size={14} />}{desktopTheme === 'dark' ? '浅色' : '深色'}</button>}
        <button className="button" aria-pressed={sound} onClick={async () => {
          try { await enableAudio(); setSound(true); chime('timer'); notify('提示音已启用') }
          catch { notify('浏览器未允许播放提示音') }
        }}><AudioLines size={14} /> {sound ? '提示音已启用' : '启用提示音'}</button>
        <button className="button" disabled={!loaded || switching} onClick={() => void toggleColors()}>{settings.color_scheme === 'us' ? '美股 · 绿涨红跌' : 'A 股 · 红涨绿跌'}</button>
        <button className="hsbc" title={desktop ? "在 Chrome 打开汇丰网银" : "右半屏打开汇丰网银"} onClick={() => openHsbc(notify)}><ExternalLink size={14} /> 汇丰网银</button>
        <button className="button" disabled={!loaded || switching} onClick={() => setShowSettings(true)}><Settings2 size={15} /> 设置</button>
        <a className="button" href="?motion#spotlight" aria-label="动效演示" title="动效演示"><WandSparkles size={15} /></a>
      </div>
    </header>
    {latest && <div role="alert" className="apple-alert-banner">
      <span className="terminal-alert-entry flex min-w-0 flex-1 items-center gap-2.5" key={`${latest.alert.id}-${latest.quote.updated_at}`}>
        <BellRing size={17} className="shrink-0 text-amber-300" />
        <span className="break-words min-w-0">{latest.quote.symbol} 预警触发：最新 ${fmt(latest.quote.price)} {latest.alert.condition === 'above' ? '≥' : '≤'} ${fmt(latest.alert.target_price, 4)} · {sourceNames[latest.quote.source]}{latest.alert.note && ` · ${latest.alert.note}`}{hits.length > 1 && `（另有 ${hits.length - 1} 条）`}</span>
      </span>
      <button className="icon" onClick={() => setHits(current => current.slice(1))} aria-label="关闭当前预警横幅"><X size={17} /></button>
    </div>}
    {!latest && latestDefense && <div role="alert" className="apple-alert-banner">
      <span className="terminal-alert-entry flex min-w-0 flex-1 items-center gap-2.5" key={`${latestDefense.evaluation.symbol}-${latestDefense.triggered_at}`}>
        <BellRing size={17} className="shrink-0 text-sky-300" />
        <span className="break-words min-w-0">{latestDefense.evaluation.symbol} 知行双线提醒：{latestDefense.evaluation.reasons[0] ?? latestDefense.event_type}{defenseHits.length > 1 && `（另有 ${defenseHits.length - 1} 条）`}</span>
      </span>
      <button className="icon" onClick={() => setDefenseHits(current => current.slice(1))} aria-label="关闭当前防线提醒横幅"><X size={17} /></button>
    </div>}
    {latestRuleAlert && <div role="alert" className="apple-alert-banner">
      <BellRing size={17} className="shrink-0 text-[#beb3ff]" />
      <button type="button" className="button" onClick={() => jumpToSymbol(latestRuleAlert.hit.symbol)}>{latestRuleAlert.hit.symbol}</button>
      <span className="min-w-0 flex-1 break-words">
        {latestRuleAlert.hit.title} · {latestRuleAlert.hit.interval} · 仅观察
        {latestRuleAlert.hit.risk_valid === false ? ' · 参考风险超界' : ''}
        {ruleAlertHits.length > 1 ? `（另有 ${ruleAlertHits.length - 1} 条）` : ''}
      </span>
      {latestRuleAlert.hit.source !== 'local' && (
        <button
          type="button"
          className="button"
          onClick={() => {
            inspectRuleHit(latestRuleAlert.hit)
            setRuleAlertHits(current => current.slice(1))
          }}
        >
          图上查看
        </button>
      )}
      <button type="button" className="button" onClick={() => { setActivePage('rules'); setRuleAlertHits([]) }}>规则详情</button>
      <button type="button" className="icon" aria-label="关闭当前规则提示" onClick={() => setRuleAlertHits(current => current.slice(1))}><X size={17} /></button>
    </div>}
    {!loaded ? <div className="p-6 text-sm text-slate-300">{bootError ? <><p role="alert">无法连接本地服务：{bootError}</p><button className="button mt-3" onClick={() => setReload(current => current + 1)}>重试</button></> : '正在连接本地看盘服务…'}</div> :
      activePage === 'notifications' ? (
        <Suspense fallback={<PageFallback />}>
          <NotificationsPage
            alerts={alerts}
            addAlert={addAlert}
            resetAlert={resetAlert}
            removeAlert={removeAlert}
            onSelectSymbol={jumpToSymbol}
            onOpenConfirmation={() => setShowConfirmation(true)}
            notify={notify}
          />
        </Suspense>
      ) : activePage === 'scanner' ? (
        <Suspense fallback={<PageFallback />}>
          <ScannerPage
            watchSymbols={watchSymbols}
            positionSymbols={positionSymbols}
            quotes={quotes}
            onSelectSymbol={jumpToSymbol}
            onInspectHit={inspectRuleHit}
            notify={notify}
          />
        </Suspense>
      ) : activePage === 'rules' ? (
        <Suspense fallback={<PageFallback />}>
          <RulesPage events={ruleEvents} onSelect={jumpToSymbol} onInspect={inspectRuleHit} />
        </Suspense>
      ) : activePage === 'strategy' ? (
        <Suspense fallback={<PageFallback />}>
          <StrategyPage notify={notify} />
        </Suspense>
      ) : activePage === 'review' ? (
        <Suspense fallback={<PageFallback />}>
          <ReviewPage theme={desktop ? desktopTheme : 'dark'} notify={notify} />
        </Suspense>
      ) : activePage === 'rule-replay' ? (
        <Suspense fallback={<PageFallback />}>
          <RuleReplayPage theme={desktop ? desktopTheme : 'dark'} colorScheme={settings.color_scheme} notify={notify} />
        </Suspense>
      ) : (
        <main className="workspace mx-auto grid max-w-[1920px] gap-4 p-4">
          <div className="sidebar min-w-0">
            <Watchlist items={items} selected={selected} quotes={quotes} select={setSelected} add={addSymbol} remove={removeSymbol} onTrade={handleOpenTrade} heldSymbols={heldSymbols} />
            <PendingOrdersCard privacyMode={privacyMode} />
            <div className="sidebar-alerts"><AlertsPanel key={selected} symbol={selected} alerts={selectedAlerts} add={addAlert} reset={resetAlert} remove={removeAlert} /></div>
          </div>
          <div className="market min-w-0">
            <MarketVerdictBar
              symbol={selected}
              ruleEvents={ruleEvents}
              ruleNames={ruleNames}
              prediction={prediction}
              defenseEval={defenseEval}
              onOpenStrategy={openStrategyPage}
              onOpenRules={openRulesPage}
              onInspectHit={inspectRuleHit}
            />
            <Snapshot quote={quote} loading={loadingQuoteSymbol === selected} symbol={selected} timeZone={settings.time_zone} prediction={prediction} onTrade={handleOpenTrade} hasPosition={heldSymbols.has(selected)} />
            <StockChart series={candleCache[key] ?? null} interval={interval} setInterval={setInterval} scheme={settings.color_scheme} theme={desktop ? desktopTheme : undefined} timeZone={settings.time_zone} triggerPrice={prediction && (prediction.signal_type === 'PRE_GOLDEN_CROSS' || prediction.signal_type === 'PRE_DEATH_CROSS') ? prediction.trigger_price : null} costPrice={!privacyMode && selectedPosition && selectedPosition.shares > 0 ? selectedPosition.avg_cost : null} defenseEval={defenseEval} overlay={activeOverlay} onClearOverlay={() => setActiveOverlay(null)} onIndicatorsChange={setIndicators} privacyMode={privacyMode} onTogglePrivacy={togglePrivacy} syncStore={chartSync} error={chartError?.key === key ? chartError.message : ''} />
            <IndicatorCardsPanel series={candleCache[key] ?? null} interval={interval} scheme={settings.color_scheme} theme={desktop ? desktopTheme : undefined} timeZone={settings.time_zone} syncStore={chartSync} privacyMode={privacyMode} />
            <RuleAlertsPanel
              events={ruleEvents}
              ruleNames={ruleNames}
              selectedSymbol={selected}
              timeZone={settings.time_zone}
              unreadCount={ruleAlertHits.length}
              refreshing={refreshingRuleEvents}
              onRefresh={() => void refreshRuleEvents()}
              onSelectSymbol={jumpToSymbol}
              onInspectHit={inspectRuleHit}
              onOpenRules={openRulesPage}
              onClearUnread={clearRuleUnread}
            />
            <ConnorsExitAlertPanel
              selectedSymbol={selected}
              privacyMode={privacyMode}
              ruleEvents={ruleEvents}
              onSelectSymbol={jumpToSymbol}
              onInspectHit={inspectRuleHit}
              onOpenRules={openRulesPage}
            />
            <OrdersPanel privacyMode={privacyMode} />
          </div>
          <TradingWorkspace symbol={selected} quotes={quotes} positions={positions} selectSymbol={setSelected} onPositionsChange={handlePositionsChange} onRefreshPositions={refreshPositions} plans={plans} notify={notify} remove={removePlan} onTrade={handleOpenTrade} checkingBank={checkingBank} privacyMode={privacyMode} onTogglePrivacy={togglePrivacy} />
        </main>
      )}
    {tradeTarget && <TradePreviewModal target={tradeTarget} close={() => setTradeTarget(null)} openBank={() => openHsbc(notify)} />}
    {blockedTradeSymbol && (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" role="dialog" aria-modal="true" aria-label="汇丰未连接提示">
        <div className="panel w-full max-w-md space-y-4 p-5">
          <div className="flex items-center justify-between">
            <strong>暂时无法发起 {blockedTradeSymbol} 下单预览</strong>
            <button type="button" className="icon" aria-label="关闭连接提示" onClick={() => setBlockedTradeSymbol(null)}><X size={16} /></button>
          </div>
          <p role="alert" className="text-sm text-amber-200">{blockedTradeMessage}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="button" onClick={() => openHsbc(notify)}>打开汇丰登录</button>
            <button type="button" className="primary" disabled={checkingBank} onClick={() => void openTrade(blockedTradeSymbol)}>
              {checkingBank ? '检查中…' : '重新检查连接'}
            </button>
          </div>
        </div>
      </div>
    )}
    {showSettings && <SettingsModal settings={settings} close={closeSettings} save={saveSettings} />}
    {showConfirmation && <ConfirmationDialog close={() => setShowConfirmation(false)} />}
    <CommandPalette
      open={showPalette}
      symbols={symbols}
      desktop={desktop}
      desktopTheme={desktopTheme}
      colorScheme={settings.color_scheme}
      privacyMode={privacyMode}
      onClose={() => setShowPalette(false)}
      onNavigate={setActivePage}
      onSelectSymbol={jumpToSymbol}
      onToggleTheme={toggleTheme}
      onTogglePrivacy={togglePrivacy}
      onToggleColorScheme={() => void toggleColors()}
      onOpenSettings={() => setShowSettings(true)}
    />
    {toast && <div role="status" className="apple-toast">{toast}</div>}
  </div>
}
