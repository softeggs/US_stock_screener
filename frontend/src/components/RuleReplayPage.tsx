import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  ColorType,
  LineStyle,
  createChart,
  type IPriceLine,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Pause,
  Play,
  RefreshCw,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
} from 'lucide-react'
import {
  api,
  errorText,
  fmt,
  type ReplayOffensiveRuleId,
  type ReplayPoolPreset,
  type ReplayTimelineEvent,
  type ReplayTrade,
  type RuleReplayKlineResult,
  type RuleReplayMeta,
  type RuleReplayResult,
  type Settings,
} from '../api'

type ColorScheme = Settings['color_scheme']

function toNyDay(ts: number): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date(ts * 1000))
}

function dedupSortPoints<T extends { time: number }>(items: T[]): T[] {
  const m = new Map<number, T>()
  for (const item of items) m.set(item.time, item)
  return Array.from(m.values()).sort((a, b) => a.time - b.time)
}

function pnlTone(val: number | null | undefined, scheme: ColorScheme): string {
  if (val == null || val === 0) return 'text-slate-400'
  if (scheme === 'us') return val > 0 ? 'text-emerald-400' : 'text-rose-400'
  return val > 0 ? 'text-rose-400' : 'text-emerald-400'
}

export default memo(function RuleReplayPage({
  theme = 'dark',
  colorScheme = 'us',
  notify,
}: {
  theme?: 'dark' | 'light'
  colorScheme?: ColorScheme
  notify: (text: string) => void
}) {
  const [meta, setMeta] = useState<RuleReplayMeta | null>(null)
  const [pool, setPool] = useState<ReplayPoolPreset>('core13')
  const [customSymbols, setCustomSymbols] = useState('NVDA, TSM, MU, META, GOOGL, MSFT, AMD')
  const [startDate, setStartDate] = useState('2024-12-18')
  const [endDate, setEndDate] = useState('2026-12-17')
  const [feeBps, setFeeBps] = useState(20)
  const [enabledRules, setEnabledRules] = useState<ReplayOffensiveRuleId[]>(['boll_rsi_resonance', 'platform_breakout'])
  const [includeDefense, setIncludeDefense] = useState(true)
  const [includeEvent, setIncludeEvent] = useState(true)
  const [specExpanded, setSpecExpanded] = useState(true)

  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<RuleReplayResult | null>(null)

  const [activeSymbol, setActiveSymbol] = useState<string>('NVDA')
  const [klineInterval, setKlineInterval] = useState<'1h' | '1d'>('1h')
  const [klineData, setKlineData] = useState<RuleReplayKlineResult | null>(null)
  const [klineLoading, setKlineLoading] = useState(false)

  // 回放时间轴状态：cursorIdx 对应当前标的事件列表下标（-1 表示全部展开到 Now）
  const [cursorIdx, setCursorIdx] = useState<number>(-1)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState<1 | 2 | 4>(1)
  const [selectedTradeId, setSelectedTradeId] = useState<string | null>(null)
  const [tradeFilter, setTradeFilter] = useState<'all' | 'win' | 'loss' | 'boll_rsi_resonance' | 'platform_breakout'>('all')

  const equityRef = useRef<HTMLDivElement>(null)
  const klineRef = useRef<HTMLDivElement>(null)
  const autoRanRef = useRef(false)

  const runReplay = useCallback(async (override?: Partial<{
    pool: ReplayPoolPreset
    startDate: string
    endDate: string
    feeBps: number
    enabledRules: ReplayOffensiveRuleId[]
    includeDefense: boolean
    includeEvent: boolean
  }>) => {
    const usePool = override?.pool ?? pool
    const useStart = override?.startDate ?? startDate
    const useEnd = override?.endDate ?? endDate
    const useFee = override?.feeBps ?? feeBps
    const useRules = override?.enabledRules ?? enabledRules
    const useDef = override?.includeDefense ?? includeDefense
    const useEv = override?.includeEvent ?? includeEvent

    if (!useRules.length) {
      notify('请至少启用一条进攻规则')
      return
    }
    setLoading(true)
    setPlaying(false)
    try {
      const syms = usePool === 'custom'
        ? customSymbols.toUpperCase().split(/[\s,，]+/).filter(Boolean)
        : undefined
      const data = await api<RuleReplayResult>('/rule-replay/run', 'POST', {
        pool: usePool,
        symbols: syms,
        start_date: useStart,
        end_date: useEnd,
        fee_bps: useFee,
        max_slots: 4,
        enabled_rules: useRules,
        include_defense_guard: useDef,
        include_event_guard: useEv,
      })
      setResult(data)
      if (data.symbols.length > 0) {
        setActiveSymbol(prev => (data.symbols.includes(prev) ? prev : data.symbols[0]))
      }
      setCursorIdx(-1)
      setSelectedTradeId(data.trades[0]?.trade_id ?? null)
    } catch (error) {
      notify(errorText(error))
    } finally {
      setLoading(false)
    }
  }, [pool, startDate, endDate, feeBps, enabledRules, includeDefense, includeEvent, customSymbols, notify])

  useEffect(() => {
    const ctrl = new AbortController()
    api<RuleReplayMeta>('/rule-replay/meta', 'GET', undefined, ctrl.signal)
      .then(m => {
        if (ctrl.signal.aborted) return
        setMeta(m)
        setStartDate(m.default_start_date)
        setEndDate(m.default_end_date)
        if (!autoRanRef.current && m.warehouse_exists) {
          autoRanRef.current = true
          void runReplay({ startDate: m.default_start_date, endDate: m.default_end_date })
        }
      })
      .catch(error => { if (!ctrl.signal.aborted) notify(errorText(error)) })
    return () => ctrl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 切换标的或回放区间后加载真实 K 线与指标线
  useEffect(() => {
    if (!result || !activeSymbol) return
    const ctrl = new AbortController()
    setKlineLoading(true)
    const q = new URLSearchParams({
      symbol: activeSymbol,
      interval: klineInterval,
      start_date: result.start_date,
      end_date: result.end_date,
    })
    api<RuleReplayKlineResult>(`/rule-replay/kline?${q.toString()}`, 'GET', undefined, ctrl.signal)
      .then(data => {
        if (!ctrl.signal.aborted) setKlineData(data)
      })
      .catch(error => {
        if (!ctrl.signal.aborted) notify(errorText(error))
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setKlineLoading(false)
      })
    return () => ctrl.abort()
  }, [result, activeSymbol, klineInterval, notify])

  const symbolEvents = useMemo<ReplayTimelineEvent[]>(() => {
    if (!result) return []
    return result.events.filter(e => e.symbol === activeSymbol)
  }, [result, activeSymbol])

  const symbolTrades = useMemo<ReplayTrade[]>(() => {
    if (!result) return []
    return result.trades.filter(t => t.symbol === activeSymbol)
  }, [result, activeSymbol])

  const effectiveCursorIdx = cursorIdx < 0
    ? symbolEvents.length - 1
    : Math.min(cursorIdx, symbolEvents.length - 1)

  const currentCursorEvent = effectiveCursorIdx >= 0 ? symbolEvents[effectiveCursorIdx] : null
  const cursorTime = cursorIdx < 0 ? Number.POSITIVE_INFINITY : (currentCursorEvent?.time ?? Number.POSITIVE_INFINITY)

  // 自动时间轴播放计时器
  useEffect(() => {
    if (!playing || symbolEvents.length === 0) return
    const delayMs = speed === 4 ? 260 : speed === 2 ? 520 : 950
    const timer = window.setInterval(() => {
      setCursorIdx(prev => {
        const cur = prev < 0 ? -1 : prev
        const next = cur + 1
        if (next >= symbolEvents.length) {
          setPlaying(false)
          return symbolEvents.length - 1
        }
        const ev = symbolEvents[next]
        if (ev?.trade_id) setSelectedTradeId(ev.trade_id)
        return next
      })
    }, delayMs)
    return () => window.clearInterval(timer)
  }, [playing, speed, symbolEvents])

  const selectedTrade = useMemo(() => {
    if (!result) return null
    if (selectedTradeId) {
      const hit = result.trades.find(t => t.trade_id === selectedTradeId)
      if (hit) return hit
    }
    return symbolTrades[0] ?? null
  }, [result, selectedTradeId, symbolTrades])

  const filteredTrades = useMemo(() => {
    if (!result) return []
    return result.trades.filter(t => {
      if (tradeFilter === 'win') return t.is_win
      if (tradeFilter === 'loss') return !t.is_win
      if (tradeFilter === 'boll_rsi_resonance') return t.rule_id === 'boll_rsi_resonance'
      if (tradeFilter === 'platform_breakout') return t.rule_id === 'platform_breakout'
      return true
    })
  }, [result, tradeFilter])

  // 绘制 4 槽复利组合净值曲线 vs QQQ 基准
  useEffect(() => {
    const el = equityRef.current
    if (!el || !result || result.equity_curve.length === 0) return
    const isLight = theme === 'light'
    const chart = createChart(el, {
      height: 220,
      layout: {
        background: { type: ColorType.Solid, color: isLight ? '#ffffff' : '#0f172a' },
        textColor: isLight ? '#334155' : '#cbd5e1',
      },
      grid: {
        vertLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
        horzLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
      },
      rightPriceScale: { borderColor: isLight ? '#cbd5e1' : '#334155' },
      timeScale: { borderColor: isLight ? '#cbd5e1' : '#334155' },
    })

    const stratSeries = chart.addLineSeries({
      color: '#38bdf8',
      lineWidth: 2,
      title: `2+2 组合 (${result.max_slots}槽)`,
    })
    stratSeries.setData(
      dedupSortPoints(result.equity_curve.map(pt => ({ time: pt.time as UTCTimestamp, value: pt.return_pct })))
    )

    if (result.benchmark_curve.length > 0) {
      const benchSeries = chart.addLineSeries({
        color: '#f59e0b',
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        title: `${result.summary.benchmark_symbol} 基准`,
      })
      benchSeries.setData(
        dedupSortPoints(result.benchmark_curve.map(pt => ({ time: pt.time as UTCTimestamp, value: pt.return_pct })))
      )
    }

    chart.timeScale().fitContent()
    const obs = new ResizeObserver(() => {
      if (el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth })
    })
    obs.observe(el)
    return () => {
      obs.disconnect()
      chart.remove()
    }
  }, [result, theme])

  // 绘制单股真实 K 线路径回放图（严格按 cursorTime 裁切，从早到今推进）
  useEffect(() => {
    const el = klineRef.current
    if (!el || !klineData || klineData.bars.length === 0) return
    const isLight = theme === 'light'
    const upCol = colorScheme === 'us' ? '#22c55e' : '#ef4444'
    const downCol = colorScheme === 'us' ? '#ef4444' : '#22c55e'

    const chart = createChart(el, {
      height: 410,
      layout: {
        background: { type: ColorType.Solid, color: isLight ? '#ffffff' : '#0b1220' },
        textColor: isLight ? '#334155' : '#cbd5e1',
      },
      grid: {
        vertLines: { color: isLight ? '#e2e8f0' : '#172033' },
        horzLines: { color: isLight ? '#e2e8f0' : '#172033' },
      },
      timeScale: { timeVisible: klineInterval === '1h', secondsVisible: false },
    })

    const visibleBars = dedupSortPoints(klineData.bars).filter(b => b.time <= cursorTime)
    const barsToRender = visibleBars.length > 0 ? visibleBars : [klineData.bars[0]]

    const candleSeries = chart.addCandlestickSeries({
      upColor: upCol,
      downColor: downCol,
      wickUpColor: upCol,
      wickDownColor: downCol,
      borderVisible: false,
    })
    candleSeries.setData(
      barsToRender.map(b => ({
        time: b.time as UTCTimestamp,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      }))
    )

    // 叠加当前周期对应的指标线
    const maxVisibleTime = barsToRender[barsToRender.length - 1].time
    const addIndLine = (key: string, color: string, title: string, style: LineStyle = LineStyle.Solid, width: 1 | 2 = 1) => {
      const raw = klineData.indicators[key]
      if (!raw || raw.length === 0) return
      const pts = dedupSortPoints(raw).filter(p => p.time <= maxVisibleTime)
      if (pts.length === 0) return
      const line = chart.addLineSeries({
        color,
        lineWidth: width,
        lineStyle: style,
        priceLineVisible: false,
        lastValueVisible: false,
        title,
      })
      line.setData(pts.map(p => ({ time: p.time as UTCTimestamp, value: p.value })))
    }
    if (klineInterval === '1h') {
      addIndLine('boll_upper', 'rgba(251, 113, 133, 0.7)', 'BOLL上', LineStyle.Dotted, 1)
      addIndLine('boll_mid', 'rgba(148, 163, 184, 0.55)', 'BOLL中', LineStyle.Solid, 1)
      addIndLine('boll_lower', 'rgba(56, 189, 248, 0.8)', 'BOLL下', LineStyle.Dotted, 1)
    } else {
      addIndLine('white_line', '#e2e8f0', '知行白线', LineStyle.Solid, 2)
      addIndLine('yellow_line', '#fbbf24', '知行黄线', LineStyle.Solid, 2)
    }

    // 映射时间戳到当前周期精确 K 线时间，避免 lightweight-charts marker 时间错位
    const dayToBarTime = new Map<string, number>()
    const exactTimes = new Set<number>()
    for (const b of barsToRender) {
      exactTimes.add(b.time)
      if (klineInterval === '1d') {
        dayToBarTime.set(toNyDay(b.time), b.time)
      }
    }
    const resolveBarTime = (rawTs: number): number | null => {
      if (klineInterval === '1d') {
        return dayToBarTime.get(toNyDay(rawTs)) ?? null
      }
      if (exactTimes.has(rawTs)) return rawTs
      // 小时线未精确命中时对齐到不大于 rawTs 的最近一根可见 K 线
      let best: number | null = null
      for (let i = barsToRender.length - 1; i >= 0; i -= 1) {
        if (barsToRender[i].time <= rawTs) {
          best = barsToRender[i].time
          break
        }
      }
      return best
    }

    const markers: SeriesMarker<Time>[] = []
    for (const ev of symbolEvents) {
      if (ev.time > maxVisibleTime) continue
      const barTime = resolveBarTime(ev.time)
      if (barTime == null) continue
      if (ev.event_type === 'ENTRY') {
        const isPb = ev.rule_id === 'platform_breakout'
        markers.push({
          time: barTime as UTCTimestamp,
          position: 'belowBar',
          shape: 'arrowUp',
          color: isPb ? '#38bdf8' : '#22c55e',
          text: isPb ? '突破' : '抄底',
        })
      } else if (ev.event_type === 'EXIT_WIN') {
        markers.push({
          time: barTime as UTCTimestamp,
          position: 'aboveBar',
          shape: 'circle',
          color: '#10b981',
          text: ev.pnl_pct != null ? `${ev.pnl_pct > 0 ? '+' : ''}${ev.pnl_pct.toFixed(1)}%` : '盈',
        })
      } else if (ev.event_type === 'EXIT_LOSS') {
        markers.push({
          time: barTime as UTCTimestamp,
          position: 'aboveBar',
          shape: 'circle',
          color: '#f43f5e',
          text: ev.pnl_pct != null ? `${ev.pnl_pct.toFixed(1)}%` : '亏',
        })
      } else if (ev.event_type === 'DEFENSE_WARN') {
        markers.push({
          time: barTime as UTCTimestamp,
          position: 'aboveBar',
          shape: 'arrowDown',
          color: '#f59e0b',
          text: '防线',
        })
      } else if (ev.event_type === 'EVENT_WARN') {
        markers.push({
          time: barTime as UTCTimestamp,
          position: 'belowBar',
          shape: 'square',
          color: '#a78bfa',
          text: '事件',
        })
      }
    }
    markers.sort((a, b) => Number(a.time) - Number(b.time))
    candleSeries.setMarkers(markers)

    // 选中交易时叠加 4 条参考价格线（入场、硬止损、激活目标、实际离场）
    const priceLines: IPriceLine[] = []
    if (selectedTrade && selectedTrade.symbol === activeSymbol) {
      priceLines.push(
        candleSeries.createPriceLine({
          price: selectedTrade.entry_price,
          color: '#38bdf8',
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: '入场',
        }),
        candleSeries.createPriceLine({
          price: selectedTrade.hard_stop,
          color: '#f43f5e',
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: '止损 -3%',
        }),
        candleSeries.createPriceLine({
          price: selectedTrade.target_line,
          color: '#10b981',
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: '目标 +6%',
        }),
        candleSeries.createPriceLine({
          price: selectedTrade.exit_price,
          color: selectedTrade.is_win ? '#22c55e' : '#fb7185',
          lineWidth: 2,
          lineStyle: LineStyle.Solid,
          axisLabelVisible: true,
          title: selectedTrade.is_win ? '盈利离场' : '亏损离场',
        })
      )
    }

    if (cursorIdx < 0) {
      chart.timeScale().fitContent()
    } else {
      chart.timeScale().scrollToRealTime()
    }

    const obs = new ResizeObserver(() => {
      if (el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth })
    })
    obs.observe(el)
    return () => {
      priceLines.forEach(pl => candleSeries.removePriceLine(pl))
      obs.disconnect()
      chart.remove()
    }
  }, [klineData, klineInterval, theme, colorScheme, cursorTime, cursorIdx, symbolEvents, selectedTrade, activeSymbol])

  const toggleRule = (rid: ReplayOffensiveRuleId) => {
    setEnabledRules(prev => {
      if (prev.includes(rid)) {
        return prev.length > 1 ? prev.filter(x => x !== rid) : prev
      }
      return [...prev, rid]
    })
  }

  const jumpToTrade = (tr: ReplayTrade) => {
    setPlaying(false)
    setActiveSymbol(tr.symbol)
    setSelectedTradeId(tr.trade_id)
    setCursorIdx(-1)
  }

  return (
    <main className="mx-auto max-w-[1920px] space-y-4 p-4">
      {/* 1. 顶部策略说明书 */}
      <section className="panel space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-lg font-semibold text-slate-100">历史规则分析 · 2+2 纯规则路径回放</h1>
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 text-xs text-emerald-300">
              <ShieldCheck size={13} /> 纯规则逻辑 · 不含训练模型
            </span>
            <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2.5 py-0.5 text-xs text-amber-300">
              完整保留所有亏损触发点
            </span>
            <span className="rounded-full border border-sky-500/40 bg-sky-500/10 px-2.5 py-0.5 text-xs text-sky-300">
              次柱开盘成交 · 严格零前视
            </span>
          </div>
          <button type="button" className="button text-xs" onClick={() => setSpecExpanded(v => !v)}>
            {specExpanded ? '收起规则说明' : '展开规则说明'}
          </button>
        </div>

        {specExpanded && meta?.strategy_spec && (
          <div className="space-y-2 border-t border-slate-700/60 pt-3">
            <div className="text-xs text-slate-300">
              <span className="font-semibold text-slate-100">{meta.strategy_spec.name}</span>
              <span className="mx-2 text-slate-500">|</span>
              <span>{meta.strategy_spec.exit_policy}</span>
            </div>
            <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-4">
              {meta.strategy_spec.rules.map(r => (
                <div key={r.rule_id} className="rounded-xl border border-slate-700/70 bg-slate-900/50 p-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100">{r.name}</span>
                    <span className={`rounded-full px-2 py-0.5 text-[11px] ${
                      r.role.includes('进攻') ? 'bg-sky-500/15 text-sky-300' : 'bg-amber-500/15 text-amber-300'
                    }`}>
                      {r.role} · {r.interval}
                    </span>
                  </div>
                  <p className="mt-1.5 leading-relaxed text-slate-400">{r.summary}</p>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* 2. 回放参数控制条 */}
      <section className="panel space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-slate-400">测试标的池：</span>
          {(['core13', 'core14', 'all25', 'custom'] as ReplayPoolPreset[]).map(pid => {
            const label = pid === 'core13' ? '推荐 13 股（去 AMD）'
              : pid === 'core14' ? '核心 14 股（含 AMD）'
                : pid === 'all25' ? '全量 25 股'
                  : '自定义'
            return (
              <button
                key={pid}
                type="button"
                className={`button text-xs ${pool === pid ? '!border-sky-400 !bg-sky-500/20 text-sky-200' : ''}`}
                onClick={() => setPool(pid)}
              >
                {label}
              </button>
            )
          })}
          {pool === 'custom' && (
            <input
              type="text"
              value={customSymbols}
              onChange={e => setCustomSymbols(e.target.value)}
              placeholder="如 NVDA, TSM, MU"
              className="rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1 text-xs text-slate-100 outline-none focus:border-sky-400"
            />
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3 text-xs">
          <label className="flex items-center gap-1.5 text-slate-300">
            起止日期
            <input
              type="date"
              value={startDate}
              onChange={e => setStartDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1 text-xs text-slate-100"
            />
            <span>~</span>
            <input
              type="date"
              value={endDate}
              onChange={e => setEndDate(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1 text-xs text-slate-100"
            />
          </label>
          <label className="flex items-center gap-1.5 text-slate-300">
            双边费率(bp)
            <input
              type="number"
              min={0}
              max={200}
              step={5}
              value={feeBps}
              onChange={e => setFeeBps(Number(e.target.value) || 0)}
              className="w-16 rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1 text-xs text-slate-100"
            />
          </label>
          <label className="flex cursor-pointer items-center gap-1 text-slate-300">
            <input
              type="checkbox"
              checked={enabledRules.includes('boll_rsi_resonance')}
              onChange={() => toggleRule('boll_rsi_resonance')}
              className="accent-emerald-400"
            />
            BOLL+RSI 方案B
          </label>
          <label className="flex cursor-pointer items-center gap-1 text-slate-300">
            <input
              type="checkbox"
              checked={enabledRules.includes('platform_breakout')}
              onChange={() => toggleRule('platform_breakout')}
              className="accent-sky-400"
            />
            平台整理突破
          </label>
          <label className="flex cursor-pointer items-center gap-1 text-slate-300">
            <input
              type="checkbox"
              checked={includeDefense}
              onChange={e => setIncludeDefense(e.target.checked)}
              className="accent-amber-400"
            />
            知行双线标注
          </label>
          <label className="flex cursor-pointer items-center gap-1 text-slate-300">
            <input
              type="checkbox"
              checked={includeEvent}
              onChange={e => setIncludeEvent(e.target.checked)}
              className="accent-violet-400"
            />
            日历事件标注
          </label>
          <button type="button" className="button !border-sky-400 !bg-sky-500/20 text-sky-100" disabled={loading} onClick={() => void runReplay()}>
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> {loading ? '回放计算中…' : '运行回放'}
          </button>
        </div>
      </section>

      {result && (
        <>
          {/* 3. 核心 KPI 与 4 槽复利净值曲线 */}
          <section className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_520px]">
            <div className="panel space-y-3 p-4">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {[
                  { label: '触发总笔数（盈/亏）', value: `${result.summary.total_trades} 笔`, sub: `${result.summary.win_count} 盈 / ${result.summary.loss_count} 亏` },
                  { label: '扣费胜率', value: `${fmt(result.summary.win_rate_pct, 1)}%`, sub: `月均 ${fmt(result.summary.monthly_frequency, 1)} 笔` },
                  { label: '扣费盈亏因子 (PF)', value: result.summary.profit_factor != null ? fmt(result.summary.profit_factor, 2) : '—', sub: `盈亏比 ${result.summary.payoff_ratio != null ? fmt(result.summary.payoff_ratio, 2) : '—'}` },
                  { label: '单笔均收益', value: `${result.summary.avg_pnl_pct >= 0 ? '+' : ''}${fmt(result.summary.avg_pnl_pct, 2)}%`, sub: `均盈 +${fmt(result.summary.avg_win_pct, 2)}% / 均亏 ${fmt(result.summary.avg_loss_pct, 2)}%`, tone: pnlTone(result.summary.avg_pnl_pct, colorScheme) },
                  { label: `${result.max_slots}槽复利总收益`, value: `${result.summary.portfolio_total_return_pct >= 0 ? '+' : ''}${fmt(result.summary.portfolio_total_return_pct, 2)}%`, sub: `入组 ${result.summary.portfolio_accepted_trades} / 满仓跳过 ${result.summary.portfolio_skipped_trades}`, tone: pnlTone(result.summary.portfolio_total_return_pct, colorScheme) },
                  { label: '最大回撤', value: `${fmt(result.summary.portfolio_max_drawdown_pct, 2)}%`, sub: `QQQ 同期 ${result.summary.benchmark_return_pct >= 0 ? '+' : ''}${fmt(result.summary.benchmark_return_pct, 1)}%`, tone: 'text-rose-400' },
                  { label: '最大单笔盈利', value: result.summary.max_win_pct != null ? `+${fmt(result.summary.max_win_pct, 2)}%` : '—', sub: `平均持仓 ${fmt(result.summary.avg_holding_days, 1)} 天`, tone: pnlTone(1, colorScheme) },
                  { label: '最大单笔亏损', value: result.summary.max_loss_pct != null ? `${fmt(result.summary.max_loss_pct, 2)}%` : '—', sub: `期末仍持仓 ${result.summary.open_at_end_count} 笔`, tone: pnlTone(-1, colorScheme) },
                ].map(card => (
                  <div key={card.label} className="rounded-xl border border-slate-700/60 bg-slate-900/45 p-3">
                    <div className="text-[11px] text-slate-400">{card.label}</div>
                    <div className={`mt-1 text-lg font-semibold ${card.tone ?? 'text-slate-100'}`}>{card.value}</div>
                    <div className="mt-0.5 text-[11px] text-slate-500">{card.sub}</div>
                  </div>
                ))}
              </div>

              <div className="grid gap-2 md:grid-cols-2">
                {result.summary.rule_breakdown.map(rb => (
                  <div key={rb.rule_id} className="rounded-xl border border-slate-700/60 bg-slate-900/35 p-3 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-100">{rb.rule_name}</span>
                      <span className={`font-semibold ${pnlTone(rb.total_simple_pnl_pct, colorScheme)}`}>
                        累计单利 {rb.total_simple_pnl_pct >= 0 ? '+' : ''}{fmt(rb.total_simple_pnl_pct, 2)}%
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-3 text-slate-400">
                      <span>{rb.trade_count} 笔（{rb.win_count}盈/{rb.loss_count}亏）</span>
                      <span>胜率 {fmt(rb.win_rate_pct, 1)}%</span>
                      <span>PF {rb.profit_factor != null ? fmt(rb.profit_factor, 2) : '—'}</span>
                      <span>均收益 {rb.avg_pnl_pct >= 0 ? '+' : ''}{fmt(rb.avg_pnl_pct, 2)}%</span>
                      <span>均持 {fmt(rb.avg_holding_days, 1)} 天</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="panel flex flex-col p-4">
              <div className="mb-2 flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-100">{result.max_slots} 槽等权复利净值 vs QQQ 基准（%）</span>
                <span className="text-slate-400">{result.start_date} ~ {result.end_date}</span>
              </div>
              <div ref={equityRef} className="w-full flex-1" />
            </div>
          </section>

          {/* 4. 真实 K 线路径回放器 */}
          <section className="panel space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {result.symbol_stats.map(st => {
                  const active = st.symbol === activeSymbol
                  return (
                    <button
                      key={st.symbol}
                      type="button"
                      className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                        active
                          ? 'border-sky-400 bg-sky-500/20 text-sky-100'
                          : 'border-slate-700/70 bg-slate-900/50 text-slate-300 hover:border-slate-500'
                      }`}
                      onClick={() => { setPlaying(false); setActiveSymbol(st.symbol); setCursorIdx(-1) }}
                    >
                      <span className="font-semibold">{st.symbol}</span>
                      <span className={`ml-1.5 ${pnlTone(st.total_simple_pnl_pct, colorScheme)}`}>
                        {st.trade_count}笔 {st.total_simple_pnl_pct >= 0 ? '+' : ''}{fmt(st.total_simple_pnl_pct, 1)}%
                      </span>
                    </button>
                  )
                })}
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  className={`button text-xs ${klineInterval === '1h' ? '!border-sky-400 !bg-sky-500/20 text-sky-100' : ''}`}
                  onClick={() => setKlineInterval('1h')}
                >
                  1h 精确回放
                </button>
                <button
                  type="button"
                  className={`button text-xs ${klineInterval === '1d' ? '!border-sky-400 !bg-sky-500/20 text-sky-100' : ''}`}
                  onClick={() => setKlineInterval('1d')}
                >
                  1d 全局趋势
                </button>
              </div>
            </div>

            {/* 时间轴播放控制 */}
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-700/60 bg-slate-900/50 p-2.5 text-xs">
              <button
                type="button"
                className="button px-2 py-1"
                title="回到起点"
                onClick={() => { setPlaying(false); setCursorIdx(0) }}
                disabled={symbolEvents.length === 0}
              >
                <ChevronsLeft size={14} />
              </button>
              <button
                type="button"
                className="button px-2 py-1"
                title="上一建议点"
                onClick={() => { setPlaying(false); setCursorIdx(prev => Math.max(0, (prev < 0 ? symbolEvents.length - 1 : prev) - 1)) }}
                disabled={symbolEvents.length === 0}
              >
                <ChevronLeft size={14} />
              </button>
              <button
                type="button"
                className="button !border-sky-400/70 px-3 py-1 text-sky-200"
                disabled={symbolEvents.length === 0}
                onClick={() => {
                  if (!playing && (cursorIdx < 0 || cursorIdx >= symbolEvents.length - 1)) {
                    setCursorIdx(0)
                  }
                  setPlaying(p => !p)
                }}
              >
                {playing ? <><Pause size={13} /> 暂停</> : <><Play size={13} /> 自动回放</>}
              </button>
              <button
                type="button"
                className="button px-2 py-1"
                title="下一建议点"
                onClick={() => {
                  setPlaying(false)
                  setCursorIdx(prev => Math.min(symbolEvents.length - 1, (prev < 0 ? -1 : prev) + 1))
                }}
                disabled={symbolEvents.length === 0}
              >
                <ChevronRight size={14} />
              </button>
              <button
                type="button"
                className="button px-2 py-1"
                title="全部展开至最新"
                onClick={() => { setPlaying(false); setCursorIdx(-1) }}
              >
                <ChevronsRight size={14} /> 全部(Now)
              </button>
              <button
                type="button"
                className="button px-2 py-1"
                onClick={() => setSpeed(s => (s === 1 ? 2 : s === 2 ? 4 : 1))}
              >
                {speed}x
              </button>
              <input
                type="range"
                min={0}
                max={Math.max(0, symbolEvents.length - 1)}
                value={Math.max(0, effectiveCursorIdx)}
                onChange={e => {
                  setPlaying(false)
                  const idx = Number(e.target.value)
                  setCursorIdx(idx)
                  const ev = symbolEvents[idx]
                  if (ev?.trade_id) setSelectedTradeId(ev.trade_id)
                }}
                disabled={symbolEvents.length === 0}
                className="mx-2 min-w-[140px] flex-1 accent-sky-400"
              />
              <span className="text-slate-300">
                {symbolEvents.length > 0
                  ? `${effectiveCursorIdx + 1}/${symbolEvents.length} · ${currentCursorEvent?.date_label ?? ''}`
                  : '该标的区间内无规则触发'}
              </span>
            </div>

            <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
              <div className="relative rounded-xl border border-slate-700/60 bg-slate-950/60 p-2">
                {klineLoading && (
                  <div className="absolute inset-0 z-10 flex items-center justify-center rounded-xl bg-slate-950/65 text-xs text-slate-300">
                    正在加载 {activeSymbol} {klineInterval} 真实 K 线…
                  </div>
                )}
                <div ref={klineRef} className="w-full" />
                <div className="mt-2 flex flex-wrap gap-3 px-1 text-[11px] text-slate-400">
                  <span>▲ <span className="text-emerald-400">抄底</span> (BOLL+RSI 方案B)</span>
                  <span>▲ <span className="text-sky-400">突破</span> (平台整理突破)</span>
                  <span>● <span className="text-emerald-400">+%</span> 盈利离场</span>
                  <span>● <span className="text-rose-400">-%</span> 亏损离场（全保留）</span>
                  <span>▼ <span className="text-amber-400">防线</span> 知行双线提醒</span>
                  <span>■ <span className="text-violet-400">事件</span> 日历避险窗口</span>
                </div>
              </div>

              {/* 单笔触发归因解析卡 */}
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-700/70 bg-slate-900/55 p-3 text-xs">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="font-semibold text-slate-100">当前选中建议点归因解析</span>
                    {selectedTrade && (
                      <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                        selectedTrade.is_win ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/15 text-rose-300'
                      }`}>
                        {selectedTrade.net_pnl_pct >= 0 ? '+' : ''}{fmt(selectedTrade.net_pnl_pct, 2)}%
                      </span>
                    )}
                  </div>
                  {selectedTrade ? (
                    <div className="space-y-2">
                      <div className="flex flex-wrap gap-1.5 text-[11px]">
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-200">{selectedTrade.symbol}</span>
                        <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-300">{selectedTrade.rule_name}</span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-300">{selectedTrade.exit_reason_label}</span>
                        {!selectedTrade.portfolio_accepted && (
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-amber-300">4槽满仓未入组</span>
                        )}
                      </div>
                      <div className="grid grid-cols-2 gap-1.5 text-slate-300">
                        <div>入场：{selectedTrade.entry_date} @ {fmt(selectedTrade.entry_price)}</div>
                        <div>离场：{selectedTrade.exit_date} @ {fmt(selectedTrade.exit_price)}</div>
                        <div>硬止损：{fmt(selectedTrade.hard_stop)}</div>
                        <div>激活目标：{fmt(selectedTrade.target_line)}</div>
                        <div>最大浮盈(MFE)：+{fmt(selectedTrade.mfe_pct, 2)}%</div>
                        <div>最大浮亏(MAE)：{fmt(selectedTrade.mae_pct, 2)}%</div>
                        <div>跳空滑点：{fmt(selectedTrade.gap_slippage_pct, 2)}%</div>
                        <div>持仓时长：{selectedTrade.bars_held}h / {fmt(selectedTrade.holding_days, 1)}天</div>
                      </div>
                      <div className="rounded-lg border border-slate-700/60 bg-slate-950/50 p-2.5">
                        <div className="font-semibold text-slate-100">{selectedTrade.attribution_label}</div>
                        <p className="mt-1 leading-relaxed text-slate-300">{selectedTrade.attribution_detail}</p>
                      </div>
                      {selectedTrade.defense_warnings.length > 0 && (
                        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-2 text-amber-200">
                          <div className="flex items-center gap-1 font-semibold"><AlertTriangle size={12} /> 持仓知行双线提醒</div>
                          <div className="mt-1 text-[11px]">{selectedTrade.defense_warnings[0]}</div>
                        </div>
                      )}
                      {selectedTrade.event_warnings.length > 0 && (
                        <div className="rounded-lg border border-violet-500/30 bg-violet-500/10 p-2 text-violet-200">
                          <div className="font-semibold">持仓命中事件窗口</div>
                          <div className="mt-1 text-[11px]">{selectedTrade.event_warnings.join('、')}</div>
                        </div>
                      )}
                    </div>
                  ) : (
                    <p className="text-slate-400">点击左侧时间轴滑块或下方交易记录查看单笔盈亏原因。</p>
                  )}
                </div>

                {/* 当前标的时间轴关键事件 */}
                <div className="max-h-[210px] space-y-1.5 overflow-y-auto rounded-xl border border-slate-700/70 bg-slate-900/45 p-3 text-xs">
                  <div className="font-semibold text-slate-200">{activeSymbol} 关键事件流（{symbolEvents.length}）</div>
                  {symbolEvents.map((ev, idx) => (
                    <button
                      key={ev.event_id}
                      type="button"
                      onClick={() => {
                        setPlaying(false)
                        setCursorIdx(idx)
                        if (ev.trade_id) setSelectedTradeId(ev.trade_id)
                      }}
                      className={`block w-full rounded-lg border px-2 py-1.5 text-left transition ${
                        idx === effectiveCursorIdx
                          ? 'border-sky-400/70 bg-sky-500/15'
                          : 'border-slate-800 bg-slate-950/40 hover:border-slate-600'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-slate-200">{ev.title}</span>
                        <span className="text-[10px] text-slate-500">{ev.date_label}</span>
                      </div>
                      <div className="mt-0.5 text-[11px] text-slate-400">{ev.detail}</div>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </section>

          {/* 5. 盈利 / 亏损原因拆解 */}
          <section className="grid gap-4 lg:grid-cols-2">
            <div className="panel space-y-2.5 p-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-emerald-300">
                <TrendingUp size={16} /> 盈利原因拆解（{result.summary.win_count} 笔）
              </div>
              {result.summary.win_attribution_breakdown.length === 0 ? (
                <p className="text-xs text-slate-400">当前区间无盈利交易。</p>
              ) : result.summary.win_attribution_breakdown.map(item => (
                <div key={item.code} className="rounded-xl border border-emerald-500/25 bg-emerald-500/5 p-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100">{item.label}</span>
                    <span className="text-emerald-300">
                      {item.count} 笔 ({fmt(item.share_pct, 1)}%) · 均 +{fmt(item.avg_pnl_pct, 2)}%
                    </span>
                  </div>
                  <p className="mt-1 text-slate-400">{item.detail}</p>
                </div>
              ))}
            </div>

            <div className="panel space-y-2.5 p-4">
              <div className="flex items-center gap-2 text-sm font-semibold text-rose-300">
                <TrendingDown size={16} /> 亏损原因拆解（{result.summary.loss_count} 笔 · 全保留）
              </div>
              {result.summary.loss_attribution_breakdown.length === 0 ? (
                <p className="text-xs text-slate-400">当前区间无亏损交易。</p>
              ) : result.summary.loss_attribution_breakdown.map(item => (
                <div key={item.code} className="rounded-xl border border-rose-500/25 bg-rose-500/5 p-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100">{item.label}</span>
                    <span className="text-rose-300">
                      {item.count} 笔 ({fmt(item.share_pct, 1)}%) · 均 {fmt(item.avg_pnl_pct, 2)}%
                    </span>
                  </div>
                  <p className="mt-1 text-slate-400">{item.detail}</p>
                </div>
              ))}
            </div>
          </section>

          {/* 6. 完整交易时间轴明细表 */}
          <section className="panel space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-100">
                全部交易时间轴明细（{filteredTrades.length} / {result.trades.length} 笔，点击任意行联动上方 K 线）
              </h2>
              <div className="flex flex-wrap gap-1.5">
                {([
                  ['all', '全部'],
                  ['win', '仅盈利'],
                  ['loss', '仅亏损'],
                  ['boll_rsi_resonance', 'BOLL+RSI'],
                  ['platform_breakout', '平台突破'],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`button px-2.5 py-1 text-xs ${tradeFilter === key ? '!border-sky-400 !bg-sky-500/20 text-sky-100' : ''}`}
                    onClick={() => setTradeFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[960px] text-left text-xs">
                <thead className="border-b border-slate-700/80 text-slate-400">
                  <tr>
                    <th className="px-2 py-2">标的</th>
                    <th className="px-2 py-2">规则</th>
                    <th className="px-2 py-2">入场时间</th>
                    <th className="px-2 py-2">离场时间</th>
                    <th className="px-2 py-2">入场 / 离场价</th>
                    <th className="px-2 py-2">净收益</th>
                    <th className="px-2 py-2">MFE / MAE</th>
                    <th className="px-2 py-2">出场方式</th>
                    <th className="px-2 py-2">盈亏归因</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {filteredTrades.map(tr => (
                    <tr
                      key={tr.trade_id}
                      onClick={() => jumpToTrade(tr)}
                      className={`cursor-pointer transition hover:bg-slate-800/50 ${
                        selectedTrade?.trade_id === tr.trade_id ? 'bg-sky-500/10' : ''
                      }`}
                    >
                      <td className="px-2 py-2 font-semibold text-slate-100">{tr.symbol}</td>
                      <td className="px-2 py-2 text-slate-300">{tr.rule_name}</td>
                      <td className="px-2 py-2 text-slate-400">{tr.entry_date}</td>
                      <td className="px-2 py-2 text-slate-400">{tr.exit_date}</td>
                      <td className="px-2 py-2 text-slate-300">{fmt(tr.entry_price)} → {fmt(tr.exit_price)}</td>
                      <td className={`px-2 py-2 font-semibold ${pnlTone(tr.net_pnl_pct, colorScheme)}`}>
                        {tr.net_pnl_pct >= 0 ? '+' : ''}{fmt(tr.net_pnl_pct, 2)}%
                      </td>
                      <td className="px-2 py-2 text-slate-400">+{fmt(tr.mfe_pct, 1)}% / {fmt(tr.mae_pct, 1)}%</td>
                      <td className="px-2 py-2 text-slate-300">{tr.exit_reason_label}</td>
                      <td className="px-2 py-2 text-slate-300">
                        {tr.attribution_label}
                        {!tr.portfolio_accepted && <span className="ml-1 text-[10px] text-amber-400">(满仓跳过)</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </main>
  )
})
