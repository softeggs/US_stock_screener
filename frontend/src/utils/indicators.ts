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
