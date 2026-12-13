import { memo, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type RefObject } from 'react'
import { ColorType, CrosshairMode, LineStyle, createChart, type IChartApi, type IPriceLine, type LogicalRange, type MouseEventParams, type Time, type UTCTimestamp } from 'lightweight-charts'
import { ChartCandlestick } from 'lucide-react'
import { fmt, sourceNames, timeZones, type Candle, type CandleSeries, type Interval, type Settings, type TimeZoneMode } from '../api'
import { calcBOLL, calcMACD, calcRSI, calcSMA } from '../utils/indicators'
import { candleKey, incrementalStart } from '../utils/marketUpdates'

const periods = [5, 10, 20, 60] as const
const maColors = ['#fbbf24', '#a78bfa', '#38bdf8', '#fb923c']
const intervals: Interval[] = ['1m', '5m', '15m', '1h', '1d']
const groups = [
  { label: '叠加', items: ['MA5', 'MA10', 'MA20', 'MA60', 'BOLL'] },
  { label: '量能 / 副图', items: ['成交量', 'MACD', 'RSI'] },
] as const
type Toggle = (typeof groups)[number]['items'][number]
const maColorMap: Partial<Record<Toggle, string>> = Object.fromEntries(periods.map((p, i) => [`MA${p}` as Toggle, maColors[i]]))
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
  onIndicatorsChange?: (items: string[]) => void; error: string;
}

function createHoverStore() {
  let time: number | undefined, pending: number | undefined, frame = 0
  const listeners = new Set<() => void>()
  function publish(value?: number) {
    if (time === value) return
    time = value
    listeners.forEach(listener => listener())
  }
  return {
    get: () => time,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener) } },
    move(value?: number) {
      pending = value
      if (frame || time === value) return
      frame = requestAnimationFrame(() => { frame = 0; publish(pending) })
    },
    reset() { cancelAnimationFrame(frame); frame = 0; publish(undefined) },
  }
}

type HoverStore = ReturnType<typeof createHoverStore>

function chartValues(candles: Candle[], shown: ReadonlySet<Toggle>) {
  return {
    sma: periods.map(period => new Map(shown.has(`MA${period}`) ? calcSMA(candles, period).map(p => [p.time, p.value]) : [])),
    boll: new Map(shown.has('BOLL') ? calcBOLL(candles).map(p => [p.time, p]) : []),
    macd: new Map(shown.has('MACD') ? calcMACD(candles).map(p => [p.time, p]) : []),
    rsi: new Map(shown.has('RSI') ? calcRSI(candles).map(p => [p.time, p.value]) : []),
  }
}

type Values = ReturnType<typeof chartValues>
const ChartReadout = memo(function ChartReadout({ lookup, latest, shown, values, hover }: {
  lookup: Map<number, Candle>; latest?: Candle; shown: ReadonlySet<Toggle>; values: Values; hover: HoverStore;
}) {
  const time = useSyncExternalStore(hover.subscribe, hover.get)
  const bar = (time == null ? undefined : lookup.get(time)) ?? latest
  const boll = bar && values.boll.get(bar.time), macd = bar && values.macd.get(bar.time)
  return <div className="chart-readout">
    <div className="chart-readout-row">{bar ? [
      ['O', fmt(bar.open)], ['H', fmt(bar.high)], ['L', fmt(bar.low)], ['C', fmt(bar.close)], ['V', fmt(bar.volume, 0)],
    ].map(([label, value]) => <span key={label}><b>{label}</b> {value}</span>) : <span>OHLCV —</span>}</div>
    <div className="chart-readout-row chart-indicator-values" hidden={shown.size === 0 || (shown.size === 1 && shown.has('成交量'))}>
      {periods.map((period, i) => shown.has(`MA${period}`) && <span key={period} style={{ color: maColors[i] }}>MA{period} {fmt(bar && values.sma[i].get(bar.time))}</span>)}
      {shown.has('BOLL') && <span>BOLL 上 {fmt(boll?.upper)} / 中 {fmt(boll?.middle)} / 下 {fmt(boll?.lower)}</span>}
      {shown.has('MACD') && <span>DIF {fmt(macd?.dif, 3)} · DEA {fmt(macd?.dea, 3)} · 柱 {fmt(macd?.histogram, 3)}</span>}
      {shown.has('RSI') && <span>RSI {fmt(bar && values.rsi.get(bar.time))}</span>}
    </div>
  </div>
})

