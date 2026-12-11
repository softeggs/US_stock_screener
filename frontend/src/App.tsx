import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { AudioLines, BellRing, ExternalLink, Settings2, TrendingUp, X } from 'lucide-react'
import { api, errorText, fmt, sourceNames, type AlertDraft, type AlertEvent, type AlertItem, type CandleSeries, type CrossPrediction, type Interval, type Plan, type PlanDraft, type Position, type Quote, type QuoteUpdate, type Settings, type WatchlistItem, type HsbcStatus } from './api'
import { AlertsPanel, Snapshot, SourceBadge, Watchlist } from './components/MarketPanels'
import SettingsModal from './components/SettingsModal'
import StockChart from './components/StockChart'
import TradingWorkspace, { openHsbc } from './components/TradingWorkspace'
import HsbcConnectionStatus from './components/HsbcConnectionStatus'
import OrdersPanel from './components/OrdersPanel'
import { chime, enableAudio } from './utils/audio'
import { candleKey, mergeCandles, mergeQuotes } from './utils/marketUpdates'

const initialSettings: Settings = { proxy_url: 'http://127.0.0.1:7890', finnhub_api_key: '', alpaca_api_key: '', alpaca_api_secret: '', data_source: 'auto', refresh_interval_sec: 3, color_scheme: 'us', time_zone: 'et', hsbc_commission_min: 18, hsbc_trade25_enabled: false, hsbc_trade25_remaining_usd: 32000 }
const encoded = encodeURIComponent

