import type { LogicalRange } from 'lightweight-charts'

export interface ChartSyncRangeEvent {
  source: string
  range: LogicalRange
}

export interface ChartSyncStore {
  getHoverTime: () => number | undefined
  subscribeHover: (listener: () => void) => () => void
  publishHover: (source: string, time: number | undefined) => void
  getRange: () => ChartSyncRangeEvent | null
  subscribeRange: (listener: (event: ChartSyncRangeEvent) => void) => () => void
  publishRange: (source: string, range: LogicalRange) => void
  reset: () => void
}

function sameRange(a: LogicalRange, b: LogicalRange) {
  return Math.abs(a.from - b.from) < 0.01 && Math.abs(a.to - b.to) < 0.01
}

/**
 * 轻量外部同步存储：在 K 线主图与下方独立指标卡片之间同步十字光标时间戳与可见时间轴窗口，
 * 避免鼠标移动或拖拽缩放时触发 App 整树重渲染。
 */
export function createChartSyncStore(): ChartSyncStore {
  let hoverTime: number | undefined
  let hoverSource: string | null = null
  let lastRange: ChartSyncRangeEvent | null = null
  let hoverFrame = 0
  let pendingHover: { source: string; time: number | undefined } | null = null

  const hoverListeners = new Set<() => void>()
  const rangeListeners = new Set<(event: ChartSyncRangeEvent) => void>()

  const flushHover = () => {
    hoverFrame = 0
    if (!pendingHover) return
    const next = pendingHover
    pendingHover = null
    // 只有当前发布者或新有效时间点可以清空，防止离开主图时误覆盖其他卡片正在悬停的时间戳。
    if (next.time === undefined && hoverSource !== null && hoverSource !== next.source) return
    if (hoverTime === next.time && (next.time === undefined ? hoverSource === null : hoverSource === next.source)) return
    hoverTime = next.time
    hoverSource = next.time === undefined ? null : next.source
    hoverListeners.forEach(listener => listener())
  }

  return {
    getHoverTime: () => hoverTime,
    subscribeHover(listener) {
      hoverListeners.add(listener)
      return () => { hoverListeners.delete(listener) }
    },
    publishHover(source, time) {
      pendingHover = { source, time }
      if (!hoverFrame) hoverFrame = requestAnimationFrame(flushHover)
    },
    getRange: () => lastRange,
    subscribeRange(listener) {
      rangeListeners.add(listener)
      return () => { rangeListeners.delete(listener) }
    },
    publishRange(source, range) {
      // 忽略相同窗口的重复广播，防止不同图表实例间出现浮点抖动回环。
      if (lastRange && sameRange(lastRange.range, range)) return
      const event: ChartSyncRangeEvent = { source, range }
      lastRange = event
      rangeListeners.forEach(listener => listener(event))
    },
    reset() {
      cancelAnimationFrame(hoverFrame)
      hoverFrame = 0
      pendingHover = null
      hoverTime = undefined
      hoverSource = null
      lastRange = null
      hoverListeners.forEach(listener => listener())
    },
  }
}