type Colors = { up: string; down: string }
type Point = (bar: Candle, values: Values, colors: Colors) => { time: UTCTimestamp }
interface Binding {
  write(candles: Candle[], values: Values, colors: Colors, from: number | null): void
  remove(): void
  tint?(colors: Colors): void
  setTrigger?(price?: number | null): void
  setCost?(price?: number | null): void
  coordinate?(price: number): number | null
  colored?: boolean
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
function createBindings(chart: IChartApi, kind: PaneKind, shown: ReadonlySet<Toggle>) {
  const factories = new Map<string, () => Binding>()
  function line(id: string, color: string, get: (values: Values, time: number) => number | undefined, rsi = false) {
    factories.set(id, () => {
      const api = chart.addLineSeries({ ...indicatorOptions, color, lineWidth: 1 })
      if (rsi) {
        api.applyOptions({ autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) })
        for (const level of [30, 70]) api.createPriceLine({ price: level, color: '#64748b', lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: true })
      }
      return bind(api, ({ time }, values) => ({ time: stamp(time), value: get(values, time) }), () => chart.removeSeries(api))
    })
  }
  if (kind === 'price') {
    factories.set('price', () => {
      const api = chart.addCandlestickSeries({ borderVisible: false })
      let triggerLine: IPriceLine | null = null
      let costLine: IPriceLine | null = null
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
      }
    })
    periods.forEach((period, i) => { if (shown.has(`MA${period}`)) line(`MA${period}`, maColors[i], (values, time) => values.sma[i].get(time)) })
    if (shown.has('BOLL')) {
      for (const band of ['upper', 'middle', 'lower'] as const) line(band, band === 'middle' ? '#93c5fd' : '#818cf8', (values, time) => values.boll.get(time)?.[band])
    }
    if (shown.has('成交量')) factories.set('volume', () => {
      const api = chart.addHistogramSeries({ ...indicatorOptions, priceFormat: { type: 'volume' }, priceScaleId: '' })
      api.priceScale().applyOptions({ scaleMargins: { top: .82, bottom: 0 } })
      return { ...bind(api, (bar, _, { up, down }) => ({ time: stamp(bar.time), value: bar.volume ?? undefined, color: `${bar.close >= bar.open ? up : down}66` }), () => chart.removeSeries(api)), colored: true }
    })
  } else if (kind === 'macd') {
    factories.set('histogram', () => {
      const api = chart.addHistogramSeries(indicatorOptions)
      return { ...bind(api, ({ time }, values, { up, down }) => {
        const value = values.macd.get(time)?.histogram
        return { time: stamp(time), value, color: `${(value ?? 0) >= 0 ? up : down}99` }
      }, () => chart.removeSeries(api)), colored: true }
    })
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
  panes: Map<PaneKind, Pane>, hover: HoverStore) {
  useLayoutEffect(() => {
    const node = ref.current
    if (!visible || !node) return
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
    }
    const onCrosshair = (event: MouseEventParams) => hover.move(typeof event.time === 'number' ? event.time : undefined)
    timeScale.subscribeVisibleLogicalRangeChange(onRange)
    chart.subscribeCrosshairMove(onCrosshair)
    const observer = new ResizeObserver(() => {
      if (node.clientWidth && node.clientHeight) chart.resize(node.clientWidth, node.clientHeight)
    })
    observer.observe(node)
    return () => {
      observer.disconnect()
      timeScale.unsubscribeVisibleLogicalRangeChange(onRange)
      chart.unsubscribeCrosshairMove(onCrosshair)
      panes.delete(kind)
      chart.remove()
      hover.reset()
    }
  }, [ref, visible, kind, panes, hover])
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

