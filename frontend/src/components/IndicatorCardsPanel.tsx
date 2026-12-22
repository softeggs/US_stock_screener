import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LogicalRange,
  type MouseEventParams,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts'
import { Activity, BarChart3, ChevronDown, ChevronUp, Gauge, TrendingUp, Waves } from 'lucide-react'
import { fmt, timeZones, type Candle, type CandleSeries, type Interval, type Settings, type TimeZoneMode } from '../api'
import type { ChartSyncStore } from '../utils/chartSync'
import {
  calcBOLL,
  calcKDJ,
  calcMACD,
  calcRSI,
  calcVOL,
  formatVolume,
  type KDJPoint,
  type VolPoint,
} from '../utils/indicators'
import { candleKey } from '../utils/marketUpdates'

export type IndicatorId = 'VOL' | 'MACD' | 'KDJ' | 'RSI' | 'BOLL'
type TabFilter = 'ALL' | IndicatorId

const INDICATOR_ORDER: IndicatorId[] = ['VOL', 'MACD', 'KDJ', 'RSI', 'BOLL']
const TAB_STORAGE_KEY = 'screener_indicator_cards_tab'
const COLLAPSED_STORAGE_KEY = 'screener_indicator_cards_collapsed'
const EMPTY_CANDLES: Candle[] = []

