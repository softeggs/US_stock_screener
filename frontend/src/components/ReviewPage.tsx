import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ColorType, createChart, type LineData, type SeriesMarker, type Time, type UTCTimestamp } from 'lightweight-charts'
import { Database, GitCompare, History, Play, RefreshCw, ShieldCheck, Sparkles, TrendingUp } from 'lucide-react'
import {
  api,
  errorText,
  fmt,
  type BacktestOrderRecord,
  type BacktestRunResult,
  type BacktestRunSummary,
  type CandleSeries,
  type DecisionExplanation,
  type ModelManifest,
  type QuantUniverse,
  type WarehouseCoverageItem,
} from '../api'

const MODEL_COLORS = ['#38bdf8', '#a78bfa', '#34d399', '#fbbf24', '#fb7185']
const BENCHMARK_COLORS: Record<string, string> = {
  SPY: '#64748b',
  QQQ: '#f59e0b',
  SMH: '#ec4899',
}

function fmtTs(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function describeEvaluationWindow(model: ModelManifest | undefined, start: string, end: string): string | null {
  if (!model || !start || !end) return null
  const fitEnd = model.val_end_date || model.train_end_date
  const holdoutStart = model.holdout_start_date
  if (fitEnd && start <= fitEnd) return '起始日期未晚于训练或校准截止日，不可将整段结果视为历史留出。'
  if (holdoutStart && start < holdoutStart) return end < holdoutStart
    ? '该区间位于隔离段，不是历史留出。'
    : '该结果跨越隔离段和历史留出起点，不是纯历史留出。'
  return null
}

export default memo(function ReviewPage({
  theme = 'dark',
  notify,
}: {
  theme?: 'dark' | 'light'
  notify: (text: string) => void
}) {
  const [models, setModels] = useState<ModelManifest[]>([])
  const [universe, setUniverse] = useState<QuantUniverse | null>(null)
  const [coverage, setCoverage] = useState<WarehouseCoverageItem[]>([])
  const [historyRuns, setHistoryRuns] = useState<BacktestRunSummary[]>([])

  const [selectedModels, setSelectedModels] = useState<string[]>(['v0.0.0-rule-baseline', 'v0.1.0-lgbm-tech-v1'])
  const [symbolPreset, setSymbolPreset] = useState<string>('SNDK,MU,NVDA,AMD')
  const [initialCapital, setInitialCapital] = useState<number>(50000)
  const [executionInterval, setExecutionInterval] = useState<'5m' | '15m'>('15m')
  const [startDate, setStartDate] = useState<string>('2026-09-01')
  const [endDate, setEndDate] = useState<string>('2026-12-16')
  const [allowSingleFull, setAllowSingleFull] = useState<boolean>(true)

  const [running, setRunning] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [results, setResults] = useState<BacktestRunResult[]>([])
  const [activeResultIdx, setActiveResultIdx] = useState(0)
  const [selectedOrder, setSelectedOrder] = useState<BacktestOrderRecord | null>(null)
  const [inspectSymbol, setInspectSymbol] = useState<string>('SNDK')
  const [klineSeries, setKlineSeries] = useState<CandleSeries | null>(null)

  const equityChartRef = useRef<HTMLDivElement>(null)
  const ddChartRef = useRef<HTMLDivElement>(null)
  const klineChartRef = useRef<HTMLDivElement>(null)

  const loadBootstrap = useCallback(async () => {
    try {
      const [mList, univ, wh, runs] = await Promise.all([
        api<ModelManifest[]>('/quant/models'),
        api<QuantUniverse>('/quant/universe'),
        api<WarehouseCoverageItem[]>('/quant/warehouse/status'),
        api<BacktestRunSummary[]>('/quant/backtests?limit=15'),
      ])
      setModels(mList)
      setUniverse(univ)
      setCoverage(wh)
      setHistoryRuns(runs)
      const availVers = mList.map(m => m.version)
      setSelectedModels(prev => {
        const valid = prev.filter(v => availVers.includes(v))
        return valid.length ? valid : availVers.slice(0, 2)
      })
      if (runs.length > 0 && results.length === 0) {
        const detail = await api<BacktestRunResult>(`/quant/backtests/${encodeURIComponent(runs[0].run_id)}`)
        setResults([detail])
        if (detail.symbols.length > 0) setInspectSymbol(detail.symbols[0])
        if (detail.orders.length > 0) setSelectedOrder(detail.orders[0])
      }
    } catch (error) {
      notify(errorText(error))
    }
  }, [notify, results.length])

  useEffect(() => {
    void loadBootstrap()
  }, [loadBootstrap])

  const activeResult = results[activeResultIdx] ?? results[0] ?? null

  useEffect(() => {
    if (!activeResult) return
    const targetSym = activeResult.symbols.includes(inspectSymbol) ? inspectSymbol : activeResult.symbols[0]
    if (!targetSym) return
    if (targetSym !== inspectSymbol) setInspectSymbol(targetSym)
    void api<CandleSeries>(`/candles/${encodeURIComponent(targetSym)}?interval=${activeResult.execution_interval}`)
      .then(setKlineSeries)
      .catch(() => setKlineSeries(null))
  }, [activeResult, inspectSymbol])

  const handleToggleModel = (ver: string) => {
    setSelectedModels(current => {
      if (current.includes(ver)) {
        return current.length > 1 ? current.filter(v => v !== ver) : current
      }
      if (current.length >= 4) {
        notify('同场最多支持 4 个模型版本对比')
        return current
      }
      return [...current, ver]
    })
  }

  const handleRunBacktest = async () => {
    const syms = symbolPreset
      .split(/[,，\s]+/)
      .map(s => s.trim().toUpperCase())
      .filter(Boolean)
    if (!syms.length) {
      notify('请至少输入一个美股标的')
      return
    }
    setRunning(true)
    try {
      const res = await api<BacktestRunResult[]>('/quant/backtest', 'POST', {
        model_versions: selectedModels,
        symbols: syms,
        initial_capital: initialCapital,
        start_date: startDate,
        end_date: endDate,
        execution_interval: executionInterval,
        allow_single_full_weight: allowSingleFull,
      })
      setResults(res)
      setActiveResultIdx(0)
      if (res[0]?.symbols.length) setInspectSymbol(res[0].symbols[0])
      setSelectedOrder(res[0]?.orders[0] ?? null)
      const runs = await api<BacktestRunSummary[]>('/quant/backtests?limit=15')
      setHistoryRuns(runs)
      notify(`已完成 ${res.length} 个模型版本的零费率纯净历史回测`)
    } catch (error) {
      notify(errorText(error))
    } finally {
      setRunning(false)
    }
  }

  const handleSyncWarehouse = async () => {
    setSyncing(true)
    try {
      const res = await api<{ symbols_count: number; total_bars_upserted: number }>('/quant/warehouse/sync', 'POST', {})
      const wh = await api<WarehouseCoverageItem[]>('/quant/warehouse/status')
      setCoverage(wh)
      notify(`历史数仓同步完成：覆盖 ${res.symbols_count} 只标的，增量入库 ${res.total_bars_upserted} 根 K 线`)
    } catch (error) {
      notify(errorText(error))
    } finally {
      setSyncing(false)
    }
  }

  const handleLoadHistoryRun = async (runId: string) => {
    try {
      const detail = await api<BacktestRunResult>(`/quant/backtests/${encodeURIComponent(runId)}`)
      setResults([detail])
      setActiveResultIdx(0)
      setSelectedOrder(detail.orders[0] ?? null)
      if (detail.symbols[0]) setInspectSymbol(detail.symbols[0])
    } catch (error) {
      notify(errorText(error))
    }
  }

  // 绘制多模型净值对比 vs 大盘基准曲线
  useEffect(() => {
    const el = equityChartRef.current
    if (!el || results.length === 0) return
    const isLight = theme === 'light'
    const chart = createChart(el, {
      height: 260,
      layout: {
        background: { type: ColorType.Solid, color: isLight ? '#ffffff' : '#0f172a' },
        textColor: isLight ? '#334155' : '#cbd5e1',
      },
      grid: {
        vertLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
        horzLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
      },
      timeScale: { timeVisible: true, secondsVisible: false },
    })

    results.forEach((run, idx) => {
      const line = chart.addLineSeries({
        color: MODEL_COLORS[idx % MODEL_COLORS.length],
        lineWidth: 2,
        title: `${run.model_version} (${run.metrics.total_return_pct >= 0 ? '+' : ''}${run.metrics.total_return_pct}%)`,
      })
      const uniquePts = new Map<number, number>()
      run.equity_curve.forEach(pt => uniquePts.set(pt.time, pt.equity))
      const data: LineData<Time>[] = Array.from(uniquePts.entries())
        .sort((a, b) => a[0] - b[0])
        .map(([t, val]) => ({ time: t as UTCTimestamp, value: val }))
      line.setData(data)
    })

    const baseBenchmarks = results[0]?.benchmarks ?? []
    baseBenchmarks.forEach(bm => {
      const line = chart.addLineSeries({
        color: BENCHMARK_COLORS[bm.symbol] ?? '#94a3b8',
        lineWidth: 1,
        lineStyle: 2,
        title: `基准 ${bm.symbol} (${bm.total_return_pct >= 0 ? '+' : ''}${bm.total_return_pct}%)`,
      })
      const uniquePts = new Map<number, number>()
      bm.points.forEach(pt => uniquePts.set(Number(pt.time), Number(pt.equity)))
      const data: LineData<Time>[] = Array.from(uniquePts.entries())
        .sort((a, b) => a[0] - b[0])
        .map(([t, val]) => ({ time: t as UTCTimestamp, value: val }))
      line.setData(data)
    })

    chart.timeScale().fitContent()
    const obs = new ResizeObserver(() => {
      if (el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth })
    })
    obs.observe(el)
    return () => {
      obs.disconnect()
      chart.remove()
    }
  }, [results, theme])

  // 绘制水下回撤图
  useEffect(() => {
    const el = ddChartRef.current
    if (!el || !activeResult) return
    const isLight = theme === 'light'
    const chart = createChart(el, {
      height: 150,
      layout: {
        background: { type: ColorType.Solid, color: isLight ? '#ffffff' : '#0f172a' },
        textColor: isLight ? '#334155' : '#cbd5e1',
      },
      grid: {
        vertLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
        horzLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
      },
      timeScale: { timeVisible: true, secondsVisible: false },
    })
    const area = chart.addAreaSeries({
      lineColor: '#f43f5e',
      topColor: 'rgba(244, 63, 94, 0.35)',
      bottomColor: 'rgba(244, 63, 94, 0.04)',
      lineWidth: 2,
      title: `${activeResult.model_version} 水下回撤 (%)`,
    })
    const uniquePts = new Map<number, number>()
    activeResult.equity_curve.forEach(pt => uniquePts.set(pt.time, -Math.abs(pt.drawdown_pct)))
    area.setData(
      Array.from(uniquePts.entries())
        .sort((a, b) => a[0] - b[0])
        .map(([t, val]) => ({ time: t as UTCTimestamp, value: val }))
    )
    chart.timeScale().fitContent()
    const obs = new ResizeObserver(() => {
      if (el.clientWidth > 0) chart.applyOptions({ width: el.clientWidth })
    })
    obs.observe(el)
    return () => {
      obs.disconnect()
      chart.remove()
    }
  }, [activeResult, theme])

  // 绘制 K 线回放买卖打点图
  useEffect(() => {
    const el = klineChartRef.current
    if (!el || !klineSeries || klineSeries.candles.length === 0) return
    const isLight = theme === 'light'
    const chart = createChart(el, {
      height: 240,
      layout: {
        background: { type: ColorType.Solid, color: isLight ? '#ffffff' : '#0f172a' },
        textColor: isLight ? '#334155' : '#cbd5e1',
      },
      grid: {
        vertLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
        horzLines: { color: isLight ? '#e2e8f0' : '#1e293b' },
      },
      timeScale: { timeVisible: true, secondsVisible: false },
    })
    const candleSeries = chart.addCandlestickSeries({
      upColor: '#22c55e',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#22c55e',
      wickDownColor: '#ef4444',
    })
    candleSeries.setData(
      klineSeries.candles.map(c => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    )

    if (activeResult) {
      const minT = klineSeries.candles[0].time
      const maxT = klineSeries.candles[klineSeries.candles.length - 1].time
      const markers: SeriesMarker<Time>[] = activeResult.orders
        .filter(o => o.symbol === inspectSymbol && o.fill_time >= minT && o.fill_time <= maxT)
        .map(o => ({
          time: o.fill_time as UTCTimestamp,
          position: o.side === 'BUY' ? 'belowBar' : 'aboveBar',
          color: o.side === 'BUY' ? '#22c55e' : '#f43f5e',
          shape: o.side === 'BUY' ? 'arrowUp' : 'arrowDown',
          text: `${o.side === 'BUY' ? '买' : '卖'} ${o.shares}@${o.fill_price}`,
        }))
      candleSeries.setMarkers(markers)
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
  }, [activeResult, inspectSymbol, klineSeries, theme])

  const warehouseStats = useMemo(() => {
    const syms = new Set(coverage.map(c => c.symbol))
    const totalBars = coverage.reduce((acc, c) => acc + c.bar_count, 0)
    return { symbolCount: syms.size, totalBars }
  }, [coverage])

  const activeExplanation: DecisionExplanation | null = selectedOrder?.explanation ?? null
  const modelByVersion = new Map(models.map(m => [m.version, m]))
  const selectedManifests = models.filter(m => selectedModels.includes(m.version))
  const commonHoldoutStart = selectedManifests.map(m => m.holdout_start_date || '').sort().at(-1) || ''
  const intervalMismatches = selectedManifests.filter(m => m.model_type !== 'rule_only' && m.execution_interval !== executionInterval)
  const formWarnings = selectedManifests.flatMap(m => {
    const message = describeEvaluationWindow(m, startDate, endDate)
    return message ? [{ version: m.version, message }] : []
  })
  const resultWarnings = results.flatMap(r => {
    const message = describeEvaluationWindow(modelByVersion.get(r.model_version), r.start_date, r.end_date)
    return message ? [{ runId: r.run_id, version: r.model_version, message }] : []
  })
  const jumpToHoldout = (day: string) => {
    setStartDate(day)
    if (endDate < day) setEndDate(day)
  }

  return (
    <div className="mx-auto max-w-[1920px] space-y-4 p-4">
      {/* 顶部纯净模式与数仓状态条 */}
      <section className="panel flex flex-wrap items-center justify-between gap-3 p-4">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold text-slate-100">模型历史验证与版本复盘台</h2>
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">
              <ShieldCheck size={13} /> 零费率纯净沙盒 · 物理隔离汇丰实盘
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            严格无未来函数（T收盘决策 / T+1开盘撮合）· 剔除佣金干扰纯粹检验模型 Alpha · 本地数仓已覆盖 {warehouseStats.symbolCount} 只标的共 {warehouseStats.totalBars.toLocaleString()} 根 K 线
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" className="button" disabled={syncing} onClick={() => void handleSyncWarehouse()}>
            <Database size={14} className={syncing ? 'animate-spin' : ''} /> {syncing ? '数仓同步中…' : '同步历史数仓'}
          </button>
          <button type="button" className="button" onClick={() => void loadBootstrap()}>
            <RefreshCw size={14} /> 刷新模型库
          </button>
        </div>
      </section>

      <div className="grid gap-4 lg:grid-cols-[360px_minmax(0,1fr)]">
        {/* 左侧参数控制与版本选择 */}
        <aside className="space-y-4">
          <section className="panel space-y-3 p-4">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <GitCompare size={15} className="text-sky-400" /> 选择对比模型版本（支持多选）
            </div>
            <div className="space-y-2">
              {models.map(m => {
                const checked = selectedModels.includes(m.version)
                return (
                  <label
                    key={m.version}
                    className={`block cursor-pointer rounded-xl border p-2.5 text-xs transition ${
                      checked ? 'border-sky-500/60 bg-sky-500/10' : 'border-slate-700/60 bg-slate-900/40 hover:border-slate-600'
                    }`}
                  >
                    <div className="flex items-start gap-2">
                      <input
                        type="checkbox"
                        className="mt-0.5 accent-sky-400"
                        checked={checked}
                        onChange={() => handleToggleModel(m.version)}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-slate-100">{m.version}</span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-sky-300">
                            {m.model_type === 'rule_only' ? '纯白盒基线' : 'LightGBM+SHAP'}
                          </span>
                        </div>
                        <div className="mt-0.5 text-slate-300">{m.name}</div>
                        <div className="mt-1 text-[11px] text-slate-400">{m.train_window}</div>
                        {m.holdout_start_date && <div className="mt-1 text-[11px] text-sky-300">留出起点：{m.holdout_start_date}</div>}
                      </div>
                    </div>
                  </label>
                )
              })}
            </div>

            <div className="space-y-2 border-t border-slate-700/50 pt-3 text-xs">
              <div>
                <div className="mb-1 flex items-center justify-between text-slate-300">
                  <span>科技股池预设 / 自定义（含 SNDK）</span>
                </div>
                <div className="mb-1.5 flex flex-wrap gap-1">
                  <button type="button" className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-500" onClick={() => setSymbolPreset('SNDK')}>SNDK 单票</button>
                  <button type="button" className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-500" onClick={() => setSymbolPreset('SNDK,MU,WDC,STX')}>存储赛道</button>
                  <button type="button" className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-500" onClick={() => setSymbolPreset('NVDA,AMD,AVGO,INTC')}>芯片赛道</button>
                  <button type="button" className="rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-sky-500" onClick={() => setSymbolPreset('SNDK,MU,NVDA,AMD,AVGO,MSFT,META,PLTR')}>三赛道精选</button>
                </div>
                <input
                  value={symbolPreset}
                  onChange={e => setSymbolPreset(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1.5 text-xs text-slate-100"
                  placeholder="如 SNDK,MU,NVDA,AMD"
                />
                {universe && <div className="mt-1 text-[10px] text-slate-500">已收录存储/芯片/AI 共 {universe.sectors.reduce((a, s) => a + s.symbols.length, 0)} 只标的</div>}
              </div>

              <div className="grid grid-cols-2 gap-2">
                <label className="block">
                  <span className="mb-1 block text-slate-300">初始本金 ($)</span>
                  <input
                    type="number"
                    min={1000}
                    step={1000}
                    value={initialCapital}
                    onChange={e => setInitialCapital(Number(e.target.value) || 50000)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1.5 text-xs text-slate-100"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-slate-300">最小操作周期</span>
                  <select
                    value={executionInterval}
                    onChange={e => setExecutionInterval(e.target.value as '5m' | '15m')}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1.5 text-xs text-slate-100"
                  >
                    <option value="15m">15m 波段触发</option>
                    <option value="5m">5m 敏捷择时</option>
                  </select>
                </label>
              </div>

              <div className="grid grid-cols-2 gap-2">
                <label className="block">
                  <span className="mb-1 block text-slate-300">开始日期</span>
                  <input
                    type="date"
                    value={startDate}
                    onChange={e => setStartDate(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1.5 text-xs text-slate-100"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-slate-300">结束日期</span>
                  <input
                    type="date"
                    value={endDate}
                    onChange={e => setEndDate(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1.5 text-xs text-slate-100"
                  />
                </label>
              </div>

              {commonHoldoutStart && <p className="text-[11px] text-sky-300">所选模型共同留出起点：{commonHoldoutStart}</p>}
              {(formWarnings.length > 0 || intervalMismatches.length > 0) && (
                <div role="alert" className="space-y-1 rounded-lg border border-amber-500/60 bg-amber-500/15 p-2 text-amber-200">
                  {formWarnings.map(({ version, message }) => <p key={version}><strong>{version}</strong>：{message}</p>)}
                  {intervalMismatches.map(m => <p key={`interval-${m.version}`}><strong>{m.version}</strong>：训练周期为 {m.execution_interval}，当前回测为 {executionInterval}。跨周期结果不应作为该模型的标准验证。</p>)}
                  {formWarnings.length > 0 && commonHoldoutStart && <button type="button" className="font-semibold underline" onClick={() => jumpToHoldout(commonHoldoutStart)}>跳到共同留出起点</button>}
                </div>
              )}
              <label className="flex items-center gap-2 text-slate-300">
                <input
                  type="checkbox"
                  className="accent-sky-400"
                  checked={allowSingleFull}
                  onChange={e => setAllowSingleFull(e.target.checked)}
                />
                <span>单票回测时允许满仓测试（多票仍受 25% 单票/50% 赛道限制）</span>
              </label>

              <button
                type="button"
                disabled={running}
                onClick={() => void handleRunBacktest()}
                className="flex w-full items-center justify-center gap-2 rounded-xl bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-60"
              >
                <Play size={14} /> {running ? '纯净回测演算中…' : '运行零费率历史验证对比'}
              </button>
            </div>
          </section>

          {/* 历史归档记录 */}
          <section className="panel space-y-2 p-4">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <History size={15} className="text-amber-400" /> 已归档验证记录 ({historyRuns.length})
            </div>
            <div className="max-h-[260px] space-y-1.5 overflow-y-auto pr-1 text-xs">
              {historyRuns.map(r => (
                <button
                  key={r.run_id}
                  type="button"
                  onClick={() => void handleLoadHistoryRun(r.run_id)}
                  className="w-full rounded-lg border border-slate-700/60 bg-slate-900/40 p-2 text-left hover:border-sky-500/50"
                >
                  <div className="flex items-center justify-between font-medium text-slate-200">
                    <span>{r.model_version}</span>
                    <span className={r.metrics.total_return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                      {r.metrics.total_return_pct >= 0 ? '+' : ''}{r.metrics.total_return_pct}%
                    </span>
                  </div>
                  <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-400">
                    <span>{r.symbols.join(',')} · {r.execution_interval}</span>
                    <span>夏普 {r.metrics.sharpe_ratio} · 交易 {r.metrics.trade_count}</span>
                  </div>
                </button>
              ))}
            </div>
          </section>
        </aside>

        {/* 右侧可视化复盘主区 */}
        <div className="space-y-4">
          {/* 多版本绩效对比卡片 */}
          {results.length > 0 && (
            <section className="panel p-4">
              <div className="mb-2 flex items-center justify-between">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
                  <TrendingUp size={15} className="text-emerald-400" /> 模型版本横向绩效对比（零费率纯净评估）
                </h3>
                <span className="text-xs text-slate-400">点击任意行切换下方细节与打点回放</span>
              </div>
              {resultWarnings.length > 0 && (
                <div role="alert" className="mb-2 space-y-1 rounded-lg border border-amber-500/60 bg-amber-500/15 p-2 text-xs text-amber-200">
                  {resultWarnings.map(({ runId, version, message }) => <p key={runId}><strong>{version}</strong>：{message}</p>)}
                </div>
              )}
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-slate-700/60 text-slate-400">
                      <th className="py-1.5 pr-3">模型版本</th>
                      <th className="py-1.5 pr-3">最终净值</th>
                      <th className="py-1.5 pr-3">总收益率</th>
                      <th className="py-1.5 pr-3">年化收益</th>
                      <th className="py-1.5 pr-3">夏普比率</th>
                      <th className="py-1.5 pr-3">最大回撤</th>
                      <th className="py-1.5 pr-3">胜率</th>
                      <th className="py-1.5 pr-3">盈亏比</th>
                      <th className="py-1.5">总笔数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {results.map((r, idx) => (
                      <tr
                        key={r.run_id}
                        onClick={() => {
                          setActiveResultIdx(idx)
                          setSelectedOrder(r.orders[0] ?? null)
                        }}
                        className={`cursor-pointer border-b border-slate-800/70 transition ${
                          idx === activeResultIdx ? 'bg-sky-500/15' : 'hover:bg-slate-800/40'
                        }`}
                      >
                        <td className="py-2 pr-3 font-semibold text-slate-100">
                          <span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ backgroundColor: MODEL_COLORS[idx % MODEL_COLORS.length] }} />
                          {r.model_version}
                          {modelByVersion.get(r.model_version)?.holdout_start_date && (
                            <div className="mt-0.5 text-[10px] font-normal text-sky-300">留出起点：{modelByVersion.get(r.model_version)?.holdout_start_date}</div>
                          )}
                        </td>
                        <td className="py-2 pr-3">${fmt(r.metrics.final_equity)}</td>
                        <td className={`py-2 pr-3 font-semibold ${r.metrics.total_return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {r.metrics.total_return_pct >= 0 ? '+' : ''}{r.metrics.total_return_pct}%
                        </td>
                        <td className="py-2 pr-3">{r.metrics.annualized_return_pct}%</td>
                        <td className="py-2 pr-3 font-semibold text-sky-300">{r.metrics.sharpe_ratio}</td>
                        <td className="py-2 pr-3 text-rose-400">-{r.metrics.max_drawdown_pct}%</td>
                        <td className="py-2 pr-3">{r.metrics.win_rate_pct}%</td>
                        <td className="py-2 pr-3">{r.metrics.profit_factor}</td>
                        <td className="py-2">{r.metrics.trade_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {/* 回测证据与前视审计（Phase 4） */}
          {activeResult?.evidence && (
            <details className="panel p-4 text-xs">
              <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 font-semibold text-slate-100">
                <span className="inline-flex items-center gap-2">
                  <ShieldCheck size={15} className="text-[#beb3ff]" /> 回测证据与前视审计 · {activeResult.model_version}
                  {(() => {
                    const st = activeResult.evidence?.causality_audit?.status ?? 'unknown'
                    const badge = st === 'passed'
                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                      : st === 'leakage_detected'
                        ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                        : st === 'nondeterministic'
                          ? 'border-amber-500/50 bg-amber-500/15 text-amber-200'
                          : 'border-slate-600 bg-slate-800/60 text-slate-300'
                    const label = st === 'passed'
                      ? '前视抽检通过'
                      : st === 'leakage_detected'
                        ? '检测到未来依赖'
                        : st === 'nondeterministic'
                          ? '输出非确定性'
                          : '样本不足跳过'
                    return <span className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${badge}`}>{label}</span>
                  })()}
                </span>
                <button
                  type="button"
                  className="button !py-1 text-[11px]"
                  onClick={event => {
                    event.preventDefault()
                    event.stopPropagation()
                    const blob = new Blob([JSON.stringify(activeResult.evidence, null, 2)], { type: 'application/json' })
                    const url = URL.createObjectURL(blob)
                    const a = document.createElement('a')
                    a.href = url
                    a.download = `evidence-${activeResult.run_id}.json`
                    a.click()
                    URL.revokeObjectURL(url)
                  }}
                >
                  导出证据 JSON
                </button>
              </summary>
              <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-lg border border-white/[0.08] bg-black/25 p-2">
                  <div className="text-slate-400">数据指纹 (SHA-256)</div>
                  <div className="mt-0.5 font-mono text-slate-200">{activeResult.evidence.data_digest?.sha256?.slice(0, 16) ?? '—'}</div>
                </div>
                <div className="rounded-lg border border-white/[0.08] bg-black/25 p-2">
                  <div className="text-slate-400">权重指纹</div>
                  <div className="mt-0.5 font-mono text-slate-200">{activeResult.evidence.weights_sha256?.slice(0, 16) ?? '—'}</div>
                </div>
                <div className="rounded-lg border border-white/[0.08] bg-black/25 p-2">
                  <div className="text-slate-400">参数指纹</div>
                  <div className="mt-0.5 font-mono text-slate-200">{activeResult.evidence.params_sha256 ?? '—'}</div>
                </div>
                <div className="rounded-lg border border-white/[0.08] bg-black/25 p-2">
                  <div className="text-slate-400">覆盖标的 / 柱数</div>
                  <div className="mt-0.5 font-mono text-slate-200">
                    {activeResult.evidence.data_digest?.symbols ?? 0} 只 / {activeResult.evidence.data_digest?.rows ?? 0} 根
                  </div>
                </div>
              </div>
              {activeResult.evidence.causality_audit?.message && (
                <p className="mt-2 text-slate-300">{activeResult.evidence.causality_audit.message}</p>
              )}
              {activeResult.evidence.window_note && (
                <p className="mt-1 text-amber-300">{activeResult.evidence.window_note}</p>
              )}
            </details>
          )}

          {/* 净值曲线 + 水下回撤 */}
          <section className="panel space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold text-slate-100">账户净值对比曲线 vs SPY / QQQ / SMH 基准</span>
              <span className="text-slate-400">实线=模型净值 · 虚线=大盘/行业基准</span>
            </div>
            <div ref={equityChartRef} className="w-full overflow-hidden rounded-lg border border-slate-800" />
            <div className="text-xs font-medium text-slate-300">当前选中模型水下动态回撤（Underwater Drawdown %）</div>
            <div ref={ddChartRef} className="w-full overflow-hidden rounded-lg border border-slate-800" />
          </section>

          {/* K线打点回放 + 白盒五要素/SHAP 中文归因 */}
          {activeResult && (
            <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_390px]">
              <section className="panel space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-slate-100">单票 K 线买卖打点回放</span>
                  <div className="flex flex-wrap gap-1">
                    {activeResult.symbols.map(sym => (
                      <button
                        key={sym}
                        type="button"
                        onClick={() => setInspectSymbol(sym)}
                        className={`rounded-lg px-2.5 py-1 text-xs font-medium ${
                          inspectSymbol === sym ? 'bg-sky-600 text-white' : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                        }`}
                      >
                        {sym}
                      </button>
                    ))}
                  </div>
                </div>
                <div ref={klineChartRef} className="w-full overflow-hidden rounded-lg border border-slate-800" />

                <div className="max-h-[260px] overflow-auto">
                  <table className="w-full text-left text-xs">
                    <thead>
                      <tr className="border-b border-slate-700/60 text-slate-400">
                        <th className="py-1.5 pr-2">成交时间</th>
                        <th className="py-1.5 pr-2">标的</th>
                        <th className="py-1.5 pr-2">方向</th>
                        <th className="py-1.5 pr-2">成交价</th>
                        <th className="py-1.5 pr-2">股数</th>
                        <th className="py-1.5 pr-2">胜率/白盒分</th>
                        <th className="py-1.5">盈亏 / 退出原因</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeResult.orders.map(o => (
                        <tr
                          key={o.order_id}
                          onClick={() => {
                            setSelectedOrder(o)
                            setInspectSymbol(o.symbol)
                          }}
                          className={`cursor-pointer border-b border-slate-800/70 ${
                            selectedOrder?.order_id === o.order_id ? 'bg-sky-500/15' : 'hover:bg-slate-800/40'
                          }`}
                        >
                          <td className="py-1.5 pr-2 text-slate-400">{fmtTs(o.fill_time)}</td>
                          <td className="py-1.5 pr-2 font-semibold text-slate-100">{o.symbol}</td>
                          <td className={`py-1.5 pr-2 font-semibold ${o.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                            {o.side === 'BUY' ? '买入' : '卖出'}
                          </td>
                          <td className="py-1.5 pr-2">${fmt(o.fill_price)}</td>
                          <td className="py-1.5 pr-2">{o.shares}</td>
                          <td className="py-1.5 pr-2 text-sky-300">
                            {o.win_probability != null ? `${(o.win_probability * 100).toFixed(1)}%` : `${o.explanation.sub_scores.total.toFixed(0)}分`}
                          </td>
                          <td className="py-1.5">
                            {o.realized_pnl != null ? (
                              <span className={o.realized_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                                ${o.realized_pnl >= 0 ? '+' : ''}{fmt(o.realized_pnl)} ({o.exit_reason ?? ''})
                              </span>
                            ) : (
                              <span className="text-slate-400">{o.explanation.strategy_name}</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              {/* 右侧白盒五要素 + TreeSHAP 中文归因抽屉 */}
              <section className="panel space-y-3 p-4 text-xs">
                <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
                  <Sparkles size={15} className="text-amber-400" /> 单笔白盒归因 &amp; SHAP 拆解
                </div>
                {activeExplanation ? (
                  <div className="space-y-3">
                    <div className="rounded-xl border border-slate-700/70 bg-slate-900/50 p-3">
                      <div className="font-semibold text-sky-300">{activeExplanation.strategy_name}</div>
                      <div className="mt-1 text-slate-300">{activeExplanation.summary_cn}</div>
                    </div>

                    <div>
                      <div className="mb-1 font-semibold text-slate-200">1. 前置宏观与大周期门控</div>
                      <div className="rounded-lg bg-slate-900/40 p-2 text-slate-300">{activeExplanation.regime_check}</div>
                    </div>

                    <div>
                      <div className="mb-1 font-semibold text-slate-200">2. 量化入场触发条件</div>
                      <ul className="list-disc space-y-1 pl-4 text-slate-300">
                        {activeExplanation.entry_conditions.map((cond, idx) => (
                          <li key={idx}>{cond}</li>
                        ))}
                      </ul>
                    </div>

                    <div>
                      <div className="mb-1 font-semibold text-slate-200">3. 白盒规则四维子评分（{activeExplanation.sub_scores.total}/100）</div>
                      <div className="grid grid-cols-2 gap-1.5 text-[11px]">
                        <div className="rounded bg-slate-900/50 px-2 py-1">趋势契合: {activeExplanation.sub_scores.trend}/30</div>
                        <div className="rounded bg-slate-900/50 px-2 py-1">形态质量: {activeExplanation.sub_scores.pattern}/30</div>
                        <div className="rounded bg-slate-900/50 px-2 py-1">量价配合: {activeExplanation.sub_scores.volume}/20</div>
                        <div className="rounded bg-slate-900/50 px-2 py-1">大盘共振: {activeExplanation.sub_scores.macro}/20</div>
                      </div>
                    </div>

                    {activeExplanation.shap_top5.length > 0 && (
                      <div>
                        <div className="mb-1 font-semibold text-slate-200">4. LightGBM Top-5 TreeSHAP 贡献</div>
                        <div className="space-y-1">
                          {activeExplanation.shap_top5.map(item => (
                            <div key={item.feature} className="flex items-center justify-between rounded bg-slate-900/50 px-2 py-1 text-[11px]">
                              <span className="text-slate-300">{item.feature_cn} ({item.value})</span>
                              <span className={item.contribution >= 0 ? 'font-semibold text-emerald-400' : 'font-semibold text-rose-400'}>
                                {item.contribution >= 0 ? '+' : ''}{item.contribution}
                              </span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="text-slate-400">运行回测并在左侧交割单中点击任意记录，查看完整白盒五要素与 TreeSHAP 中文决策原因。</div>
                )}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  )
})
