import { memo, useCallback, useEffect, useState } from 'react'
import { Activity, Bell, Pause, Play, RefreshCw, RotateCcw, ShieldAlert, ShieldCheck, Sparkles, Zap } from 'lucide-react'
import {
  api,
  errorText,
  fmt,
  type LivePortfolioSnapshot,
  type LiveSignalRecord,
  type MarketRegimeSnapshot,
  type ModelManifest,
} from '../api'

function fmtTs(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export default memo(function StrategyPage({
  notify,
}: {
  notify: (text: string) => void
}) {
  const [regime, setRegime] = useState<MarketRegimeSnapshot | null>(null)
  const [models, setModels] = useState<ModelManifest[]>([])
  const [portfolio, setPortfolio] = useState<LivePortfolioSnapshot | null>(null)
  const [selectedSignal, setSelectedSignal] = useState<LiveSignalRecord | null>(null)

  const [modelVersion, setModelVersion] = useState<string>('v0.1.0-lgbm-tech-v1')
  const [initialCapital, setInitialCapital] = useState<number>(50000)
  const [executionInterval, setExecutionInterval] = useState<'5m' | '15m'>('15m')
  const [symbolsText, setSymbolsText] = useState<string>('SNDK,MU,NVDA,AMD,AVGO,INTC,MSFT,META')
  const [notifyRas, setNotifyRas] = useState<boolean>(false)
  const [busy, setBusy] = useState<boolean>(false)

  const refreshAll = useCallback(async () => {
    try {
      const [reg, mList, snap] = await Promise.all([
        api<MarketRegimeSnapshot>('/quant/market-regime'),
        api<ModelManifest[]>('/quant/models'),
        api<LivePortfolioSnapshot>('/quant/live/session?session_id=default-live'),
      ])
      setRegime(reg)
      setModels(mList)
      setPortfolio(snap)
      setModelVersion(snap.model_version)
      setInitialCapital(snap.initial_capital)
      setExecutionInterval(snap.execution_interval)
      setSymbolsText(snap.symbols.join(','))
      setNotifyRas(snap.notify_ras)
      if (!selectedSignal && snap.recent_signals.length > 0) {
        setSelectedSignal(snap.recent_signals[0])
      }
    } catch (error) {
      notify(errorText(error))
    }
  }, [notify, selectedSignal])

  useEffect(() => {
    void refreshAll()
    const timer = window.setInterval(() => {
      void api<LivePortfolioSnapshot>('/quant/live/session?session_id=default-live')
        .then(setPortfolio)
        .catch(() => undefined)
    }, 15_000)
    return () => window.clearInterval(timer)
  }, [refreshAll])

  const saveSessionConfig = async (reset = false) => {
    const syms = symbolsText.split(/[,，\s]+/).map(s => s.trim().toUpperCase()).filter(Boolean)
    setBusy(true)
    try {
      const snap = await api<LivePortfolioSnapshot>('/quant/live/session', 'PUT', {
        session_id: 'default-live',
        model_version: modelVersion,
        initial_capital: initialCapital,
        execution_interval: executionInterval,
        symbols: syms,
        notify_ras: notifyRas,
        reset,
      })
      setPortfolio(snap)
      notify(reset ? '已按新配置重置纯净模拟盘' : '实时模拟盘配置已保存')
    } catch (error) {
      notify(errorText(error))
    } finally {
      setBusy(false)
    }
  }

  const controlSession = async (action: 'start' | 'pause' | 'step' | 'reset') => {
    setBusy(true)
    try {
      const snap = await api<LivePortfolioSnapshot>(`/quant/live/session/${action}?session_id=default-live`, 'POST')
      setPortfolio(snap)
      if (snap.recent_signals.length > 0) setSelectedSignal(snap.recent_signals[0])
      const labels = {
        start: '实时模拟盯盘已启动并完成首轮巡检',
        pause: '实时模拟盯盘已暂停',
        step: '已完成一次全标的实时信号扫描与模拟撮合',
        reset: '实时模拟盘资金与持仓已重置',
      }
      notify(labels[action])
    } catch (error) {
      notify(errorText(error))
    } finally {
      setBusy(false)
    }
  }

  const regimeBadgeClass =
    regime?.regime === 'BULL_TREND'
      ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-300'
      : regime?.regime === 'RISK_OFF'
        ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
        : 'border-amber-500/50 bg-amber-500/15 text-amber-300'

  return (
    <div className="mx-auto max-w-[1920px] space-y-4 p-4">
      {portfolio?.halt_reason && (
        <section role="alert" className="panel space-y-2 !border-amber-500/60 !bg-amber-500/10 p-4 text-xs text-amber-100">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-semibold text-amber-200">
              <ShieldAlert size={16} /> 模拟盘指纹变更熔断已暂停
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="button"
                disabled={busy}
                onClick={() => void (async () => {
                  setBusy(true)
                  try {
                    const updated = await api<LivePortfolioSnapshot>('/quant/live/session/confirm-snapshot?session_id=default-live', 'POST')
                    setPortfolio(updated)
                    notify('已确认新模型指纹快照并解除熔断')
                  } catch (error) {
                    notify(errorText(error))
                  } finally {
                    setBusy(false)
                  }
                })()}
              >
                确认新快照并解除熔断
              </button>
              <button type="button" className="button" disabled={busy} onClick={() => void controlSession('reset')}>
                重置模拟盘
              </button>
            </div>
          </div>
          <p>{portfolio.halt_reason}</p>
          {portfolio.weights_sha256 && <p className="font-mono text-[11px] text-amber-200/80">原冻结指纹：{portfolio.weights_sha256.slice(0, 12)}</p>}
        </section>
      )}
      {/* 顶部三层大盘宏观温度矩阵 */}
      <section className="panel space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold text-slate-100">
              <Activity size={16} className="text-sky-400" /> 实时开盘模拟测试工作台
            </h2>
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">
              <ShieldCheck size={13} /> 100% 物理隔离汇丰真实交易 · 零费率纯净沙盒
            </span>
            {portfolio?.weights_sha256 && (
              <span className="rounded-full border border-white/10 bg-white/[0.04] px-2.5 py-0.5 font-mono text-[11px] text-slate-300" title={`冻结指纹：${portfolio.weights_sha256}`}>
                指纹 {portfolio.weights_sha256.slice(0, 12)}
              </span>
            )}
            {regime && (
              <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${regimeBadgeClass}`}>
                {regime.regime_label_cn} · 仓位系数 {Math.round(regime.position_scale * 100)}%
              </span>
            )}
          </div>
          <button type="button" className="button" onClick={() => void refreshAll()}>
            <RefreshCw size={14} /> 刷新宏观与账户
          </button>
        </div>

        {regime && (
          <>
            <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-9">
              {regime.indices.map(idx => {
                const up = (idx.change_pct ?? 0) >= 0
                return (
                  <div key={idx.symbol} className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-2.5 text-xs">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-100">{idx.symbol}</span>
                      <span className="text-[10px] text-slate-400">{idx.label}</span>
                    </div>
                    <div className="mt-1 flex items-baseline justify-between">
                      <span className="font-mono text-sm font-semibold text-slate-100">{fmt(idx.price)}</span>
                      <span className={up ? 'text-emerald-400' : 'text-rose-400'}>
                        {idx.change_pct != null ? `${idx.change_pct >= 0 ? '+' : ''}${idx.change_pct}%` : '—'}
                      </span>
                    </div>
                    <div className="mt-0.5 text-[10px] text-slate-400">结构：{idx.trend_status}</div>
                  </div>
                )
              })}
            </div>
            <div className="text-xs text-slate-300">
              宏观门控研判：{regime.reasons.join('；')}
              {regime.smh_vs_qqq_5d_pct != null && ` · SMH 5日相对 QQQ ${regime.smh_vs_qqq_5d_pct >= 0 ? '+' : ''}${regime.smh_vs_qqq_5d_pct}%`}
            </div>
          </>
        )}
      </section>

      {/* 沙盒控制条 + 账户 KPI */}
      <div className="grid gap-4 lg:grid-cols-[400px_minmax(0,1fr)]">
        <section className="panel space-y-3 p-4 text-xs">
          <div className="flex items-center justify-between">
            <span className="text-sm font-semibold text-slate-100">模拟盘策略挂载与控制</span>
            <span className={`rounded-full px-2 py-0.5 font-semibold ${portfolio?.status === 'running' ? 'bg-emerald-500/20 text-emerald-300' : 'bg-slate-700 text-slate-300'}`}>
              {portfolio?.status === 'running' ? '自动盯盘运行中' : '已暂停'}
            </span>
          </div>

          <label className="block">
            <span className="mb-1 block text-slate-300">挂载决策模型版本</span>
            <select
              value={modelVersion}
              onChange={e => setModelVersion(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1.5 text-xs text-slate-100"
            >
              {models.map(m => (
                <option key={m.version} value={m.version}>
                  {m.version} — {m.name}
                </option>
              ))}
            </select>
          </label>

          <div className="grid grid-cols-2 gap-2">
            <label className="block">
              <span className="mb-1 block text-slate-300">初始模拟本金 ($)</span>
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
              <span className="mb-1 block text-slate-300">主动择时周期</span>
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

          <label className="block">
            <span className="mb-1 block text-slate-300">盯盘科技股池（含 SNDK）</span>
            <input
              value={symbolsText}
              onChange={e => setSymbolsText(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-900/70 px-2.5 py-1.5 text-xs text-slate-100"
            />
          </label>

          <label className="flex items-center gap-2 rounded-lg border border-slate-700/70 bg-slate-900/40 p-2 text-slate-200">
            <input
              type="checkbox"
              className="accent-sky-400"
              checked={notifyRas}
              onChange={e => setNotifyRas(e.target.checked)}
            />
            <Bell size={14} className="text-amber-300" />
            <span>触发模拟买卖同步推送 Ras 手机通知（带 [模型模拟盘] 标签）</span>
          </label>

          <div className="flex flex-wrap gap-2 pt-1">
            <button type="button" disabled={busy} className="button" onClick={() => void saveSessionConfig(false)}>
              保存挂载配置
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void controlSession(portfolio?.status === 'running' ? 'pause' : 'start')}
              className={`inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 font-semibold text-white ${
                portfolio?.status === 'running' ? 'bg-amber-600 hover:bg-amber-500' : 'bg-emerald-600 hover:bg-emerald-500'
              }`}
            >
              {portfolio?.status === 'running' ? <Pause size={14} /> : <Play size={14} />}
              {portfolio?.status === 'running' ? '暂停盯盘' : '启动实时模拟'}
            </button>
            <button type="button" disabled={busy} className="button" onClick={() => void controlSession('step')}>
              <Zap size={14} className="text-sky-400" /> 立即扫描一次
            </button>
            <button type="button" disabled={busy} className="button" onClick={() => void controlSession('reset')}>
              <RotateCcw size={14} className="text-rose-400" /> 重置账本
            </button>
          </div>
        </section>

        {/* 右侧：虚拟净值 KPI + 持仓明细 */}
        <section className="panel space-y-4 p-4">
          {portfolio && (
            <>
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-3">
                  <div className="text-xs text-slate-400">模拟总净值</div>
                  <div className="mt-1 text-lg font-bold text-slate-100">${fmt(portfolio.total_equity)}</div>
                </div>
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-3">
                  <div className="text-xs text-slate-400">可用虚拟现金</div>
                  <div className="mt-1 text-lg font-bold text-slate-100">${fmt(portfolio.cash)}</div>
                </div>
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-3">
                  <div className="text-xs text-slate-400">累计总盈亏</div>
                  <div className={`mt-1 text-lg font-bold ${portfolio.total_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                    ${portfolio.total_pnl >= 0 ? '+' : ''}{fmt(portfolio.total_pnl)} ({portfolio.total_pnl_pct >= 0 ? '+' : ''}{portfolio.total_pnl_pct}%)
                  </div>
                </div>
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-3">
                  <div className="text-xs text-slate-400">浮动盈亏 / 已实现</div>
                  <div className="mt-1 text-sm font-semibold text-slate-200">
                    浮 ${fmt(portfolio.unrealized_pnl)} / 实 ${fmt(portfolio.realized_pnl)}
                  </div>
                </div>
                <div className="rounded-xl border border-slate-700/60 bg-slate-900/50 p-3">
                  <div className="text-xs text-slate-400">最近扫描时间</div>
                  <div className="mt-1 text-xs font-medium text-slate-300">
                    {portfolio.last_scan_at ? new Date(portfolio.last_scan_at).toLocaleString('zh-CN', { hour12: false }) : '尚未扫描'}
                  </div>
                </div>
              </div>

              <div>
                <div className="mb-2 flex items-center justify-between text-xs font-semibold text-slate-200">
                  <span>当前模拟虚拟持仓 ({portfolio.positions.length})</span>
                  <span className="text-slate-400">含 1m/实时防线距离监控</span>
                </div>
                {portfolio.positions.length === 0 ? (
                  <div className="rounded-xl border border-dashed border-slate-700 p-4 text-center text-xs text-slate-400">
                    当前无模拟持仓，可点击「立即扫描一次」或启动自动盯盘等待买点信号触发。
                  </div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-slate-700/60 text-slate-400">
                          <th className="py-1.5 pr-3">标的 / 赛道</th>
                          <th className="py-1.5 pr-3">股数</th>
                          <th className="py-1.5 pr-3">成本价</th>
                          <th className="py-1.5 pr-3">现价</th>
                          <th className="py-1.5 pr-3">硬止损防线</th>
                          <th className="py-1.5 pr-3">距止损</th>
                          <th className="py-1.5">未变现盈亏</th>
                        </tr>
                      </thead>
                      <tbody>
                        {portfolio.positions.map(p => (
                          <tr key={p.symbol} className="border-b border-slate-800/70">
                            <td className="py-2 pr-3 font-semibold text-slate-100">
                              {p.symbol} <span className="text-[10px] font-normal text-slate-400">{p.sector ?? ''}</span>
                            </td>
                            <td className="py-2 pr-3">{p.shares}</td>
                            <td className="py-2 pr-3">${fmt(p.avg_cost)}</td>
                            <td className="py-2 pr-3">${fmt(p.current_price)}</td>
                            <td className="py-2 pr-3 text-amber-300">${fmt(p.stop_loss_price)}</td>
                            <td className="py-2 pr-3">{p.dist_to_stop_pct}%</td>
                            <td className={`py-2 font-semibold ${p.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                              ${p.unrealized_pnl >= 0 ? '+' : ''}{fmt(p.unrealized_pnl)} ({p.unrealized_pnl_pct}%)
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}
        </section>
      </div>

      {/* 底部：实时决策信号流 + 白盒中文归因面板 */}
      {portfolio && (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_400px]">
          <section className="panel space-y-3 p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-slate-100">实时盯盘信号与模拟成交日志 ({portfolio.recent_signals.length})</h3>
              <span className="text-xs text-slate-400">记录买入、止损卖出、风控拦截与观望扫描明细</span>
            </div>
            <div className="max-h-[320px] space-y-1.5 overflow-y-auto pr-1 text-xs">
              {portfolio.recent_signals.map(sig => {
                const badge =
                  sig.action === 'BUY_EXECUTED'
                    ? 'bg-emerald-500/20 text-emerald-300'
                    : sig.action === 'SELL_EXECUTED'
                      ? 'bg-rose-500/20 text-rose-300'
                      : sig.action === 'REJECTED'
                        ? 'bg-amber-500/20 text-amber-300'
                        : 'bg-slate-800 text-slate-400'
                return (
                  <button
                    key={sig.signal_id}
                    type="button"
                    onClick={() => setSelectedSignal(sig)}
                    className={`w-full rounded-xl border p-2.5 text-left transition ${
                      selectedSignal?.signal_id === sig.signal_id
                        ? 'border-sky-500/60 bg-sky-500/10'
                        : 'border-slate-700/60 bg-slate-900/40 hover:border-slate-600'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-slate-100">{sig.symbol}</span>
                        <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${badge}`}>{sig.action}</span>
                        <span className="text-slate-300">{sig.strategy_name}</span>
                      </div>
                      <span className="text-[11px] text-slate-400">{fmtTs(sig.timestamp)} · ${fmt(sig.price)}</span>
                    </div>
                    <div className="mt-1 text-slate-300">{sig.summary_cn}</div>
                  </button>
                )
              })}
              {portfolio.recent_signals.length === 0 && (
                <div className="rounded-xl border border-dashed border-slate-700 p-6 text-center text-slate-400">
                  暂无扫描日志，请点击上方「立即扫描一次」查看每只科技股实时状态。
                </div>
              )}
            </div>
          </section>

          <section className="panel space-y-3 p-4 text-xs">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Sparkles size={15} className="text-amber-400" /> 选中信号白盒诊断详情
            </div>
            {selectedSignal?.explanation ? (
              <div className="space-y-2.5">
                <div className="rounded-lg border border-slate-700/60 bg-slate-900/50 p-2.5 text-slate-200">
                  <div className="font-semibold text-sky-300">{selectedSignal.symbol} · {selectedSignal.explanation.strategy_name}</div>
                  <div className="mt-1">{selectedSignal.explanation.summary_cn}</div>
                </div>
                <div className="text-slate-300">
                  <span className="font-semibold text-slate-200">宏观门控：</span>{selectedSignal.explanation.regime_check}
                </div>
                <div>
                  <div className="mb-1 font-semibold text-slate-200">触发细则：</div>
                  <ul className="list-disc space-y-1 pl-4 text-slate-300">
                    {selectedSignal.explanation.entry_conditions.map((c, idx) => (
                      <li key={idx}>{c}</li>
                    ))}
                  </ul>
                </div>
                {selectedSignal.explanation.shap_top5.length > 0 && (
                  <div>
                    <div className="mb-1 font-semibold text-slate-200">LightGBM Top-5 SHAP 归因：</div>
                    {selectedSignal.explanation.shap_top5.map(item => (
                      <div key={item.feature} className="flex justify-between rounded bg-slate-900/50 px-2 py-1 text-[11px]">
                        <span>{item.feature_cn}</span>
                        <span className={item.contribution >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                          {item.contribution >= 0 ? '+' : ''}{item.contribution}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="flex items-start gap-2 rounded-xl bg-slate-900/40 p-3 text-slate-400">
                <ShieldAlert size={16} className="mt-0.5 shrink-0 text-slate-500" />
                <span>点击左侧触发买卖或拦截的信号记录，即可展开五要素白盒规则与 TreeSHAP 中文归因。</span>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  )
})