const stamp = (time: number): UTCTimestamp => time as UTCTimestamp
const chartTimes = {
  et: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.et.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
  cn: new Intl.DateTimeFormat('zh-CN', { timeZone: timeZones.cn.zone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
}
const chartDates = {
  et: new Intl.DateTimeFormat('en-CA', { timeZone: timeZones.et.zone, year: 'numeric', month: '2-digit', day: '2-digit' }),
  cn: new Intl.DateTimeFormat('en-CA', { timeZone: timeZones.cn.zone, year: 'numeric', month: '2-digit', day: '2-digit' }),
}

const INDICATOR_META: Record<IndicatorId, {
  title: string
  params: string
  subtitle: string
  height: number
}> = {
  VOL: { title: 'VOL', params: 'VOL(5,10)', subtitle: '成交量与均量线', height: 148 },
  MACD: { title: 'MACD', params: 'MACD(12,26,9)', subtitle: '指数平滑异同移动平均线', height: 158 },
  KDJ: { title: 'KDJ', params: 'KDJ(9,3,3)', subtitle: '随机指标 · 0/20/80/100 参考线', height: 164 },
  RSI: { title: 'RSI', params: 'RSI(14)', subtitle: '相对强弱指标 · 30/50/70 参考线', height: 152 },
  BOLL: { title: 'BOLL', params: 'BOLL(20,2)', subtitle: '布林通道与收盘形态', height: 186 },
}

function IndicatorIcon({ id }: { id: IndicatorId }) {
  switch (id) {
    case 'VOL': return <BarChart3 size={14} />
    case 'MACD': return <Activity size={14} />
    case 'KDJ': return <Waves size={14} />
    case 'RSI': return <Gauge size={14} />
    case 'BOLL': return <TrendingUp size={14} />
  }
}

interface MacdPoint { time: number; dif: number; dea: number; histogram: number }
interface BollPoint { time: number; upper: number; middle: number; lower: number }

interface IndicatorDataBundle {
  barMap: Map<number, Candle>
  vol: VolPoint[]
  volMap: Map<number, VolPoint>
  macd: MacdPoint[]
  macdMap: Map<number, MacdPoint>
  prevMacdMap: Map<number, MacdPoint>
  kdj: KDJPoint[]
  kdjMap: Map<number, KDJPoint>
  prevKdjMap: Map<number, KDJPoint>
  rsi: Array<{ time: number; value: number }>
  rsiMap: Map<number, number>
  boll: BollPoint[]
  bollMap: Map<number, BollPoint>
}

function computeBundle(candles: Candle[]): IndicatorDataBundle {
  const barMap = new Map(candles.map(bar => [bar.time, bar]))
  const vol = calcVOL(candles, 5, 10)
  const macd = calcMACD(candles, 12, 26, 9)
  const kdj = calcKDJ(candles, 9, 3, 3)
  const rsi = calcRSI(candles, 14)
  const boll = calcBOLL(candles, 20, 2)

  const prevMacdMap = new Map<number, MacdPoint>()
  for (let i = 1; i < macd.length; i++) prevMacdMap.set(macd[i].time, macd[i - 1])

  const prevKdjMap = new Map<number, KDJPoint>()
  for (let i = 1; i < kdj.length; i++) prevKdjMap.set(kdj[i].time, kdj[i - 1])

  return {
    barMap,
    vol,
    volMap: new Map(vol.map(p => [p.time, p])),
    macd,
    macdMap: new Map(macd.map(p => [p.time, p])),
    prevMacdMap,
    kdj,
    kdjMap: new Map(kdj.map(p => [p.time, p])),
    prevKdjMap,
    rsi,
    rsiMap: new Map(rsi.map(p => [p.time, p.value])),
    boll,
    bollMap: new Map(boll.map(p => [p.time, p])),
  }
}

function sameRange(a: LogicalRange, b: LogicalRange) {
  return Math.abs(a.from - b.from) < 0.01 && Math.abs(a.to - b.to) < 0.01
}

function initialRange(length: number): LogicalRange {
  return { from: Math.max(0, length - 100), to: length + 2 } as LogicalRange
}

function getPalette(theme: 'dark' | 'light' | undefined, scheme: Settings['color_scheme']) {
  const light = theme === 'light'
  const up = scheme === 'us' ? (light ? '#188641' : '#30d158') : (light ? '#c52d38' : '#ff453a')
  const down = scheme === 'us' ? (light ? '#c52d38' : '#ff453a') : (light ? '#188641' : '#30d158')
  return {
    light,
    up,
    down,
    kLine: light ? '#0f172a' : '#f8fafc',
    dLine: light ? '#ca8a04' : '#facc15',
    jLine: light ? '#9333ea' : '#c084fc',
    difLine: light ? '#0284c7' : '#38bdf8',
    deaLine: light ? '#ca8a04' : '#facc15',
    rsiLine: light ? '#7e22ce' : '#c084fc',
    volMa5: light ? '#ca8a04' : '#facc15',
    volMa10: light ? '#9333ea' : '#c084fc',
    bollUpper: light ? '#7c3aed' : '#c084fc',
    bollMid: light ? '#0284c7' : '#38bdf8',
    bollLower: light ? '#4f46e5' : '#818cf8',
    refLine: light ? '#94a3b8' : '#64748b',
  }
}

function formatReadoutStamp(time: number, interval: Interval, timeZone: TimeZoneMode, source?: CandleSeries['source']) {
  if (interval === '1d') {
    return source === 'mock'
      ? new Date(time * 1000).toISOString().slice(0, 10)
      : chartDates[timeZone].format(time * 1000)
  }
  return chartTimes[timeZone].format(time * 1000)
}

function statusPillClass(tone: 'neutral' | 'bull' | 'bear' | 'warn' | 'accent') {
  return `indicator-status-pill indicator-status-${tone}`
}

const CardReadout = memo(function CardReadout({
  id,
  candles,
  bundle,
  syncStore,
  theme,
  interval,
  timeZone,
  source,
  privacyMode,
}: {
  id: IndicatorId
  candles: Candle[]
  bundle: IndicatorDataBundle
  syncStore: ChartSyncStore
  theme?: 'dark' | 'light'
  interval: Interval
  timeZone: TimeZoneMode
  source?: CandleSeries['source']
  privacyMode: boolean
}) {
  const hoverTime = useSyncExternalStore(syncStore.subscribeHover, syncStore.getHoverTime)
  const activeTime = hoverTime != null && bundle.barMap.has(hoverTime) ? hoverTime : candles.at(-1)?.time
  const colors = getPalette(theme, 'us')
  const latestSourceHint = hoverTime != null && bundle.barMap.has(hoverTime)
    ? formatReadoutStamp(activeTime!, interval, timeZone, source)
    : null

  if (activeTime == null) {
    return <span className="indicator-readout-empty">等待 K 线数据…</span>
  }

  const timeLabel = latestSourceHint

  if (id === 'VOL') {
    const pt = bundle.volMap.get(activeTime)
    const ratio = pt?.volume != null && pt.ma5 && pt.ma5 > 0 ? pt.volume / pt.ma5 : null
    const badge = ratio == null
      ? null
      : ratio >= 1.8
        ? { label: `放量 ${ratio.toFixed(1)}x`, tone: 'warn' as const }
        : ratio <= 0.6
          ? { label: `缩量 ${ratio.toFixed(1)}x`, tone: 'neutral' as const }
          : { label: `量比 ${ratio.toFixed(1)}x`, tone: 'neutral' as const }
    return (
      <div className="indicator-readout">
        {timeLabel && <span className="indicator-readout-time">{timeLabel}</span>}
        <span className="indicator-kv"><b>VOL:</b>{formatVolume(pt?.volume)}</span>
        <span className="indicator-kv" style={{ color: colors.volMa5 }}><b>MA5:</b>{formatVolume(pt?.ma5)}</span>
        <span className="indicator-kv" style={{ color: colors.volMa10 }}><b>MA10:</b>{formatVolume(pt?.ma10)}</span>
        {badge && <span className={statusPillClass(badge.tone)}>{badge.label}</span>}
      </div>
    )
  }

  if (id === 'MACD') {
    const pt = bundle.macdMap.get(activeTime)
    const prev = bundle.prevMacdMap.get(activeTime)
    let badge: { label: string; tone: 'neutral' | 'bull' | 'bear' | 'warn' | 'accent' } | null = null
    if (pt && prev) {
      if (prev.dif <= prev.dea && pt.dif > pt.dea) badge = { label: '金叉', tone: 'bull' }
      else if (prev.dif >= prev.dea && pt.dif < pt.dea) badge = { label: '死叉', tone: 'bear' }
      else badge = pt.histogram >= 0 ? { label: '多头柱', tone: 'bull' } : { label: '空头柱', tone: 'bear' }
    }
    return (
      <div className="indicator-readout">
        {timeLabel && <span className="indicator-readout-time">{timeLabel}</span>}
        <span className="indicator-kv" style={{ color: colors.difLine }}><b>DIF:</b>{fmt(pt?.dif, 3)}</span>
        <span className="indicator-kv" style={{ color: colors.deaLine }}><b>DEA:</b>{fmt(pt?.dea, 3)}</span>
        <span className="indicator-kv"><b>HIST:</b>{fmt(pt?.histogram, 3)}</span>
        {badge && <span className={statusPillClass(badge.tone)}>{badge.label}</span>}
      </div>
    )
  }

  if (id === 'KDJ') {
    const pt = bundle.kdjMap.get(activeTime)
    const prev = bundle.prevKdjMap.get(activeTime)
    let badge: { label: string; tone: 'neutral' | 'bull' | 'bear' | 'warn' | 'accent' } | null = null
    if (pt) {
      if (prev && prev.k <= prev.d && pt.k > pt.d) badge = { label: '金叉', tone: 'bull' }
      else if (prev && prev.k >= prev.d && pt.k < pt.d) badge = { label: '死叉', tone: 'bear' }
      else if (pt.j >= 100 || (pt.k >= 80 && pt.d >= 80)) badge = { label: '超买区', tone: 'warn' }
      else if (pt.j <= 0 || (pt.k <= 20 && pt.d <= 20)) badge = { label: '超卖区', tone: 'accent' }
    }
    return (
      <div className="indicator-readout">
        {timeLabel && <span className="indicator-readout-time">{timeLabel}</span>}
        <span className="indicator-kv" style={{ color: colors.kLine }}><b>K:</b>{fmt(pt?.k, 2)}</span>
        <span className="indicator-kv" style={{ color: colors.dLine }}><b>D:</b>{fmt(pt?.d, 2)}</span>
        <span className="indicator-kv" style={{ color: colors.jLine }}><b>J:</b>{fmt(pt?.j, 2)}</span>
        {badge && <span className={statusPillClass(badge.tone)}>{badge.label}</span>}
      </div>
    )
  }

  if (id === 'RSI') {
    const value = bundle.rsiMap.get(activeTime)
    let badge: { label: string; tone: 'neutral' | 'bull' | 'bear' | 'warn' | 'accent' } | null = null
    if (value != null) {
      if (value >= 70) badge = { label: '超买', tone: 'warn' }
      else if (value <= 30) badge = { label: '超卖', tone: 'accent' }
      else if (value >= 60) badge = { label: '偏强', tone: 'bull' }
      else if (value <= 40) badge = { label: '偏弱', tone: 'bear' }
      else badge = { label: '中性', tone: 'neutral' }
    }
    return (
      <div className="indicator-readout">
        {timeLabel && <span className="indicator-readout-time">{timeLabel}</span>}
        <span className="indicator-kv" style={{ color: colors.rsiLine }}><b>RSI:</b>{fmt(value, 2)}</span>
        {badge && <span className={statusPillClass(badge.tone)}>{badge.label}</span>}
      </div>
    )
  }

  const pt = bundle.bollMap.get(activeTime)
  const bar = bundle.barMap.get(activeTime)
  const bandWidth = pt && pt.middle > 0 ? ((pt.upper - pt.lower) / pt.middle) * 100 : null
  const pctB = pt && bar && pt.upper > pt.lower ? ((bar.close - pt.lower) / (pt.upper - pt.lower)) * 100 : null
  let badge: { label: string; tone: 'neutral' | 'bull' | 'bear' | 'warn' | 'accent' } | null = null
  if (pt && bar) {
    if (bar.close > pt.upper) badge = { label: '突破上轨', tone: 'warn' }
    else if (bar.close < pt.lower) badge = { label: '跌破下轨', tone: 'accent' }
    else if (bar.close >= pt.middle) badge = { label: '中轨上方', tone: 'bull' }
    else badge = { label: '中轨下方', tone: 'bear' }
  }
  return (
    <div className="indicator-readout">
      {timeLabel && <span className="indicator-readout-time">{timeLabel}</span>}
      <span className="indicator-kv" style={{ color: colors.bollUpper }}><b>UP:</b>{privacyMode ? '•••' : fmt(pt?.upper)}</span>
      <span className="indicator-kv" style={{ color: colors.bollMid }}><b>MID:</b>{privacyMode ? '•••' : fmt(pt?.middle)}</span>
      <span className="indicator-kv" style={{ color: colors.bollLower }}><b>LOW:</b>{privacyMode ? '•••' : fmt(pt?.lower)}</span>
      {bandWidth != null && <span className="indicator-kv"><b>带宽:</b>{bandWidth.toFixed(1)}%</span>}
      {pctB != null && <span className="indicator-kv"><b>%B:</b>{pctB.toFixed(0)}%</span>}
      {badge && <span className={statusPillClass(badge.tone)}>{badge.label}</span>}
    </div>
  )
})

interface CardProps {
  id: IndicatorId
  candles: Candle[]
  bundle: IndicatorDataBundle
  dataKey: string
  interval: Interval
  source?: CandleSeries['source']
  scheme: Settings['color_scheme']
  theme?: 'dark' | 'light'
  timeZone: TimeZoneMode
  syncStore: ChartSyncStore
  privacyMode: boolean
  collapsed: boolean
  onToggleCollapse: (id: IndicatorId) => void
  expanded: boolean
}

const IndicatorCard = memo(function IndicatorCard({
  id,
  candles,
  bundle,
  dataKey,
  interval,
  source,
  scheme,
  theme,
  timeZone,
  syncStore,
  privacyMode,
  collapsed,
  onToggleCollapse,
  expanded,
}: CardProps) {
  const meta = INDICATOR_META[id]
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRefs = useRef<Record<string, ISeriesApi<'Line'> | ISeriesApi<'Histogram'> | ISeriesApi<'Candlestick'>>>({})
  const refLinesRef = useRef<Array<{ series: ISeriesApi<'Line'> | ISeriesApi<'Histogram'>; line: ReturnType<ISeriesApi<'Line'>['createPriceLine']> }>>([])
  const expectedRangeRef = useRef<LogicalRange | undefined>(undefined)
  const lastKeyRef = useRef<string>('')
  const sourceId = `card:${id}`
  const chartHeight = expanded ? meta.height + 56 : meta.height

  // 创建或销毁卡片内图表实例（收起时不占用 canvas 资源）。
  useLayoutEffect(() => {
    const node = containerRef.current
    if (collapsed || !node) return

    const palette = getPalette(theme, scheme)
    const chart = createChart(node, {
      width: Math.max(1, node.clientWidth),
      height: chartHeight,
      layout: { fontSize: 11, attributionLogo: false },
      rightPriceScale: { minimumWidth: 78 },
      crosshair: { mode: CrosshairMode.Normal },
      timeScale: { secondsVisible: false, shiftVisibleRangeOnNewBar: false },
    })
    chartRef.current = chart
    const refs: Record<string, ISeriesApi<'Line'> | ISeriesApi<'Histogram'> | ISeriesApi<'Candlestick'>> = {}
    const commonLine = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: true } as const
    const refLines: Array<{ series: ISeriesApi<'Line'> | ISeriesApi<'Histogram'>; line: ReturnType<ISeriesApi<'Line'>['createPriceLine']> }> = []

    if (id === 'VOL') {
      refs.vol = chart.addHistogramSeries({
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { type: 'volume' },
      })
      refs.ma5 = chart.addLineSeries({ ...commonLine, color: palette.volMa5, lineWidth: 1, priceFormat: { type: 'volume' } })
      refs.ma10 = chart.addLineSeries({ ...commonLine, color: palette.volMa10, lineWidth: 1, priceFormat: { type: 'volume' } })
    } else if (id === 'MACD') {
      const hist = chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false })
      refLines.push({
        series: hist,
        line: hist.createPriceLine({
          price: 0,
          color: palette.refLine,
          lineStyle: LineStyle.Dashed,
          lineWidth: 1,
          axisLabelVisible: false,
        }),
      })
      refs.hist = hist
      refs.dif = chart.addLineSeries({ ...commonLine, color: palette.difLine, lineWidth: 2 })
      refs.dea = chart.addLineSeries({ ...commonLine, color: palette.deaLine, lineWidth: 2 })
    } else if (id === 'KDJ') {
      const k = chart.addLineSeries({ ...commonLine, color: palette.kLine, lineWidth: 2 })
      // 与参考图示一致：在 0 / 20 / 80 / 100 画水平虚线参考线；允许 J 线自然越界。
      for (const level of [0, 20, 80, 100]) {
        refLines.push({
          series: k,
          line: k.createPriceLine({
            price: level,
            color: palette.refLine,
            lineStyle: LineStyle.Dashed,
            lineWidth: 1,
            axisLabelVisible: true,
          }),
        })
      }
      refs.k = k
      refs.d = chart.addLineSeries({ ...commonLine, color: palette.dLine, lineWidth: 2 })
      refs.j = chart.addLineSeries({ ...commonLine, color: palette.jLine, lineWidth: 2 })
    } else if (id === 'RSI') {
      const rsi = chart.addLineSeries({
        ...commonLine,
        color: palette.rsiLine,
        lineWidth: 2,
        autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
      })
      for (const level of [30, 50, 70]) {
        refLines.push({
          series: rsi,
          line: rsi.createPriceLine({
            price: level,
            color: palette.refLine,
            lineStyle: LineStyle.Dashed,
            lineWidth: 1,
            axisLabelVisible: level !== 50,
          }),
        })
      }
      refs.rsi = rsi
    } else {
      // BOLL：叠加低透明度小 K 线，直观看到收盘价相对上/中/下轨的位置。
      refs.candle = chart.addCandlestickSeries({
        borderVisible: false,
        priceLineVisible: false,
        lastValueVisible: false,
      })
      refs.upper = chart.addLineSeries({ ...commonLine, color: palette.bollUpper, lineWidth: 1 })
      refs.mid = chart.addLineSeries({ ...commonLine, color: palette.bollMid, lineWidth: 2 })
      refs.lower = chart.addLineSeries({ ...commonLine, color: palette.bollLower, lineWidth: 1 })
    }

    seriesRefs.current = refs
    refLinesRef.current = refLines
    lastKeyRef.current = ''

    const timeScale = chart.timeScale()
    const onRangeChange = (range: LogicalRange | null) => {
      const expected = expectedRangeRef.current
      expectedRangeRef.current = undefined
      if (!range || (expected && sameRange(range, expected))) return
      syncStore.publishRange(sourceId, range)
    }
    const onCrosshair = (event: MouseEventParams) => {
      if (typeof event.time === 'number') syncStore.publishHover(sourceId, event.time)
      else syncStore.publishHover(sourceId, undefined)
    }
    timeScale.subscribeVisibleLogicalRangeChange(onRangeChange)
    chart.subscribeCrosshairMove(onCrosshair)

    const unsubscribeSync = syncStore.subscribeRange(event => {
      if (event.source === sourceId) return
      const current = timeScale.getVisibleLogicalRange()
      if (current && sameRange(current, event.range) && !expectedRangeRef.current) return
      expectedRangeRef.current = event.range
      timeScale.setVisibleLogicalRange(event.range)
    })

    const observer = new ResizeObserver(() => {
      if (node.clientWidth) chart.resize(node.clientWidth, chartHeight)
    })
    observer.observe(node)

    return () => {
      observer.disconnect()
      unsubscribeSync()
      timeScale.unsubscribeVisibleLogicalRangeChange(onRangeChange)
      chart.unsubscribeCrosshairMove(onCrosshair)
      syncStore.publishHover(sourceId, undefined)
      refLinesRef.current = []
      seriesRefs.current = {}
      chartRef.current = null
      chart.remove()
    }
  }, [collapsed, id, chartHeight, sourceId, syncStore])

  // 同步深浅主题、网格与坐标轴色板，避免重建 series。
  useLayoutEffect(() => {
    const chart = chartRef.current
    const node = containerRef.current
    if (!chart || !node) return
    const palette = getPalette(theme, scheme)
    const styles = getComputedStyle(node)
    const background = palette.light ? '#ffffff' : styles.getPropertyValue('--terminal-chart').trim() || '#19191c'
    const textColor = palette.light ? '#667382' : styles.getPropertyValue('--terminal-muted').trim() || '#b5b5c0'
    const borderColor = palette.light ? '#e3e7ea' : styles.getPropertyValue('--terminal-border').trim() || '#3a3a42'
    const gridColor = palette.light ? '#edf0f2' : styles.getPropertyValue('--terminal-chart-grid').trim() || '#2b2b31'
    const grid = { color: gridColor, style: LineStyle.Dashed }

    chart.applyOptions({
      layout: { background: { type: ColorType.Solid, color: background }, textColor },
      grid: { vertLines: grid, horzLines: grid },
      rightPriceScale: { borderColor },
      timeScale: { borderColor },
    })

    const refs = seriesRefs.current
    for (const { line } of refLinesRef.current) line.applyOptions({ color: palette.refLine })
    if (id === 'VOL') {
      (refs.ma5 as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.volMa5 })
      ;(refs.ma10 as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.volMa10 })
    } else if (id === 'MACD') {
      (refs.dif as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.difLine })
      ;(refs.dea as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.deaLine })
    } else if (id === 'KDJ') {
      (refs.k as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.kLine })
      ;(refs.d as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.dLine })
      ;(refs.j as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.jLine })
    } else if (id === 'RSI') {
      (refs.rsi as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.rsiLine })
    } else if (id === 'BOLL') {
      (refs.candle as ISeriesApi<'Candlestick'> | undefined)?.applyOptions({
        upColor: `${palette.up}80`,
        downColor: `${palette.down}80`,
        wickUpColor: `${palette.up}aa`,
        wickDownColor: `${palette.down}aa`,
      })
      ;(refs.upper as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.bollUpper })
      ;(refs.mid as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.bollMid })
      ;(refs.lower as ISeriesApi<'Line'> | undefined)?.applyOptions({ color: palette.bollLower })
    }
  }, [collapsed, id, scheme, theme])

  // 写入时间轴与指标数据（与主图使用同一批时间戳，确保逻辑索引严格对齐）。
  useLayoutEffect(() => {
    const chart = chartRef.current
    const refs = seriesRefs.current
    if (!chart || collapsed) return

    const palette = getPalette(theme, scheme)
    const timeFormatter = chartTimes[timeZone]
    const dateFormatter = chartDates[timeZone]
    const dailyLabel = (time: Time) => (
      source === 'mock'
        ? new Date(Number(time) * 1000).toISOString().slice(0, 10)
        : dateFormatter.format(Number(time) * 1000)
    )
    chart.applyOptions({
      localization: {
        timeFormatter: (time: Time) => (interval === '1d' ? dailyLabel(time) : timeFormatter.format(Number(time) * 1000)),
      },
      timeScale: {
        timeVisible: interval !== '1d',
        visible: true,
        tickMarkFormatter: (time: Time, type: number) => (
          interval === '1d' || type < 3
            ? dailyLabel(time).slice(5)
            : timeFormatter.format(Number(time) * 1000).split(' ').at(-1) ?? ''
        ),
      },
    })

    if (!candles.length) {
      // 切换至空数据标的时必须清空旧 series 并重置 lastKey，避免残影或后续不刷新。
      Object.values(refs).forEach(s => s.setData([]))
      lastKeyRef.current = ''
      return
    }

    if (id === 'VOL') {
      ;(refs.vol as ISeriesApi<'Histogram'>).setData(
        candles.map(bar => {
          const vol = bundle.volMap.get(bar.time)?.volume
          if (vol == null) return { time: stamp(bar.time) }
          return {
            time: stamp(bar.time),
            value: vol,
            color: `${bar.close >= bar.open ? palette.up : palette.down}99`,
          }
        }),
      )
      ;(refs.ma5 as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.volMap.get(bar.time)?.ma5
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.ma10 as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.volMap.get(bar.time)?.ma10
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
    } else if (id === 'MACD') {
      ;(refs.hist as ISeriesApi<'Histogram'>).setData(
        candles.map(bar => {
          const val = bundle.macdMap.get(bar.time)?.histogram
          if (val == null) return { time: stamp(bar.time) }
          return {
            time: stamp(bar.time),
            value: val,
            color: `${val >= 0 ? palette.up : palette.down}a6`,
          }
        }),
      )
      ;(refs.dif as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.macdMap.get(bar.time)?.dif
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.dea as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.macdMap.get(bar.time)?.dea
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
    } else if (id === 'KDJ') {
      ;(refs.k as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.kdjMap.get(bar.time)?.k
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.d as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.kdjMap.get(bar.time)?.d
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.j as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.kdjMap.get(bar.time)?.j
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
    } else if (id === 'RSI') {
      ;(refs.rsi as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.rsiMap.get(bar.time)
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
    } else {
      ;(refs.candle as ISeriesApi<'Candlestick'>).setData(
        candles.map(bar => ({
          time: stamp(bar.time),
          open: bar.open,
          high: bar.high,
          low: bar.low,
          close: bar.close,
        })),
      )
      ;(refs.upper as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.bollMap.get(bar.time)?.upper
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.mid as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.bollMap.get(bar.time)?.middle
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
      ;(refs.lower as ISeriesApi<'Line'>).setData(
        candles.map(bar => {
          const val = bundle.bollMap.get(bar.time)?.lower
          return val == null ? { time: stamp(bar.time) } : { time: stamp(bar.time), value: val }
        }),
      )
    }

    const synced = syncStore.getRange()
    const timeScale = chart.timeScale()
    if (synced && lastKeyRef.current !== dataKey) {
      expectedRangeRef.current = synced.range
      timeScale.setVisibleLogicalRange(synced.range)
    } else if (lastKeyRef.current !== dataKey) {
      const target = initialRange(candles.length)
      expectedRangeRef.current = target
      timeScale.setVisibleLogicalRange(target)
    }
    lastKeyRef.current = dataKey
  }, [bundle, candles, collapsed, dataKey, id, interval, scheme, source, syncStore, theme, timeZone])

  return (
    <article className="panel indicator-card" data-indicator={id}>
      <div className="indicator-card-header">
        <div className="indicator-card-title">
          <IndicatorIcon id={id} />
          <span className="font-mono text-xs font-semibold tracking-wide">{meta.params}</span>
          <span className="indicator-card-subtitle">{meta.subtitle}</span>
        </div>
        <div className="indicator-card-right">
          <CardReadout
            id={id}
            candles={candles}
            bundle={bundle}
            syncStore={syncStore}
            theme={theme}
            interval={interval}
            timeZone={timeZone}
            source={source}
            privacyMode={privacyMode}
          />
          <button
            type="button"
            className="icon"
            aria-label={collapsed ? `展开 ${id} 指标卡片` : `收起 ${id} 指标卡片`}
            aria-expanded={!collapsed}
            onClick={() => onToggleCollapse(id)}
          >
            {collapsed ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
          </button>
        </div>
      </div>
      {!collapsed && (
        <div className={`indicator-chart-wrap ${privacyMode ? 'chart-privacy-blurred' : ''}`} aria-hidden={privacyMode || undefined}>
          <div
            ref={containerRef}
            className="chart-with-labels"
            style={{ height: chartHeight }}
          />
          {!candles.length && (
            <div className="indicator-chart-empty">暂无 K 线数据</div>
          )}
        </div>
      )}
    </article>
  )
})

interface PanelProps {
  series: CandleSeries | null
  interval: Interval
  scheme: Settings['color_scheme']
  theme?: 'dark' | 'light'
  timeZone?: TimeZoneMode
  syncStore: ChartSyncStore
  privacyMode?: boolean
}

export default memo(function IndicatorCardsPanel({
  series,
  interval,
  scheme,
  theme,
  timeZone = 'et',
  syncStore,
  privacyMode = false,
}: PanelProps) {
  const [activeTab, setActiveTab] = useState<TabFilter>(() => {
    try {
      const saved = localStorage.getItem(TAB_STORAGE_KEY)
      if (saved === 'ALL' || INDICATOR_ORDER.includes(saved as IndicatorId)) return saved as TabFilter
    } catch { /* 忽略本地存储异常 */ }
    return 'ALL'
  })

  const [collapsedMap, setCollapsedMap] = useState<Partial<Record<IndicatorId, boolean>>>(() => {
    try {
      const raw = localStorage.getItem(COLLAPSED_STORAGE_KEY)
      if (raw) {
        const parsed: unknown = JSON.parse(raw)
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          const safe: Partial<Record<IndicatorId, boolean>> = {}
          for (const id of INDICATOR_ORDER) {
            if ((parsed as Record<string, unknown>)[id] === true) safe[id] = true
          }
          return safe
        }
      }
    } catch { /* 忽略本地存储异常 */ }
    return {}
  })

  const candles = series?.candles ?? EMPTY_CANDLES
  const source = series?.source
  const dataKey = series ? `${candleKey(series)}/${source}` : ''

  // 一次计算所有 5 项指标并缓存，切 tab 或收起/展开卡片时不重复运算。
  const bundle = useMemo(() => computeBundle(candles), [candles])

  useEffect(() => {
    try { localStorage.setItem(TAB_STORAGE_KEY, activeTab) } catch { /* 忽略本地存储异常 */ }
  }, [activeTab])

  const handleTabClick = (tab: TabFilter) => {
    setActiveTab(current => (tab !== 'ALL' && current === tab ? 'ALL' : tab))
    if (tab !== 'ALL' && collapsedMap[tab]) {
      setCollapsedMap(prev => {
        const next = { ...prev, [tab]: false }
        try { localStorage.setItem(COLLAPSED_STORAGE_KEY, JSON.stringify(next)) } catch { /* 忽略异常 */ }
        return next
      })
    }
  }

  const toggleCollapse = (id: IndicatorId) => {
    setCollapsedMap(prev => {
      const next = { ...prev, [id]: !prev[id] }
      try { localStorage.setItem(COLLAPSED_STORAGE_KEY, JSON.stringify(next)) } catch { /* 忽略异常 */ }
      return next
    })
  }

  const visibleIds = activeTab === 'ALL' ? INDICATOR_ORDER : [activeTab]

  const activeTabCount = visibleIds.filter(id => !collapsedMap[id]).length
  const collapsedCount = visibleIds.length - activeTabCount

  return (
    <section className="indicator-section" aria-label="技术指标独立卡片">
      <div className="indicator-tabs-bar" role="tablist" aria-label="切换技术指标卡片">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'ALL'}
          className={`indicator-tab ${activeTab === 'ALL' ? 'active' : ''}`}
          onClick={() => handleTabClick('ALL')}
        >
          全部
        </button>
        {INDICATOR_ORDER.map(id => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={activeTab === id}
            className={`indicator-tab ${activeTab === id ? 'active' : ''}`}
            onClick={() => handleTabClick(id)}
          >
            {id}
          </button>
        ))}
        <span className="indicator-tabs-hint">
          {activeTab === 'ALL'
            ? collapsedCount > 0
              ? `已展开 ${activeTabCount}/5 张指标卡片（${collapsedCount} 张已收起）· 同步缩放与悬停读数`
              : '已展开 5 张独立指标卡片 · 与 K 线图同步缩放与悬停读数'
            : '再次点击当前指标可返回全部卡片'}
        </span>
      </div>

      <div className="indicator-cards-stack">
        {visibleIds.map(id => (
          <IndicatorCard
            key={id}
            id={id}
            candles={candles}
            bundle={bundle}
            dataKey={dataKey}
            interval={interval}
            source={source}
            scheme={scheme}
            theme={theme}
            timeZone={timeZone}
            syncStore={syncStore}
            privacyMode={privacyMode}
            collapsed={Boolean(collapsedMap[id])}
            onToggleCollapse={toggleCollapse}
            expanded={activeTab === id}
          />
        ))}
      </div>
    </section>
  )
})
