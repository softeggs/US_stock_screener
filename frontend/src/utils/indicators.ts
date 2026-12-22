import type { Candle } from '../api'

type Close = Pick<Candle, 'time' | 'close'>

export function calcSMA(candles: Close[], period: number) {
  // SMA = 最近 N 根收盘价之和 / N；未满窗口不输出，避免前段偏差。
  let sum = 0
  return candles.flatMap(({ time, close }, i) => {
    sum += close - (i >= period ? candles[i - period].close : 0)
    return i >= period - 1 ? [{ time, value: sum / period }] : []
  })
}

export function calcBOLL(candles: Close[], period = 20, multiplier = 2) {
  // 布林中轨为 SMA，上下轨为中轨 ± 倍数 × 窗口总体标准差。
  return calcSMA(candles, period).map(({ time, value }, i) => {
    const std = Math.sqrt(candles.slice(i, i + period).reduce((sum, bar) => sum + (bar.close - value) ** 2, 0) / period)
    return { time, middle: value, upper: value + multiplier * std, lower: value - multiplier * std }
  })
}

function ema(values: number[], period: number): number[] {
  if (values.length < period) return []
  const output = [values.slice(0, period).reduce((sum, value) => sum + value, 0) / period]
  for (let i = period; i < values.length; i++) {
    const prev = output[output.length - 1]
    output.push(prev + (values[i] - prev) * 2 / (period + 1))
  }
  return output
}

export function calcMACD(candles: Close[], fast = 12, slow = 26, signal = 9) {
  // DIF = 快 EMA − 慢 EMA；DEA = DIF 的 EMA；采用国际常见柱值 DIF − DEA（不乘 2）。
  const closes = candles.map(bar => bar.close)
  const quick = ema(closes, fast)
  const difs = ema(closes, slow).map((value, i) => quick[i + slow - fast] - value)
  return ema(difs, signal).map((dea, i) => {
    const dif = difs[i + signal - 1]
    return { time: candles[i + slow + signal - 2].time, dif, dea, histogram: dif - dea }
  })
}

export function calcRSI(candles: Close[], period = 14) {
  // Wilder 平滑：首个 N 期取简单平均，其后用 (前值 × (N−1) + 本期) / N。
  let gain = 0, loss = 0
  return candles.flatMap(({ time, close }, i) => {
    if (!i) return []
    const change = close - candles[i - 1].close
    const up = Math.max(change, 0), down = Math.max(-change, 0)
    gain = i <= period ? gain + up / period : (gain * (period - 1) + up) / period
    loss = i <= period ? loss + down / period : (loss * (period - 1) + down) / period
    return i < period ? [] : [{ time, value: loss ? 100 - 100 / (1 + gain / loss) : gain ? 100 : 50 }]
  })
}

export interface DefenseLinePoint {
  time: number
  white?: number
  yellow?: number
}

export function calcDefenseLines(candles: Close[]): DefenseLinePoint[] {
  // 方案 A（知行双线）：白线 = EMA(EMA(C, 10), 10)，黄线 = (MA14 + MA28 + MA57 + MA114) / 4。
  const closes = candles.map(bar => bar.close)
  const whitePeriod = 10
  const ema1 = ema(closes, whitePeriod)
  const ema2 = ema(ema1, whitePeriod)
  const whiteByTime = new Map<number, number>()
  const whiteOffset = whitePeriod * 2 - 2
  ema2.forEach((value, idx) => {
    const bar = candles[whiteOffset + idx]
    if (bar) whiteByTime.set(bar.time, value)
  })

  const yellowPeriods = [14, 28, 57, 114] as const
  const smas = yellowPeriods.map(p => new Map(calcSMA(candles, p).map(pt => [pt.time, pt.value])))
  const yellowByTime = new Map<number, number>()
  for (const { time } of candles) {
    const vals = smas.map(m => m.get(time))
    if (vals.every((v): v is number => v !== undefined)) {
      yellowByTime.set(time, vals.reduce((a, b) => a + b, 0) / vals.length)
    }
  }

  return candles.map(({ time }) => ({
    time,
    white: whiteByTime.get(time),
    yellow: yellowByTime.get(time),
  }))
}