export default function App() {
  const [settings, setSettings] = useState(initialSettings), [loaded, setLoaded] = useState(false), [showSettings, setShowSettings] = useState(false)
  const [items, setItems] = useState<WatchlistItem[]>([]), [alerts, setAlerts] = useState<AlertItem[]>([]), [plans, setPlans] = useState<Plan[]>([])
  const [positions, setPositions] = useState<Position[]>([])
  const [quotes, setQuotes] = useState<Record<string, Quote>>({}), [selected, setSelected] = useState('AAPL')
  const [interval, setInterval] = useState<Interval>('5m')
  const [indicators, setIndicators] = useState<string[]>(['MA5', 'MA20', '成交量', 'MACD'])
  const [candleCache, setCandleCache] = useState<Record<string, CandleSeries>>({}), [chartError, setChartError] = useState<{ key: string; message: string }>()
  const [prediction, setPrediction] = useState<CrossPrediction | null>(null)
  const [connected, setConnected] = useState(false), [toast, setToast] = useState(''), [bootError, setBootError] = useState(''), [reload, setReload] = useState(0)
  const [hsbcStatus, setHsbcStatus] = useState<HsbcStatus | null>(null), [hsbcStatusUnavailable, setHsbcStatusUnavailable] = useState(false)
  const [hits, setHits] = useState<AlertEvent[]>([]), [sound, setSound] = useState(false), [switching, setSwitching] = useState(false)
  const toastTimer = useRef(0), lastWs = useRef(0), sourceMode = useRef(settings.data_source)
  const notify = useCallback((text: string) => {
    clearTimeout(toastTimer.current); setToast(text)
    toastTimer.current = window.setTimeout(() => setToast(''), 4300)
  }, [])
  useEffect(() => () => clearTimeout(toastTimer.current), [])

  useEffect(() => {
    const controller = new AbortController(), signal = controller.signal
    setBootError('')
    Promise.all([
      api<Settings>('/settings', 'GET', undefined, signal), api<WatchlistItem[]>('/watchlist', 'GET', undefined, signal),
      api<AlertItem[]>('/alerts', 'GET', undefined, signal), api<Plan[]>('/trade-plans', 'GET', undefined, signal),
      api<Position[]>('/positions', 'GET', undefined, signal),
    ]).then(([config, watch, alertList, planList, positionList]) => {
      if (signal.aborted) return
      sourceMode.current = config.data_source
      setSettings(config); setItems(watch); setSelected(watch[0]?.symbol ?? 'AAPL'); setAlerts(alertList); setPlans(planList); setPositions(positionList); setLoaded(true)
    }).catch(error => { if (!signal.aborted) setBootError(errorText(error)) })
    return () => controller.abort()
  }, [reload])

  useEffect(() => {
    if (!loaded) return
    const controller = new AbortController(), signal = controller.signal
    let timer = 0
    async function refreshHsbcStatus() {
      try {
        const status = await api<HsbcStatus>('/hsbc/status', 'GET', undefined, signal)
        if (!signal.aborted) { setHsbcStatus(status); setHsbcStatusUnavailable(false) }
      } catch {
        if (!signal.aborted) { setHsbcStatus(null); setHsbcStatusUnavailable(true) }
      } finally {
        if (!signal.aborted) timer = window.setTimeout(refreshHsbcStatus, 15_000)
      }
    }
    void refreshHsbcStatus()
    return () => { controller.abort(); clearTimeout(timer) }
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
    async function refresh() {
      const at = Date.now()
      try {
        if (!connected || !watched || at - lastWs.current > Math.max(4500, refresh_interval_sec * 2000)) {
          // 批量接口每次最多 50 个；推送已到达时不覆盖比该请求更新的自选快照。
          const batches = await Promise.all(Array.from({ length: Math.ceil(symbols.length / 50) }, (_, i) =>
            api<Quote[]>(`/quotes?symbols=${encoded(symbols.slice(i * 50, (i + 1) * 50).join(','))}`, 'GET', undefined, signal)))
          if (!signal.aborted && sourceMode.current === data_source) {
            const entries = batches.flat().filter(quote => lastWs.current <= at || (!watched && quote.symbol === selected))
            setQuotes(current => mergeQuotes(current, entries, data_source))
          }
        }
      } catch { /* WebSocket 重连与 REST 轮询各自恢复。 */ }
      finally { if (!signal.aborted) timer = window.setTimeout(refresh, refresh_interval_sec * 1000) }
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
        const [next, signal] = await Promise.all([
          api<CandleSeries>(`/candles/${encoded(selected)}?interval=${interval}`, 'GET', undefined, signalAbort),
          api<CrossPrediction>(`/signals/${encoded(selected)}?interval=${interval}${higherTf}`, 'GET', undefined, signalAbort).catch(() => null),
        ])
        if (!signalAbort.aborted && sourceMode.current === data_source && candleKey(next) === key) {
          setCandleCache(current => mergeCandles(current, next, data_source))
          setPrediction(signal)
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
    setSettings(saved); notify('设置已保存')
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
      setItems(current => current.some(row => row.symbol === item.symbol) ? current : [...current, item]); setSelected(item.symbol)
      return true
    } catch (error) { notify(errorText(error)); return false }
  }, [notify])
  const removeSymbol = useCallback(async (symbol: string) => {
    try { await api(`/watchlist/${encoded(symbol)}`, 'DELETE'); setItems(current => current.filter(item => item.symbol !== symbol)) }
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
  const savePlan = useCallback(async (draft: PlanDraft) => {
    try {
      const plan = await api<Plan>('/trade-plans', 'POST', draft)
      setPlans(current => [plan, ...current]); notify('交易计划已保存')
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
  const { price, source, bid, ask } = quote ?? {}
  const tradingQuote = useMemo(() => source && price != null ? { source, price, bid, ask } : undefined, [source, price, bid, ask])
  const latest = hits[0]
  return <div className="min-h-screen" data-scheme={settings.color_scheme}>
    <header className="terminal-header">
      <div className="flex items-center gap-2.5"><div className="terminal-mark"><TrendingUp size={19} /></div><div><h1 className="text-sm font-semibold tracking-wide text-slate-100">美股看盘 · 汇丰香港</h1><p className="text-[10px] tracking-wider text-slate-400">双工作区 A / B · US MARKET TERMINAL</p></div></div>
      <div className="flex items-center gap-2"><SourceBadge source={source} /><span className="connection-status" title="WebSocket 连接状态"><i className={`h-1.5 w-1.5 rounded-full ${connected ? 'bg-[#30d158] shadow-[0_0_8px_rgba(48,209,88,0.7)]' : 'bg-slate-500'}`} />{connected ? '推送已连接' : '推送未连接'}</span><HsbcConnectionStatus status={hsbcStatus} unavailable={hsbcStatusUnavailable} /></div>
      <div className="ml-auto flex flex-wrap gap-2">
        <button className="button" aria-pressed={sound} onClick={async () => {
          try { await enableAudio(); setSound(true); chime('timer'); notify('提示音已启用') }
          catch { notify('浏览器未允许播放提示音') }
        }}><AudioLines size={14} /> {sound ? '提示音已启用' : '启用提示音'}</button>
        <button className="button" disabled={!loaded || switching} onClick={() => void toggleColors()}>{settings.color_scheme === 'us' ? '美股 · 绿涨红跌' : 'A 股 · 红涨绿跌'}</button>
        <button className="hsbc" onClick={() => openHsbc(notify)}><ExternalLink size={15} /> 右半屏打开汇丰网银</button>
        <button className="button" disabled={!loaded || switching} onClick={() => setShowSettings(true)}><Settings2 size={15} /> 设置</button>
      </div>
    </header>
    {latest && <div role="alert" className="apple-alert-banner"><BellRing size={17} className="shrink-0 text-amber-300" /> <span className="flex-1">{latest.quote.symbol} 预警触发：最新 ${fmt(latest.quote.price)} {latest.alert.condition === 'above' ? '≥' : '≤'} ${fmt(latest.alert.target_price, 4)} · {sourceNames[latest.quote.source]}{latest.alert.note && ` · ${latest.alert.note}`}{hits.length > 1 && `（另有 ${hits.length - 1} 条）`}</span><button className="icon" onClick={() => setHits(current => current.slice(1))} aria-label="关闭当前预警横幅"><X size={17} /></button></div>}
    {!loaded ? <div className="p-6 text-sm text-slate-300">{bootError ? <><p role="alert">无法连接本地服务：{bootError}</p><button className="button mt-3" onClick={() => setReload(current => current + 1)}>重试</button></> : '正在连接本地看盘服务…'}</div> :
      <main className="workspace mx-auto grid max-w-[1920px] gap-4 p-4">
        <Watchlist items={items} selected={selected} quotes={quotes} select={setSelected} add={addSymbol} remove={removeSymbol} />
        <div className="market min-w-0 space-y-4">
          <Snapshot quote={quote} symbol={selected} timeZone={settings.time_zone} prediction={prediction} />
          <StockChart series={candleCache[key] ?? null} interval={interval} setInterval={setInterval} scheme={settings.color_scheme} timeZone={settings.time_zone} triggerPrice={prediction && (prediction.signal_type === 'PRE_GOLDEN_CROSS' || prediction.signal_type === 'PRE_DEATH_CROSS') ? prediction.trigger_price : null} costPrice={selectedPosition?.avg_cost ?? null} onIndicatorsChange={setIndicators} error={chartError?.key === key ? chartError.message : ''} />
          <AlertsPanel key={selected} symbol={selected} alerts={selectedAlerts} add={addAlert} reset={resetAlert} remove={removeAlert} />
        </div>
        <TradingWorkspace symbol={selected} quote={tradingQuote} quotes={quotes} positions={positions} selectSymbol={setSelected} onPositionsChange={handlePositionsChange} onRefreshPositions={refreshPositions} commission={settings.hsbc_commission_min} trade25Enabled={settings.hsbc_trade25_enabled} trade25RemainingUsd={settings.hsbc_trade25_remaining_usd} plans={plans} notify={notify} save={savePlan} remove={removePlan} />
      </main>}
    {loaded && <div className="mx-auto max-w-[1920px] px-4 pb-5"><OrdersPanel /></div>}
    {showSettings && <SettingsModal settings={settings} close={closeSettings} save={saveSettings} />}
    {toast && <div role="status" className="apple-toast">{toast}</div>}
  </div>
}
