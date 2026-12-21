import type { Interval } from '../api'
import type { WatchRuleHit } from './types'

export interface ChartOverlayMarker {
  time: number
  position: 'aboveBar' | 'belowBar'
  shape: 'arrowUp' | 'arrowDown' | 'circle'
  color: string
  text: string
}

export interface ChartOverlayPriceLine {
  price: number
  color: string
  title: string
  style: 'solid' | 'dashed' | 'dotted'
}

export interface ChartOverlay {
  id: string
  symbol: string
  interval: Interval
  label: string
  focusTime?: number
  markers: ChartOverlayMarker[]
  priceLines: ChartOverlayPriceLine[]
}

function asFinite(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function normalizeBarTime(raw: unknown): number | null {
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) return Math.floor(raw)
  return null
}

function buildGenericOverlay(hit: WatchRuleHit): ChartOverlay | null {
  const raw = hit.details.overlay as {
    label?: unknown
    focus_time?: unknown
    markers?: Array<Record<string, unknown>>
    price_lines?: Array<Record<string, unknown>>
  } | undefined
  if (!raw || typeof raw !== 'object') return null

  const markers: ChartOverlayMarker[] = []
  if (Array.isArray(raw.markers)) {
    for (const item of raw.markers) {
      const time = normalizeBarTime(item.time)
      if (time === null) continue
      const pos = item.position === 'aboveBar' ? 'aboveBar' : 'belowBar'
      const shape = item.shape === 'arrowUp' || item.shape === 'arrowDown' ? item.shape : 'circle'
      markers.push({
        time,
        position: pos,
        shape,
        color: typeof item.color === 'string' ? item.color : '#beb3ff',
        text: typeof item.text === 'string' ? item.text : '',
      })
    }
  }

  const priceLines: ChartOverlayPriceLine[] = []
  if (Array.isArray(raw.price_lines)) {
    for (const item of raw.price_lines) {
      const price = asFinite(item.price)
      if (price === null || price <= 0) continue
      const style = item.style === 'solid' || item.style === 'dotted' ? item.style : 'dashed'
      priceLines.push({
        price,
        color: typeof item.color === 'string' ? item.color : '#beb3ff',
        title: typeof item.title === 'string' ? item.title : '',
        style,
      })
    }
  }

  if (!markers.length && !priceLines.length) return null
  return {
    id: `${hit.rule_id}:${hit.symbol}:${hit.interval}:${hit.closed_ts}:${hit.stage}`,
    symbol: hit.symbol,
    interval: hit.interval,
    label: typeof raw.label === 'string' ? raw.label : hit.title,
    focusTime: normalizeBarTime(raw.focus_time) ?? undefined,
    markers: markers.sort((a, b) => a.time - b.time),
    priceLines,
  }
}

/** 将规则命中转换为 lightweight-charts v4 只读叠加对象（仅参考，非成交价）。 */
export function hitToOverlay(hit: WatchRuleHit): ChartOverlay | null {
  const d = hit.details
  const id = `${hit.rule_id}:${hit.symbol}:${hit.interval}:${hit.closed_ts}:${hit.stage}`

  if (hit.rule_id === 'three_elements') {
    const markers: ChartOverlayMarker[] = []
    const priceLines: ChartOverlayPriceLine[] = []
    const zone = d.support_zone as { lo?: unknown; hi?: unknown } | undefined
    const lo = asFinite(zone?.lo)
    const hi = asFinite(zone?.hi)
    if (lo !== null) priceLines.push({ price: lo, color: '#38bdf8', title: '支撑下沿', style: 'dashed' })
    if (hi !== null) priceLines.push({ price: hi, color: '#38bdf8', title: '支撑上沿', style: 'dashed' })

    const stop = asFinite(d.stop)
    const target = asFinite(d.target)
    if (stop !== null) priceLines.push({ price: stop, color: '#ff453a', title: '参考止损', style: 'dotted' })
    if (target !== null) priceLines.push({ price: target, color: '#30d158', title: '参考目标', style: 'dotted' })

    const signalBar = d.signal_bar as { time?: unknown } | undefined
    const confirmBar = d.confirm_bar as { time?: unknown } | null | undefined
    const sTime = normalizeBarTime(signalBar?.time)
    const cTime = normalizeBarTime(confirmBar?.time)
    if (sTime !== null) markers.push({ time: sTime, position: 'belowBar', shape: 'circle', color: '#fbbf24', text: 'S' })
    if (cTime !== null) markers.push({ time: cTime, position: 'belowBar', shape: 'arrowUp', color: '#30d158', text: 'C' })

    if (!markers.length && !priceLines.length) return null
    return {
      id,
      symbol: hit.symbol,
      interval: hit.interval,
      label: `入场三要素 · ${hit.symbol} (${hit.interval})`,
      focusTime: cTime ?? sTime ?? undefined,
      markers: markers.sort((a, b) => a.time - b.time),
      priceLines,
    }
  }

  if (hit.rule_id === 'defense_lines') {
    const priceLines: ChartOverlayPriceLine[] = []
    const white = asFinite(d.white_break_price)
    const yellow = asFinite(d.yellow_break_price)
    if (white !== null) priceLines.push({ price: white, color: '#f8fafc', title: '白线临界', style: 'dashed' })
    if (yellow !== null) priceLines.push({ price: yellow, color: '#facc15', title: '黄线临界', style: 'dashed' })
    if (!priceLines.length) return null
    return {
      id,
      symbol: hit.symbol,
      interval: hit.interval,
      label: `知行双线 · ${hit.symbol} (${hit.interval})`,
      markers: [],
      priceLines,
    }
  }

  if (hit.rule_id === 'ma_cross') {
    const priceLines: ChartOverlayPriceLine[] = []
    const trigger = asFinite(d.trigger_price)
    if (trigger !== null) priceLines.push({ price: trigger, color: '#beb3ff', title: '交叉临界', style: 'dashed' })
    if (!priceLines.length) return null
    return {
      id,
      symbol: hit.symbol,
      interval: hit.interval,
      label: `均线交叉 · ${hit.symbol} (${hit.interval})`,
      markers: [],
      priceLines,
    }
  }

  return buildGenericOverlay(hit)
}
