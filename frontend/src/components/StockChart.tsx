import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type RefObject } from 'react'
import { ColorType, CrosshairMode, LineStyle, createChart, type IChartApi, type IPriceLine, type LogicalRange, type MouseEventParams, type SeriesMarker, type Time, type UTCTimestamp } from 'lightweight-charts'
import { ChartCandlestick, Eye, EyeOff, Settings2, X } from 'lucide-react'
import { fmt, sourceNames, timeZones, type Candle, type CandleSeries, type DefenseLineEvaluation, type Interval, type Settings, type TimeZoneMode } from '../api'
import type { ChartOverlay } from '../rules/overlay'
import { calcBOLL, calcDefenseLines, calcMACD, calcRSI, calcSMA, classifyDefenseLabel } from '../utils/indicators'
import type { ChartSyncStore } from '../utils/chartSync'
import { candleKey, incrementalStart } from '../utils/marketUpdates'

const periods = [5, 10, 20, 60] as const
// MA5 改为玫粉，避免与知行双线的黄线撞色；默认开启的 MA5 / MA20 与白黄双线保持高辨识度。
const maColors = ['#ec4899', '#a78bfa', '#38bdf8', '#fb923c']
const intervals: Interval[] = ['1m', '5m', '15m', '1h', '1d']
const groups = [
  { label: '叠加', items: ['MA5', 'MA10', 'MA20', 'MA60', 'BOLL', '知行双线'] },
  { label: '量能 / 副图', items: ['成交量', 'MACD', 'RSI'] },
] as const
type Toggle = (typeof groups)[number]['items'][number]
type OverlayFocusMode = 'dim-ma' | 'dim-defense' | 'full'
const overlayFocusOrder: OverlayFocusMode[] = ['dim-ma', 'dim-defense', 'full']
const overlayFocusLabels: Record<OverlayFocusMode, string> = {
  'dim-ma': '均线淡化',
  'dim-defense': '双线淡化',
  full: '全部实色',
}
const maColorMap: Partial<Record<Toggle, string>> = {
  ...Object.fromEntries(periods.map((p, i) => [`MA${p}` as Toggle, maColors[i]])),
  知行双线: '#facc15',
}
type PaneKind = 'price' | 'macd' | 'rsi'
const toggleLabels: Partial<Record<Toggle, string>> = { BOLL: 'BOLL(20,2)', MACD: 'MACD(12,26,9)', RSI: 'RSI(14)' }
const empty: Candle[] = []
const stamp = (time: number): UTCTimestamp => time as UTCTimestamp
const chartTimes = {
  et: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.et.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  cn: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.cn.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
}
const chartDates = {
  et: new Intl.DateTimeFormat('en-CA', { timeZone: timeZones.et.zone, year: 'numeric', month: '2-digit', day: '2-digit' }),
  cn: new Intl.DateTimeFormat('en-CA', { timeZone: timeZones.cn.zone, year: 'numeric', month: '2-digit', day: '2-digit' }),
}

interface Props {
  series: CandleSeries | null; interval: Interval; setInterval: (value: Interval) => void;
  scheme: Settings['color_scheme']; timeZone?: TimeZoneMode; triggerPrice?: number | null;
  theme?: 'dark' | 'light';
  costPrice?: number | null;
  defenseEval?: DefenseLineEvaluation | null;
  overlay?: ChartOverlay | null;
  onClearOverlay?: () => void;
  onIndicatorsChange?: (items: string[]) => void;
  privacyMode?: boolean;
  onTogglePrivacy?: () => void;
  syncStore?: ChartSyncStore;
  error: string;
}

interface HoverState {
  time?: number
  x?: number
  y?: number
  pinned?: number
}

function createHoverStore() {
  let state: HoverState = {}, pending: HoverState = {}, frame = 0
  const listeners = new Set<() => void>()
  function publish(next: HoverState) {
    if (state.time === next.time && state.x === next.x && state.y === next.y && state.pinned === next.pinned) return
    state = next
    listeners.forEach(listener => listener())
  }
  return {
    get: () => state,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener) } },
    move(time?: number, x?: number, y?: number) {
      pending = { ...state, time, x, y }
      if (frame) return
      frame = requestAnimationFrame(() => { frame = 0; publish(pending) })
    },
    togglePin(time?: number, x?: number, y?: number) {
      cancelAnimationFrame(frame); frame = 0
      if (time == null) {
        publish({ ...state, pinned: undefined })
        return
      }
      const nextPinned = state.pinned === time ? undefined : time
      publish({ time, x: x ?? state.x, y: y ?? state.y, pinned: nextPinned })
    },
    clearPin() {
      cancelAnimationFrame(frame); frame = 0
      publish({ ...state, pinned: undefined })
    },
    reset() { cancelAnimationFrame(frame); frame = 0; publish({}) },
  }
}

type HoverStore = ReturnType<typeof createHoverStore>

function formatBarStamp(time: number, interval: Interval, timeZone: TimeZoneMode, source?: CandleSeries['source']) {
  if (interval === '1d') {
    return source === 'mock'
      ? new Date(time * 1000).toISOString().slice(0, 10)
      : chartDates[timeZone].format(time * 1000)
  }
  return chartTimes[timeZone].format(time * 1000)
}