export function classifyDefenseLabel(close: number, white?: number, yellow?: number, warnPct = 1.5) {
  if (white == null || yellow == null) return { label: '样本不足', tone: 'text-slate-400' }
  if (white < yellow) return { label: '空头结构', tone: 'text-slate-400' }
  const distYellow = ((close - yellow) / close) * 100
  const distWhite = ((close - white) / close) * 100
  if (close < yellow) return { label: '破黄线走弱', tone: 'text-rose-400' }
  if (close < white) {
    return distYellow <= warnPct
      ? { label: '临近黄线预警', tone: 'text-amber-300' }
      : { label: '破白线警戒', tone: 'text-amber-400' }
  }
  return distWhite <= warnPct
    ? { label: '临近白线预警', tone: 'text-sky-300' }
    : { label: '双线上方', tone: 'text-emerald-400' }
}

export interface VolPoint {
  time: number
  volume: number | null
  ma5?: number
  ma10?: number
}

export function calcVOL(candles: Pick<Candle, 'time' | 'volume'>[], shortPeriod = 5, longPeriod = 10): VolPoint[] {
  // 成交量及 N 日均量线；缺失或非有限 volume 按 0 参与窗口均值，同时保留原值供柱状图跳过异常点。
  let shortSum = 0
  let longSum = 0
  const safeVol = (v: number | null | undefined) => (v != null && Number.isFinite(v) ? v : 0)
  return candles.map(({ time, volume }, i) => {
    const valid = volume != null && Number.isFinite(volume) ? volume : null
    shortSum += safeVol(valid) - (i >= shortPeriod ? safeVol(candles[i - shortPeriod].volume) : 0)
    longSum += safeVol(valid) - (i >= longPeriod ? safeVol(candles[i - longPeriod].volume) : 0)
    return {
      time,
      volume: valid,
      ma5: i >= shortPeriod - 1 ? shortSum / shortPeriod : undefined,
      ma10: i >= longPeriod - 1 ? longSum / longPeriod : undefined,
    }
  })
}

export interface KDJPoint {
  time: number
  k: number
  d: number
  j: number
}

export function calcKDJ(
  candles: Pick<Candle, 'time' | 'high' | 'low' | 'close'>[],
  period = 9,
  kSmooth = 3,
  dSmooth = 3,
): KDJPoint[] {
  // 标准 KDJ(9,3,3)：RSV=(C-LLV)/(HHV-LLV)*100，初值 K=D=50，递推平滑，J=3K-2D（允许突破 0/100）。
  if (candles.length < period) return []
  const output: KDJPoint[] = []
  let prevK = 50
  let prevD = 50
  for (let i = period - 1; i < candles.length; i++) {
    let highest = -Infinity
    let lowest = Infinity
    for (let j = i - period + 1; j <= i; j++) {
      if (candles[j].high > highest) highest = candles[j].high
      if (candles[j].low < lowest) lowest = candles[j].low
    }
    const span = highest - lowest
    const rsv = span > 0 ? ((candles[i].close - lowest) / span) * 100 : 50
    const k = (prevK * (kSmooth - 1) + rsv) / kSmooth
    const d = (prevD * (dSmooth - 1) + k) / dSmooth
    const j = 3 * k - 2 * d
    prevK = k
    prevD = d
    output.push({ time: candles[i].time, k, d, j })
  }
  return output
}

export function formatVolume(value?: number | null): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  if (abs >= 1e9) return `${(value / 1e9).toFixed(2)}B`
  if (abs >= 1e6) return `${(value / 1e6).toFixed(2)}M`
  if (abs >= 1e3) return `${(value / 1e3).toFixed(1)}K`
  return Math.round(value).toString()
}
