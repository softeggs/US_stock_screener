import type { Candle, CandleSeries, Quote, Settings, Source } from '../api'

export const candleKey = ({ symbol, interval }: Pick<CandleSeries, 'symbol' | 'interval'>) => `${symbol}/${interval}`

function acceptsSource(mode: Settings['data_source'], next: Source, current?: Source) {
  if (mode === 'mock') return next === 'mock'
  return next !== 'mock' || current == null || current === 'mock'
}

export function mergeQuotes(current: Record<string, Quote>, incoming: Quote[], mode: Settings['data_source']) {
  let result = current
  for (const quote of incoming) {
    const previous = result[quote.symbol]
    if (!acceptsSource(mode, quote.source, previous?.source) ||
      (previous && (Object.keys(quote) as (keyof Quote)[]).every(key => quote[key] === previous[key]))) continue
    if (result === current) result = { ...current }
    result[quote.symbol] = quote
  }
  return result
}

export function sameCandle(a: Candle, b: Candle) {
  return a.time === b.time && a.open === b.open && a.high === b.high && a.low === b.low && a.close === b.close && a.volume === b.volume
}

export function mergeCandles(current: Record<string, CandleSeries>, next: CandleSeries, mode: Settings['data_source']) {
  const key = candleKey(next), previous = current[key]
  if (!acceptsSource(mode, next.source, previous?.source) ||
    (previous?.source === next.source && previous.candles.length === next.candles.length &&
      previous.candles.every((bar, i) => sameCandle(bar, next.candles[i])))) return current
  return { ...current, [key]: next }
}

// update() can replace the latest point and append newer ones, but cannot revise older history in v4.
export function incrementalStart(previous: Candle[], next: Candle[]) {
  const last = previous.length - 1
  if (last < 0 || next.length < previous.length || previous[last].time !== next[last].time) return null
  for (let i = 0; i < last; i++) if (!sameCandle(previous[i], next[i])) return null
  return sameCandle(previous[last], next[last]) ? last + 1 : last
}