export default memo(function StockChart({ series, interval, setInterval, scheme, theme, timeZone = 'et', triggerPrice, costPrice, onIndicatorsChange, error }: Props) {
  const [shown, setShown] = useState<ReadonlySet<Toggle>>(() => new Set(['MA5', 'MA20', '成交量', 'MACD']))
  const [hover] = useState(createHoverStore)
  const [levelPositions, setLevelPositions] = useState<{ cost: number | null; trigger: number | null }>({ cost: null, trigger: null })
  const [panes] = useState(() => new Map<PaneKind, Pane>())
  const main = useRef<HTMLDivElement>(null), macdPane = useRef<HTMLDivElement>(null), rsiPane = useRef<HTMLDivElement>(null)
  const previous = useRef<{ candles: Candle[]; key: string; scheme: Props['scheme'] }>()
  const candles = series?.candles ?? empty
  const source = series?.source
  const key = series ? `${candleKey(series)}/${source}` : ''
  const lookup = useMemo(() => new Map(candles.map(bar => [bar.time, bar])), [candles])
  const values = useMemo(() => chartValues(candles, shown), [candles, shown])
  // 隐藏的副图宽度为零，提前同步其时间轴会把主图压缩到右侧。
  const showMACD = candles.length > 0 && shown.has('MACD'), showRSI = candles.length > 0 && shown.has('RSI')
  const lastClose = candles.at(-1)?.close ?? 0
  const visibleTrigger = candles.length && triggerPrice != null && Number.isFinite(triggerPrice) && lastClose > 0 && Math.abs(triggerPrice - lastClose) / lastClose <= 0.12 ? triggerPrice : null
  const visibleCost = candles.length && costPrice != null && Number.isFinite(costPrice) && costPrice > 0 ? costPrice : null

  useChartPane(main, true, 'price', panes, hover)
  useChartPane(macdPane, showMACD, 'macd', panes, hover)
  useChartPane(rsiPane, showRSI, 'rsi', panes, hover)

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
    if (!sameKey) hover.reset()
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
      const factories = createBindings(pane.chart, kind, shown)
      pane.bindings.forEach((binding, id) => {
        if (!factories.has(id)) { binding.remove(); pane.bindings.delete(id) }
      })
      factories.forEach((create, id) => {
        const existing = pane.bindings.get(id)
        const binding = existing ?? create()
        if (!existing) pane.bindings.set(id, binding)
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
    }
    panes.get('price')?.bindings.get('price')?.setTrigger?.(visibleTrigger)
    panes.get('price')?.bindings.get('price')?.setCost?.(visibleCost)
    previous.current = { key, candles, scheme }
  }, [candles, costPrice, hover, interval, key, panes, scheme, showMACD, showRSI, shown, source, timeZone, triggerPrice, values])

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
      <span className="ml-auto text-xs font-normal text-slate-400">{source ? sourceNames[source] : '等待数据'} · {timeZones[timeZone].label}</span>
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
            {lineColor && <i className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: lineColor }} />}
            <span>{toggleLabels[toggle] ?? toggle}</span>
          </label>
        })}
      </div>)}
    </div>
    <ChartReadout lookup={lookup} latest={candles.at(-1)} shown={shown} values={values} hover={hover} />
    {error && <div className="chart-error">K 线请求失败：{error}</div>}
    <div className="relative">
      <div ref={main} className={`chart-main chart-with-labels ${candles.length ? '' : 'invisible'}`} />
      <div className="chart-level-rail" aria-label="价格线说明">
        {levelPositions.cost != null && <span className="chart-level-label cost" style={{ top: levelPositions.cost }}>持仓成本</span>}
        {levelPositions.trigger != null && <span className="chart-level-label trigger" style={{ top: levelPositions.trigger }}>临界交叉</span>}
      </div>
      {!candles.length && <div className="absolute inset-0 grid place-items-center text-sm text-slate-400">{error ? '暂无 K 线数据' : '载入 K 线…'}</div>}
    </div>
    {showMACD && <div><div className="chart-pane-title">MACD(12,26,9)</div><div ref={macdPane} className="chart-subpane chart-with-labels" /></div>}
    {showRSI && <div><div className="chart-pane-title">RSI(14) · 70 超买 / 30 超卖</div><div ref={rsiPane} className="chart-subpane chart-with-labels" /></div>}
  </section>
})