function chartValues(candles: Candle[], shown: ReadonlySet<Toggle>) {
  return {
    sma: periods.map(period => new Map(shown.has(`MA${period}`) ? calcSMA(candles, period).map(p => [p.time, p.value]) : [])),
    boll: new Map(shown.has('BOLL') ? calcBOLL(candles).map(p => [p.time, p]) : []),
    defense: new Map(shown.has('知行双线') ? calcDefenseLines(candles).map(p => [p.time, p]) : []),
    macd: new Map(shown.has('MACD') ? calcMACD(candles).map(p => [p.time, p]) : []),
    rsi: new Map(shown.has('RSI') ? calcRSI(candles).map(p => [p.time, p.value]) : []),
  }
}

type Values = ReturnType<typeof chartValues>
const ChartReadout = memo(function ChartReadout({ lookup, prevLookup, latest, shown, values, hover, theme, overlayFocus, defenseEval, interval, timeZone, source }: {
  lookup: Map<number, Candle>; prevLookup: Map<number, Candle>; latest?: Candle; shown: ReadonlySet<Toggle>; values: Values; hover: HoverStore;
  theme?: 'dark' | 'light'; overlayFocus: OverlayFocusMode; defenseEval?: DefenseLineEvaluation | null; interval: Interval; timeZone: TimeZoneMode; source?: CandleSeries['source'];
}) {
  const hoverState = useSyncExternalStore(hover.subscribe, hover.get)
  const activeTime = hoverState.pinned ?? hoverState.time
  const bar = (activeTime == null ? undefined : lookup.get(activeTime)) ?? latest
  const prevBar = bar ? prevLookup.get(bar.time) : undefined
  const refClose = prevBar?.close ?? bar?.open
  const change = bar && refClose ? bar.close - refClose : null
  const changePct = change != null && refClose ? (change / refClose) * 100 : null
  const boll = bar && values.boll.get(bar.time), macd = bar && values.macd.get(bar.time)
  const defense = bar && values.defense.get(bar.time)
  const defenseBadge = bar ? classifyDefenseLabel(bar.close, defense?.white, defense?.yellow) : null
  const whiteTextColor = theme === 'light' ? '#0f172a' : '#f8fafc'
  const yellowTextColor = theme === 'light' ? '#b45309' : '#facc15'
  const defenseOn = shown.has('知行双线')
  const maDimClass = defenseOn && overlayFocus === 'dim-ma' ? 'opacity-50' : ''
  const defenseDimClass = defenseOn && overlayFocus === 'dim-defense' ? 'opacity-50' : ''
  const barStamp = bar ? formatBarStamp(bar.time, interval, timeZone, source) : null
  return <div className="chart-readout">
    <div className="chart-readout-row">{bar ? <>
      <span className="font-mono text-sky-300">{barStamp}{hoverState.pinned != null ? ' · 已锁定' : ''}</span>
      {[['O', fmt(bar.open)], ['H', fmt(bar.high)], ['L', fmt(bar.low)], ['C', fmt(bar.close)], ['V', fmt(bar.volume, 0)]].map(([label, value]) => <span key={label}><b>{label}</b> {value}</span>)}
      {change != null && changePct != null && (
        <span className={change >= 0 ? 'rise' : 'fall'}>
          {change >= 0 ? '+' : ''}{fmt(change)} ({changePct >= 0 ? '+' : ''}{changePct.toFixed(2)}%)
        </span>
      )}
    </> : <span>OHLCV —</span>}</div>
    <div className="chart-readout-row chart-indicator-values" hidden={shown.size === 0 || (shown.size === 1 && shown.has('成交量'))}>
      {periods.map((period, i) => shown.has(`MA${period}`) && <span key={period} className={maDimClass || undefined} style={{ color: maColors[i] }}>MA{period} {fmt(bar && values.sma[i].get(bar.time))}</span>)}
      {shown.has('BOLL') && <span className={maDimClass || undefined}>BOLL 上 {fmt(boll?.upper)} / 中 {fmt(boll?.middle)} / 下 {fmt(boll?.lower)}</span>}
      {shown.has('知行双线') && <span className={`inline-flex flex-wrap items-center gap-2 ${defenseDimClass}`}>
        <span style={{ color: whiteTextColor }}>白线(短) {fmt(defense?.white)}</span>
        <span style={{ color: yellowTextColor }}>黄线(中) {fmt(defense?.yellow)}</span>
        {defenseBadge && <span className={`font-semibold ${defenseBadge.tone}`}>[{defenseBadge.label}]</span>}
        {defenseEval && defenseEval.white_break_price != null && defenseEval.yellow_break_price != null && (
          <span className="text-slate-400">
            最新边界 白 {fmt(defenseEval.white_break_price)} ({defenseEval.dist_to_white_pct != null ? `${defenseEval.dist_to_white_pct > 0 ? '+' : ''}${defenseEval.dist_to_white_pct.toFixed(2)}%` : '—'}) · 黄 {fmt(defenseEval.yellow_break_price)} ({defenseEval.dist_to_yellow_pct != null ? `${defenseEval.dist_to_yellow_pct > 0 ? '+' : ''}${defenseEval.dist_to_yellow_pct.toFixed(2)}%` : '—'})
          </span>
        )}
      </span>}
      {shown.has('MACD') && <span>DIF {fmt(macd?.dif, 3)} · DEA {fmt(macd?.dea, 3)} · 柱 {fmt(macd?.histogram, 3)}</span>}
      {shown.has('RSI') && <span>RSI {fmt(bar && values.rsi.get(bar.time))}</span>}
    </div>
  </div>
})

const BarInspectorTooltip = memo(function BarInspectorTooltip({
  lookup, prevLookup, shown, values, hover, interval, timeZone, source, containerRef,
}: {
  lookup: Map<number, Candle>; prevLookup: Map<number, Candle>; shown: ReadonlySet<Toggle>;
  values: Values; hover: HoverStore; interval: Interval; timeZone: TimeZoneMode;
  source?: CandleSeries['source']; containerRef: RefObject<HTMLDivElement>;
}) {
  const hoverState = useSyncExternalStore(hover.subscribe, hover.get)
  const activeTime = hoverState.pinned ?? hoverState.time
  if (activeTime == null) return null
  const bar = lookup.get(activeTime)
  if (!bar) return null

  const prevBar = prevLookup.get(bar.time)
  const refClose = prevBar?.close ?? bar.open
  const change = refClose ? bar.close - refClose : 0
  const changePct = refClose ? (change / refClose) * 100 : 0
  const ampPct = bar.low > 0 ? ((bar.high - bar.low) / bar.low) * 100 : 0
  const defense = shown.has('知行双线') ? values.defense.get(bar.time) : undefined
  const defenseBadge = defense ? classifyDefenseLabel(bar.close, defense.white, defense.yellow) : null
  const whiteDiff = defense?.white != null ? bar.close - defense.white : null
  const whitePct = whiteDiff != null && defense?.white ? (whiteDiff / defense.white) * 100 : null
  const yellowDiff = defense?.yellow != null ? bar.close - defense.yellow : null
  const yellowPct = yellowDiff != null && defense?.yellow ? (yellowDiff / defense.yellow) * 100 : null

  // 检测盘中下影线回踩防线但收盘收回的实战形态
  let wickHint = ''
  if (defense?.white != null && defense?.yellow != null && defense.white >= defense.yellow) {
    if (bar.low < defense.yellow && bar.close >= defense.yellow) wickHint = '盘中刺破黄线，收盘收回'
    else if (bar.low < defense.white && bar.close >= defense.white) wickHint = '盘中回踩白线，收盘守住'
  }

  const width = containerRef.current?.clientWidth ?? 700
  const rawX = hoverState.x ?? 16
  const placeLeft = rawX > width * 0.56
  const left = placeLeft ? Math.max(12, rawX - 252) : Math.min(width - 252, rawX + 16)
  const top = Math.max(10, Math.min((hoverState.y ?? 14) + 10, 140))

  return (
    <div
      className="chart-bar-tooltip"
      style={{ left, top, pointerEvents: hoverState.pinned != null ? 'auto' : 'none' }}
    >
      <div className="mb-1.5 flex items-center justify-between gap-2 border-b border-white/10 pb-1">
        <span className="font-mono text-[11px] font-semibold text-sky-300">
          {formatBarStamp(bar.time, interval, timeZone, source)}
        </span>
        {hoverState.pinned != null ? (
          <button
            type="button"
            className="rounded px-1.5 py-0.5 text-[10px] text-amber-300 hover:bg-white/10"
            onClick={() => hover.clearPin()}
          >
            已锁定 · 取消
          </button>
        ) : (
          <span className="text-[10px] text-slate-400">点击柱子可锁定</span>
        )}
      </div>

      <div className="grid grid-cols-2 gap-x-3 gap-y-0.5 font-mono text-[11px]">
        <span className="text-slate-400">开 <b className="text-slate-100">{fmt(bar.open)}</b></span>
        <span className="text-slate-400">收 <b className="text-slate-100">{fmt(bar.close)}</b></span>
        <span className="text-slate-400">高 <b className="text-slate-100">{fmt(bar.high)}</b></span>
        <span className="text-slate-400">低 <b className="text-slate-100">{fmt(bar.low)}</b></span>
        <span className={change >= 0 ? 'rise' : 'fall'}>
          涨跌 {change >= 0 ? '+' : ''}{changePct.toFixed(2)}%
        </span>
        <span className="text-slate-300">振幅 {ampPct.toFixed(2)}%</span>
        <span className="col-span-2 text-slate-400">量 <b className="text-slate-200">{fmt(bar.volume, 0)}</b></span>
      </div>

      {shown.has('知行双线') && (
        <div className="mt-1.5 space-y-1 border-t border-white/10 pt-1.5 text-[11px]">
          <div className="flex items-center justify-between">
            <span className="font-medium text-slate-300">知行双线关系</span>
            {defenseBadge && <span className={`font-semibold ${defenseBadge.tone}`}>{defenseBadge.label}</span>}
          </div>
          <div className="flex items-center justify-between font-mono">
            <span className="text-slate-200">白线 {fmt(defense?.white)}</span>
            <span className={whiteDiff == null ? 'text-slate-400' : whiteDiff >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
              {whiteDiff != null && whitePct != null ? `${whiteDiff >= 0 ? '+' : ''}${fmt(whiteDiff)} (${whitePct >= 0 ? '+' : ''}${whitePct.toFixed(2)}%)` : '—'}
            </span>
          </div>
          <div className="flex items-center justify-between font-mono">
            <span className="text-amber-300">黄线 {fmt(defense?.yellow)}</span>
            <span className={yellowDiff == null ? 'text-slate-400' : yellowDiff >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
              {yellowDiff != null && yellowPct != null ? `${yellowDiff >= 0 ? '+' : ''}${fmt(yellowDiff)} (${yellowPct >= 0 ? '+' : ''}${yellowPct.toFixed(2)}%)` : '—'}
            </span>
          </div>
          {wickHint && <p className="text-[10.5px] font-medium text-sky-300">• {wickHint}</p>}
        </div>
      )}
    </div>
  )
})

type Colors = { up: string; down: string }
type Point = (bar: Candle, values: Values, colors: Colors) => { time: UTCTimestamp }
interface Binding {
  write(candles: Candle[], values: Values, colors: Colors, from: number | null): void
  remove(): void
  tint?(colors: Colors): void
  setColor?(color: string): void
  setTrigger?(price?: number | null): void
  setCost?(price?: number | null): void
  setOverlay?(overlay: ChartOverlay | null, candles: Candle[]): void
  coordinate?(price: number): number | null
  colored?: boolean
}
interface BindingSpec {
  create: () => Binding
  color?: string
}

function bind<T extends ReturnType<Point>>(series: { setData(data: T[]): void; update(data: T): void }, point: (bar: Candle, values: Values, colors: Colors) => T, remove: () => void): Binding {
  return {
    write(candles, values, colors, from) {
      if (from == null) series.setData(candles.map(bar => point(bar, values, colors)))
      else for (let i = from; i < candles.length; i++) series.update(point(candles[i], values, colors))
    },
    remove,
  }
}

const indicatorOptions = { priceLineVisible: false, lastValueVisible: false } as const
function createBindings(chart: IChartApi, kind: PaneKind, shown: ReadonlySet<Toggle>, theme: 'dark' | 'light' | undefined, overlayFocus: OverlayFocusMode) {
  const factories = new Map<string, BindingSpec>()
  function line(id: string, color: string, get: (values: Values, time: number) => number | undefined, rsi = false, lineWidth: 1 | 2 = 1) {
    factories.set(id, {
      color,
      create: () => {
        const api = chart.addLineSeries({ ...indicatorOptions, color, lineWidth })
        if (rsi) {
          api.applyOptions({ autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) })
          for (const level of [30, 70]) api.createPriceLine({ price: level, color: '#64748b', lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: true })
        }
        return {
          ...bind(api, ({ time }, values) => ({ time: stamp(time), value: get(values, time) }), () => chart.removeSeries(api)),
          setColor: next => api.applyOptions({ color: next }),
        }
      },
    })
  }
  if (kind === 'price') {
    factories.set('price', { create: () => {
      const api = chart.addCandlestickSeries({ borderVisible: false })
      let triggerLine: IPriceLine | null = null
      let costLine: IPriceLine | null = null
      let overlayLines: IPriceLine[] = []
      return {
        ...bind(api, bar => ({ time: stamp(bar.time), open: bar.open, high: bar.high, low: bar.low, close: bar.close }), () => chart.removeSeries(api)),
        tint: ({ up, down }) => api.applyOptions({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down }),
        coordinate: price => api.priceToCoordinate(price),
        setTrigger: (price) => {
          if (triggerLine) { api.removePriceLine(triggerLine); triggerLine = null }
          if (price != null && Number.isFinite(price)) {
            triggerLine = api.createPriceLine({
              price,
              color: '#0a84ff',
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
            })
          }
        },
        setCost: (price) => {
          if (costLine) { api.removePriceLine(costLine); costLine = null }
          if (price != null && Number.isFinite(price) && price > 0) {
            costLine = api.createPriceLine({
              price,
              color: '#f59e0b',
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
            })
          }
        },
        setOverlay: (overlay, bars) => {
          for (const lineApi of overlayLines) api.removePriceLine(lineApi)
          overlayLines = []
          if (!overlay || !bars.length) {
            api.setMarkers([])
            return
          }
          const barTimes = new Set(bars.map(b => b.time))
          const markers: SeriesMarker<Time>[] = overlay.markers
            .filter(m => barTimes.has(m.time))
            .sort((a, b) => a.time - b.time)
            .map(m => ({
              time: stamp(m.time),
              position: m.position,
              shape: m.shape,
              color: m.color,
              text: m.text,
            }))
          api.setMarkers(markers)
          for (const pl of overlay.priceLines) {
            if (!Number.isFinite(pl.price) || pl.price <= 0) continue
            const lineStyle = pl.style === 'solid' ? LineStyle.Solid : pl.style === 'dotted' ? LineStyle.Dotted : LineStyle.Dashed
            overlayLines.push(api.createPriceLine({
              price: pl.price,
              color: pl.color,
              lineWidth: 1,
              lineStyle,
              axisLabelVisible: true,
              title: pl.title,
            }))
          }
        },
      }
    } })
    const defenseOn = shown.has('知行双线')
    // 开启知行双线时按焦点模式淡化次要叠加层，避免多条均线和防线视觉缠绕。
    const maAlpha = defenseOn && overlayFocus === 'dim-ma' ? '59' : ''
    const defenseAlpha = defenseOn && overlayFocus === 'dim-defense' ? '66' : ''
    periods.forEach((period, i) => { if (shown.has(`MA${period}`)) line(`MA${period}`, `${maColors[i]}${maAlpha}`, (values, time) => values.sma[i].get(time)) })
    if (shown.has('BOLL')) {
      for (const band of ['upper', 'middle', 'lower'] as const) line(band, `${band === 'middle' ? '#93c5fd' : '#818cf8'}${maAlpha}`, (values, time) => values.boll.get(time)?.[band])
    }
    if (shown.has('知行双线')) {
      const whiteColor = theme === 'light' ? '#0f172a' : '#f8fafc'
      const yellowColor = theme === 'light' ? '#d97706' : '#facc15'
      line('defense_white', `${whiteColor}${defenseAlpha}`, (values, time) => values.defense.get(time)?.white, false, 2)
      line('defense_yellow', `${yellowColor}${defenseAlpha}`, (values, time) => values.defense.get(time)?.yellow, false, 2)
    }
    if (shown.has('成交量')) factories.set('volume', { create: () => {
      const api = chart.addHistogramSeries({ ...indicatorOptions, priceFormat: { type: 'volume' }, priceScaleId: '' })
      api.priceScale().applyOptions({ scaleMargins: { top: .82, bottom: 0 } })
      return { ...bind(api, (bar, _, { up, down }) => ({ time: stamp(bar.time), value: bar.volume ?? undefined, color: `${bar.close >= bar.open ? up : down}66` }), () => chart.removeSeries(api)), colored: true }
    } })
  } else if (kind === 'macd') {
    factories.set('histogram', { create: () => {
      const api = chart.addHistogramSeries(indicatorOptions)
      return { ...bind(api, ({ time }, values, { up, down }) => {
        const value = values.macd.get(time)?.histogram
        return { time: stamp(time), value, color: `${(value ?? 0) >= 0 ? up : down}99` }
      }, () => chart.removeSeries(api)), colored: true }
    } })
    line('dif', '#38bdf8', (values, time) => values.macd.get(time)?.dif)
    line('dea', '#fbbf24', (values, time) => values.macd.get(time)?.dea)
  } else line('rsi', '#c084fc', (values, time) => values.rsi.get(time), true)
  return factories
}

interface Pane {
  chart: IChartApi
  bindings: Map<string, Binding>
  expectedRange?: LogicalRange
  axis?: string
}

function sameRange(a: LogicalRange, b: LogicalRange) {
  return Math.abs(a.from - b.from) < .01 && Math.abs(a.to - b.to) < .01
}

function useChartPane(ref: RefObject<HTMLDivElement>, visible: boolean, kind: PaneKind,
  panes: Map<PaneKind, Pane>, hover: HoverStore, syncStore?: ChartSyncStore) {
  useLayoutEffect(() => {
    const node = ref.current
    if (!visible || !node) return
    const sourceId = `main:${kind}`
    const chart = createChart(node, {
      width: Math.max(1, node.clientWidth), height: Math.max(1, node.clientHeight),
      layout: { fontSize: 11, attributionLogo: kind === 'price' },
      rightPriceScale: { minimumWidth: 78 },
      crosshair: { mode: CrosshairMode.Normal },
      timeScale: { secondsVisible: false, shiftVisibleRangeOnNewBar: false },
    })
    const pane: Pane = { chart, bindings: new Map() }
    panes.set(kind, pane)
    const timeScale = chart.timeScale()
    const onRange = (range: LogicalRange | null) => {
      const expected = pane.expectedRange
      pane.expectedRange = undefined
      if (!range || (expected && sameRange(range, expected))) return
      panes.forEach(other => { if (other !== pane) setRange(other, range) })
      syncStore?.publishRange(sourceId, range)
    }
    const onCrosshair = (event: MouseEventParams) => {
      if (typeof event.time === 'number') {
        hover.move(event.time, event.point?.x, event.point?.y)
        syncStore?.publishHover(sourceId, event.time)
      } else {
        hover.move(undefined, undefined, undefined)
        syncStore?.publishHover(sourceId, undefined)
      }
    }
    const onClick = (event: MouseEventParams) => {
      if (kind !== 'price') return
      hover.togglePin(typeof event.time === 'number' ? event.time : undefined, event.point?.x, event.point?.y)
    }
    timeScale.subscribeVisibleLogicalRangeChange(onRange)
    chart.subscribeCrosshairMove(onCrosshair)
    chart.subscribeClick(onClick)
    const unsubscribeSync = syncStore?.subscribeRange(event => {
      if (event.source === sourceId) return
      setRange(pane, event.range)
    })
    const observer = new ResizeObserver(() => {
      if (node.clientWidth && node.clientHeight) chart.resize(node.clientWidth, node.clientHeight)
    })
    observer.observe(node)
    return () => {
      observer.disconnect()
      unsubscribeSync?.()
      timeScale.unsubscribeVisibleLogicalRangeChange(onRange)
      chart.unsubscribeCrosshairMove(onCrosshair)
      chart.unsubscribeClick(onClick)
      syncStore?.publishHover(sourceId, undefined)
      panes.delete(kind)
      chart.remove()
      hover.reset()
    }
  }, [ref, visible, kind, panes, hover, syncStore])
}

function setRange(pane: Pane, range: LogicalRange) {
  const scale = pane.chart.timeScale(), current = scale.getVisibleLogicalRange()
  if (current && sameRange(current, range) && !pane.expectedRange) return
  pane.expectedRange = range
  scale.setVisibleLogicalRange(range)
}

function indexAt(candles: Candle[], time: number) {
  let left = 0, right = candles.length - 1
  while (left < right) {
    const mid = (left + right) >>> 1
    if (candles[mid].time < time) left = mid + 1
    else right = mid
  }
  return left
}

function initialRange(length: number): LogicalRange {
  return { from: Math.max(0, length - 100), to: length + 2 } as LogicalRange
}

export default memo(function StockChart({ series, interval, setInterval, scheme, theme, timeZone = 'et', triggerPrice, costPrice, defenseEval, overlay, onClearOverlay, onIndicatorsChange, privacyMode = false, onTogglePrivacy, syncStore, error }: Props) {
  const [shown, setShown] = useState<ReadonlySet<Toggle>>(() => new Set(['MA5', 'MA20', '成交量']))
  const [overlayFocus, setOverlayFocus] = useState<OverlayFocusMode>(() => {
    try {
      const saved = localStorage.getItem('screener_chart_overlay_focus')
      return overlayFocusOrder.includes(saved as OverlayFocusMode) ? (saved as OverlayFocusMode) : 'dim-ma'
    } catch { return 'dim-ma' }
  })
  const [showReadout, setShowReadout] = useState<boolean>(() => {
    try { return localStorage.getItem('screener_chart_readout') !== '0' } catch { return true }
  })
  const [showReadoutMenu, setShowReadoutMenu] = useState(false)
  const [peeking, setPeeking] = useState(false)
  useEffect(() => {
    if (!privacyMode) setPeeking(false)
  }, [privacyMode])
  useEffect(() => {
    if (!peeking) return
    // 全局监听松手与窗口失焦，防止按住查看期间指针移出按钮或切换窗口后无法恢复遮罩。
    const endPeek = () => setPeeking(false)
    window.addEventListener('pointerup', endPeek)
    window.addEventListener('pointercancel', endPeek)
    window.addEventListener('blur', endPeek)
    return () => {
      window.removeEventListener('pointerup', endPeek)
      window.removeEventListener('pointercancel', endPeek)
      window.removeEventListener('blur', endPeek)
    }
  }, [peeking])
  const chartVeiled = Boolean(privacyMode && !peeking)
  const [hover] = useState(createHoverStore)
  const [levelPositions, setLevelPositions] = useState<{ cost: number | null; trigger: number | null }>({ cost: null, trigger: null })
  const [panes] = useState(() => new Map<PaneKind, Pane>())
  const main = useRef<HTMLDivElement>(null), macdPane = useRef<HTMLDivElement>(null), rsiPane = useRef<HTMLDivElement>(null)
  const previous = useRef<{ candles: Candle[]; key: string; scheme: Props['scheme'] }>()
  const candles = series?.candles ?? empty
  const source = series?.source
  const key = series ? `${candleKey(series)}/${source}` : ''
  const lookup = useMemo(() => new Map(candles.map(bar => [bar.time, bar])), [candles])
  const prevLookup = useMemo(() => {
    const map = new Map<number, Candle>()
    for (let i = 1; i < candles.length; i++) map.set(candles[i].time, candles[i - 1])
    return map
  }, [candles])
  const values = useMemo(() => chartValues(candles, shown), [candles, shown])
  // 隐藏的副图宽度为零，提前同步其时间轴会把主图压缩到右侧。
  const showMACD = candles.length > 0 && shown.has('MACD'), showRSI = candles.length > 0 && shown.has('RSI')
  const lastClose = candles.at(-1)?.close ?? 0
  const visibleTrigger = candles.length && triggerPrice != null && Number.isFinite(triggerPrice) && lastClose > 0 && Math.abs(triggerPrice - lastClose) / lastClose <= 0.12 ? triggerPrice : null
  const visibleCost = candles.length && costPrice != null && Number.isFinite(costPrice) && costPrice > 0 ? costPrice : null

  useChartPane(main, true, 'price', panes, hover, syncStore)
  useChartPane(macdPane, showMACD, 'macd', panes, hover, syncStore)
  useChartPane(rsiPane, showRSI, 'rsi', panes, hover, syncStore)

  useLayoutEffect(() => {
    if (!main.current) return
    const light = theme === 'light'
    // 图表渲染在画布中，读取页面的深色配色以便与旁边的价格标签对齐。
    const colors = getComputedStyle(main.current)
    const background = light ? '#ffffff' : colors.getPropertyValue('--terminal-chart').trim()
    const textColor = light ? '#667382' : colors.getPropertyValue('--terminal-muted').trim()
    const borderColor = light ? '#e3e7ea' : colors.getPropertyValue('--terminal-border').trim()
    const grid = { color: light ? '#edf0f2' : colors.getPropertyValue('--terminal-chart-grid').trim(), style: theme ? LineStyle.Dashed : LineStyle.Solid }
    panes.forEach(pane => pane.chart.applyOptions({
      layout: { background: { type: ColorType.Solid, color: background }, textColor },
      grid: { vertLines: grid, horzLines: grid },
      rightPriceScale: { borderColor },
      timeScale: { borderColor },
    }))
  }, [theme, panes, showMACD, showRSI])

  useLayoutEffect(() => {
    const before = previous.current
    const sameKey = before?.key === key
    if (!sameKey) { hover.reset(); syncStore?.reset() }
    const newData = !before || before.candles !== candles || !sameKey
    const directionChanged = before?.scheme !== scheme
    const colors = scheme === 'us' ? { up: '#30d158', down: '#ff453a' } : { up: '#ff453a', down: '#30d158' }
    const from = sameKey && newData ? incrementalStart(before.candles, candles) : null
    const oldRange = panes.get('price')?.chart.timeScale().getVisibleLogicalRange()
    const bottom = showRSI ? 'rsi' : showMACD ? 'macd' : 'price'
    const timeFormatter = chartTimes[timeZone]
    const dateFormatter = chartDates[timeZone]
    const dailyLabel = (time: Time) => source === 'mock' ? new Date(Number(time) * 1000).toISOString().slice(0, 10) : dateFormatter.format(Number(time) * 1000)
    const axisKey = `${interval}/${source}/${bottom}/${timeZone}`
    panes.forEach((pane, kind) => {
      if (pane.axis !== axisKey) {
        pane.chart.applyOptions({
          localization: { timeFormatter: (time: Time) => interval === '1d' ? dailyLabel(time) : timeFormatter.format(Number(time) * 1000) },
          timeScale: { timeVisible: interval !== '1d', visible: kind === bottom,
            tickMarkFormatter: (time: Time, type: number) => interval === '1d' || type < 3 ? dailyLabel(time).slice(5) : timeFormatter.format(Number(time) * 1000).split(' ').at(-1) ?? '' },
        })
        pane.axis = axisKey
      }
      const factories = createBindings(pane.chart, kind, shown, theme, overlayFocus)
      pane.bindings.forEach((binding, id) => {
        if (!factories.has(id)) { binding.remove(); pane.bindings.delete(id) }
      })
      factories.forEach((spec, id) => {
        const existing = pane.bindings.get(id)
        const binding = existing ?? spec.create()
        if (!existing) pane.bindings.set(id, binding)
        // 切换主题或透明度层级时原地更新颜色，避免重建 series 导致图表闪烁。
        if (existing && spec.color) binding.setColor?.(spec.color)
        if (!existing || directionChanged) binding.tint?.(colors)
        if (!existing || (directionChanged && binding.colored)) binding.write(candles, values, colors, null)
        else if (newData) binding.write(candles, values, colors, from)
      })
    })
    // Every pane has the same timestamps (including indicator warm-up whitespace).
    // Anchor a replaced history to a visible candle so dropped/prepended bars don't jump the viewport.
    if (candles.length) {
      let target = sameKey && oldRange ? oldRange : initialRange(candles.length)
      if (sameKey && oldRange && newData && from == null && before.candles.length) {
        const anchor = Math.max(0, Math.min(before.candles.length - 1, Math.floor(oldRange.to)))
        const shift = indexAt(candles, before.candles[anchor].time) - anchor
        target = { from: oldRange.from + shift, to: oldRange.to + shift } as LogicalRange
      }
      panes.forEach(pane => setRange(pane, target))
      syncStore?.publishRange('main:price', target)
    }
    const activeOverlay = overlay && series && overlay.symbol === series.symbol && overlay.interval === interval ? overlay : null
    panes.get('price')?.bindings.get('price')?.setTrigger?.(visibleTrigger)
    panes.get('price')?.bindings.get('price')?.setCost?.(visibleCost)
    panes.get('price')?.bindings.get('price')?.setOverlay?.(activeOverlay, candles)
    previous.current = { key, candles, scheme }
  }, [candles, costPrice, hover, interval, key, overlay, overlayFocus, panes, scheme, series, showMACD, showRSI, shown, source, syncStore, theme, timeZone, triggerPrice, values])

  useLayoutEffect(() => {
    const node = main.current
    const pane = panes.get('price')
    if (!node || !pane) return
    let frame = 0
    const update = () => {
      frame = 0
      const coordinate = pane.bindings.get('price')?.coordinate
      const position = (price: number | null) => {
        const y = price == null ? null : coordinate?.(price) ?? null
        return y != null && y >= 10 && y <= node.clientHeight - 10 ? y : null
      }
      const cost = position(visibleCost), trigger = position(visibleTrigger)
      setLevelPositions(previous => previous.cost === cost && previous.trigger === trigger ? previous : { cost, trigger })
    }
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update) }
    const observer = new ResizeObserver(schedule)
    observer.observe(node)
    pane.chart.timeScale().subscribeVisibleLogicalRangeChange(schedule)
    node.addEventListener('pointermove', schedule)
    node.addEventListener('pointerup', schedule)
    node.addEventListener('wheel', schedule, { passive: true })
    schedule()
    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      pane.chart.timeScale().unsubscribeVisibleLogicalRangeChange(schedule)
      node.removeEventListener('pointermove', schedule)
      node.removeEventListener('pointerup', schedule)
      node.removeEventListener('wheel', schedule)
    }
  }, [candles, panes, visibleCost, visibleTrigger])

  return <section className="panel chart-panel overflow-hidden">
    <div className="panel-title"><ChartCandlestick size={16} /> K 线图
      <div className="chart-segments" role="group" aria-label="K 线周期">
        {intervals.map(value => <button key={value} aria-pressed={interval === value} onClick={() => setInterval(value)}>{value}</button>)}
      </div>
      <span className="ml-auto flex items-center gap-2 text-xs font-normal text-slate-400">
        <span>{source ? sourceNames[source] : '等待数据'} · {timeZones[timeZone].label}</span>
        <span className="relative">
          <button
            type="button"
            className="icon"
            aria-label="信息条显示设置"
            title="信息条显示设置"
            onClick={() => setShowReadoutMenu(open => !open)}
          >
            <Settings2 size={14} />
          </button>
          {showReadoutMenu && (
            <div className="absolute right-0 top-7 z-20 w-44 rounded-xl border border-white/15 bg-[#202023]/95 p-2.5 text-xs text-slate-200 shadow-xl backdrop-blur">
              <label className="flex cursor-pointer items-center gap-2 py-1">
                <input
                  type="checkbox"
                  checked={showReadout}
                  onChange={e => {
                    const next = e.target.checked
                    setShowReadout(next)
                    try { localStorage.setItem('screener_chart_readout', next ? '1' : '0') } catch { /* 忽略存储异常 */ }
                  }}
                />
                <span>显示顶部 OHLCV 信息条</span>
              </label>
            </div>
          )}
        </span>
      </span>
    </div>
    <div className="chart-toolbar">
      {groups.map(({ label, items }) => <div key={label} className="chart-tool-group" role="group" aria-label={label}>
        <span className="chart-tool-label" aria-hidden="true">{label}</span>
        {items.map(toggle => {
          const lineColor = maColorMap[toggle]
          const active = shown.has(toggle)
          return <label
            key={toggle}
            className="indicator-chip"
            style={lineColor && active ? { backgroundColor: `${lineColor}26`, borderColor: `${lineColor}99`, color: lineColor } : undefined}
          >
            <input className="sr-only" type="checkbox" checked={active} onChange={() => setShown(current => {
              const next = new Set(current)
              if (next.has(toggle)) next.delete(toggle)
              else next.add(toggle)
              onIndicatorsChange?.([...next])
              return next
            })} />
            {toggle === '知行双线' ? (
              <span className="inline-flex items-center -space-x-0.5" aria-hidden="true">
                <i className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: theme === 'light' ? '#0f172a' : '#f8fafc' }} />
                <i className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: theme === 'light' ? '#d97706' : '#facc15' }} />
              </span>
            ) : lineColor && <i className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: lineColor }} />}
            <span>{toggleLabels[toggle] ?? toggle}</span>
          </label>
        })}
        {label === '叠加' && shown.has('知行双线') && (
          <button
            type="button"
            className="indicator-chip"
            title="切换知行双线与均线的透明度层级"
            onClick={() => setOverlayFocus(curr => {
              const next = overlayFocusOrder[(overlayFocusOrder.indexOf(curr) + 1) % overlayFocusOrder.length]
              try { localStorage.setItem('screener_chart_overlay_focus', next) } catch { /* 忽略存储异常 */ }
              return next
            })}
          >
            <span>透明：{overlayFocusLabels[overlayFocus]}</span>
          </button>
        )}
      </div>)}
    </div>
    {showReadout && <ChartReadout lookup={lookup} prevLookup={prevLookup} latest={candles.at(-1)} shown={shown} values={values} hover={hover} theme={theme} overlayFocus={overlayFocus} defenseEval={defenseEval} interval={interval} timeZone={timeZone} source={source} />}
    {overlay && series && overlay.symbol === series.symbol && overlay.interval === interval && (
      <div className="flex flex-wrap items-center gap-2 border-b border-white/[0.08] bg-[#594796]/15 px-3 py-1.5 text-xs text-slate-200">
        <span className="rounded-full border border-[#beb3ff]/40 bg-[#beb3ff]/15 px-2 py-0.5 text-[11px] font-medium text-[#d8d0ff]">规则叠加</span>
        <span className="min-w-0 flex-1 truncate">{overlay.label}（仅参考，非成交价）</span>
        {onClearOverlay && (
          <button type="button" className="inline-flex items-center gap-1 rounded-lg border border-white/15 px-2 py-0.5 text-[11px] hover:bg-white/10" onClick={onClearOverlay}>
            <X size={12} /> 清除叠加
          </button>
        )}
      </div>
    )}
    {error && <div className="chart-error">K 线请求失败：{error}</div>}
    <div className="relative">
      <div className={chartVeiled ? 'chart-privacy-blurred' : undefined} aria-hidden={chartVeiled || undefined}>
        <div className="relative">
          <div ref={main} className={`chart-main chart-with-labels ${candles.length ? '' : 'invisible'}`} />
          {candles.length > 0 && !chartVeiled && (
            <BarInspectorTooltip
              lookup={lookup}
              prevLookup={prevLookup}
              shown={shown}
              values={values}
              hover={hover}
              interval={interval}
              timeZone={timeZone}
              source={source}
              containerRef={main}
            />
          )}
          <div className="chart-level-rail" aria-label="价格线说明">
            {levelPositions.cost != null && <span className="chart-level-label cost" style={{ top: levelPositions.cost }}>持仓成本</span>}
            {levelPositions.trigger != null && <span className="chart-level-label trigger" style={{ top: levelPositions.trigger }}>临界交叉</span>}
          </div>
          {!candles.length && <div className="absolute inset-0 grid place-items-center text-sm text-slate-400">{error ? '暂无 K 线数据' : '载入 K 线…'}</div>}
        </div>
        {showMACD && <div><div className="chart-pane-title">MACD(12,26,9)</div><div ref={macdPane} className="chart-subpane chart-with-labels" /></div>}
        {showRSI && <div><div className="chart-pane-title">RSI(14) · 70 超买 / 30 超卖</div><div ref={rsiPane} className="chart-subpane chart-with-labels" /></div>}
      </div>
      {privacyMode && (
        <div className="chart-privacy-veil" data-peeking={peeking ? 'true' : undefined}>
          <div className="chart-privacy-card">
            <EyeOff size={20} className="mx-auto mb-1.5 text-slate-300" aria-hidden="true" />
            <p className="text-sm font-semibold text-slate-100">主图已磨砂遮盖</p>
            <p className="mt-1 text-xs text-slate-400">公共场合防窥中 · Alt+P 快速切换</p>
            <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
              <button
                type="button"
                className="button"
                onPointerDown={e => { e.preventDefault(); setPeeking(true) }}
                onKeyDown={e => {
                  if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
                    e.preventDefault()
                    setPeeking(true)
                  }
                }}
                onKeyUp={e => {
                  if (e.key === ' ' || e.key === 'Enter') setPeeking(false)
                }}
              >
                <Eye size={14} /> 按住临时查看
              </button>
              {onTogglePrivacy && (
                <button type="button" className="button" onClick={onTogglePrivacy}>
                  退出防窥
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  </section>
})
