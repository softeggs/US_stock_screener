import { memo, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Briefcase, ClipboardPaste, Lock, Pencil, Plus, RefreshCw, Terminal, Trash2, X } from 'lucide-react'
import {
  api, errorText, fmt, signed, trend,
  type Position, type PositionParseCandidate, type PositionParseResponse, type PositionSyncResponse, type PositionUpsert, type Quote,
} from '../api'

const sourceBadge: Record<Position['source'], string> = {
  hsbc_sync: '汇丰同步',
  paste: '粘贴导入',
  manual: '手动录入',
}

interface ModalProps {
  defaultSymbol: string
  editing: Position | null
  close: () => void
  onSaved: (positions: Position[], message: string) => void
}

function PositionSyncModal({ defaultSymbol, editing, close, onSaved }: ModalProps) {
  const [tab, setTab] = useState<'paste' | 'manual' | 'script'>(editing ? 'manual' : 'paste')
  const [rawText, setRawText] = useState('')
  const [candidates, setCandidates] = useState<PositionParseCandidate[]>([])
  const [warnings, setWarnings] = useState<string[]>([])
  const [replaceAll, setReplaceAll] = useState(true)
  const [autoWatch, setAutoWatch] = useState(true)
  const [parsing, setParsing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  // 手动录入表单状态
  const [symbol, setSymbol] = useState(editing?.symbol ?? defaultSymbol)
  const [shares, setShares] = useState(editing ? String(editing.shares) : '')
  const [available, setAvailable] = useState(editing ? String(editing.available_shares) : '')
  const [avgCost, setAvgCost] = useState(editing ? String(editing.avg_cost) : '')
  const [note, setNote] = useState(editing?.note ?? '')

  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { dialog.current?.showModal() }, [])

  async function handleParse() {
    if (!rawText.trim()) return
    setParsing(true); setError('')
    try {
      const res = await api<PositionParseResponse>('/positions/parse-hsbc', 'POST', { raw_text: rawText })
      setCandidates(res.items)
      setWarnings(res.warnings)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setParsing(false)
    }
  }

  async function handleConfirmSync() {
    if (!candidates.length || saving) return
    setSaving(true); setError('')
    try {
      const payload = {
        positions: candidates.map(item => ({
          symbol: item.symbol,
          shares: item.shares,
          available_shares: item.available_shares,
          avg_cost: item.avg_cost,
          source: 'paste' as const,
          note: '',
        })),
        replace_all: replaceAll,
        auto_watch: autoWatch,
      }
      const res = await api<PositionSyncResponse>('/positions/sync', 'POST', payload)
      onSaved(res.positions, `已同步 ${res.synced} 只持仓`)
      close()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSaving(false)
    }
  }

  async function handleManualSubmit(event: FormEvent) {
    event.preventDefault()
    if (saving) return
    const sharesNum = Number(shares)
    const costNum = Number(avgCost)
    const availNum = available.trim() === '' ? sharesNum : Number(available)
    if (!symbol.trim() || !(sharesNum > 0) || !(costNum > 0) || availNum < 0 || availNum > sharesNum) {
      setError('请检查输入：股数与成本必须大于 0，且可交易股数不能大于总股数。')
      return
    }
    setSaving(true); setError('')
    try {
      const cleanSymbol = symbol.trim().toUpperCase()
      const draft: PositionUpsert = {
        symbol: cleanSymbol,
        shares: sharesNum,
        available_shares: availNum,
        avg_cost: costNum,
        source: 'manual',
        note: note.trim(),
      }
      await api<Position>(`/positions/${encodeURIComponent(cleanSymbol)}`, 'PUT', draft)
      const list = await api<Position[]>('/positions')
      onSaved(list, `已保存 ${cleanSymbol} 持仓`)
      close()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSaving(false)
    }
  }

  return <dialog ref={dialog} onCancel={event => { event.preventDefault(); if (!saving) close() }} className="apple-dialog w-[min(94vw,600px)]" aria-labelledby="pos-modal-title">
    <div className="panel-title">
      <Briefcase size={17} />
      <h2 id="pos-modal-title">{editing ? `编辑持仓 · ${editing.symbol}` : '持仓同步与录入'}</h2>
      <button className="icon ml-auto" onClick={close} disabled={saving} aria-label="关闭弹窗"><X size={17} /></button>
    </div>
    <div className="space-y-4 p-5">
      <div className="segmented-control grid w-full grid-cols-3" role="tablist">
        <button type="button" role="tab" aria-pressed={tab === 'paste'} onClick={() => { setTab('paste'); setError('') }}><ClipboardPaste size={13} className="mr-1 inline" />汇丰粘贴同步</button>
        <button type="button" role="tab" aria-pressed={tab === 'manual'} onClick={() => { setTab('manual'); setError('') }}><Plus size={13} className="mr-1 inline" />手动录入</button>
        <button type="button" role="tab" aria-pressed={tab === 'script'} onClick={() => { setTab('script'); setError('') }}><Terminal size={13} className="mr-1 inline" />网页一键脚本</button>
      </div>

      {tab === 'paste' && <div className="space-y-3">
        <label className="field">
          从汇丰香港网银「持仓」页面直接框选表格复制并粘贴到此处
          <textarea
            rows={6}
            className="w-full rounded-xl border border-white/10 bg-black/30 p-3 font-mono text-xs text-slate-100 outline-none focus:border-sky-400/60"
            value={rawText}
            onChange={event => setRawText(event.target.value)}
            placeholder={'支持整表复制，例如：\nSNDK\nSANDISK US\n93.250 +3.650 +4.07%\n4 (2)\n美元 373.000\n+14.760 +4.12%'}
          />
        </label>
        <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
          <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={replaceAll} onChange={e => setReplaceAll(e.target.checked)} />覆盖全部旧持仓</label>
          <label className="inline-flex items-center gap-1.5"><input type="checkbox" checked={autoWatch} onChange={e => setAutoWatch(e.target.checked)} />自动加入自选股</label>
          <button type="button" className="button ml-auto" disabled={parsing || !rawText.trim()} onClick={() => void handleParse()}>
            {parsing ? '解析中…' : '解析预览'}
          </button>
        </div>

        {warnings.length > 0 && <div className="space-y-1 rounded-xl border border-amber-400/30 bg-amber-400/10 p-3 text-xs text-amber-200">
          {warnings.map((w, i) => <p key={i}>• {w}</p>)}
        </div>}

        {candidates.length > 0 && <div className="overflow-hidden rounded-xl border border-white/10 bg-black/25">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/10 text-slate-400">
              <tr><th className="px-3 py-2">代码</th><th className="px-3 py-2">总股数</th><th className="px-3 py-2">可交易</th><th className="px-3 py-2">反推成本</th><th className="px-3 py-2">参考盈亏</th></tr>
            </thead>
            <tbody className="divide-y divide-white/[0.06] font-mono">
              {candidates.map(item => <tr key={item.symbol}>
                <td className="px-3 py-2 font-semibold text-sky-300">{item.symbol}</td>
                <td className="px-3 py-2">{fmt(item.shares, item.shares % 1 === 0 ? 0 : 2)}</td>
                <td className="px-3 py-2">{fmt(item.available_shares, item.available_shares % 1 === 0 ? 0 : 2)}</td>
                <td className="px-3 py-2 text-amber-300">${fmt(item.avg_cost, 3)}</td>
                <td className={`px-3 py-2 ${trend(item.unrealized_pnl)}`}>{signed(item.unrealized_pnl)}</td>
              </tr>)}
            </tbody>
          </table>
        </div>}

        {error && <p role="alert" className="text-xs text-amber-300">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="button" onClick={close} disabled={saving}>取消</button>
          <button type="button" className="primary" disabled={!candidates.length || saving} onClick={() => void handleConfirmSync()}>
            {saving ? '同步中…' : `确认同步 (${candidates.length})`}
          </button>
        </div>
      </div>}

      {tab === 'manual' && <form className="space-y-3" onSubmit={handleManualSubmit}>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">股票代码<input required value={symbol} disabled={Boolean(editing)} onChange={e => setSymbol(e.target.value.toUpperCase())} placeholder="如 SNDK" /></label>
          <label className="field">持仓均价（USD）<input required type="number" min="0.0001" step="any" value={avgCost} onChange={e => setAvgCost(e.target.value)} placeholder="如 89.56" /></label>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">总持仓股数<input required type="number" min="0.0001" step="any" value={shares} onChange={e => setShares(e.target.value)} placeholder="如 4" /></label>
          <label className="field">可交易股数（留空同总股数）<input type="number" min="0" step="any" value={available} onChange={e => setAvailable(e.target.value)} placeholder="挂单冻结时填写剩余可卖数" /></label>
        </div>
        <label className="field">备注<input value={note} onChange={e => setNote(e.target.value)} placeholder="可选，如：挂单 2 股 @ 94.90" maxLength={500} /></label>
        {error && <p role="alert" className="text-xs text-amber-300">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="button" onClick={close} disabled={saving}>取消</button>
          <button className="primary" disabled={saving}>{saving ? '保存中…' : '保存持仓'}</button>
        </div>
      </form>}

      {tab === 'script' && <div className="space-y-3 text-xs leading-relaxed text-slate-300">
        <p>已为你准备好汇丰香港网银一键同步油猴脚本，只在你主动点击按钮时读取当前已打开页面的持仓表格，不接触密码与登录凭据：</p>
        <div className="rounded-xl border border-white/10 bg-black/30 p-3 font-mono text-[11px] text-sky-300">
          scripts/hsbc_positions_sync.user.js
        </div>
        <ol className="list-decimal space-y-1.5 pl-4 text-slate-300">
          <li>在浏览器安装 <b>Tampermonkey（篡改猴）</b> 或 <b>Violentmonkey</b> 扩展。</li>
          <li>打开扩展管理面板 → 新建脚本 → 粘贴项目根目录 <code className="text-sky-300">scripts/hsbc_positions_sync.user.js</code> 的完整内容并保存。</li>
          <li>登录汇丰香港网银并切换到美股「持仓」页面，点击右下角悬浮按钮 <b>「同步持仓到看盘」</b> 即可单向推送至本工具，切回此页自动刷新。</li>
        </ol>
        <div className="flex justify-end">
          <button type="button" className="button" onClick={close}>知道了</button>
        </div>
      </div>}
    </div>
  </dialog>
}

interface PanelProps {
  positions: Position[]
  quotes: Record<string, Quote>
  selected: string
  select: (symbol: string) => void
  onChange: (positions: Position[], message?: string) => void
  onRefresh: () => Promise<void>
  notify: (text: string) => void
}

export default memo(function PositionsPanel({ positions, quotes, selected, select, onChange, onRefresh, notify }: PanelProps) {
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<Position | null>(null)
  const [refreshing, setRefreshing] = useState(false)

  const rows = useMemo(() => {
    const computed = positions.map(pos => {
      const livePrice = quotes[pos.symbol]?.price ?? pos.avg_cost
      const costBasis = pos.avg_cost * pos.shares
      const marketValue = livePrice * pos.shares
      const pnl = marketValue - costBasis
      const pnlPct = costBasis > 0 ? (pnl / costBasis) * 100 : 0
      const frozen = Math.max(0, Number((pos.shares - pos.available_shares).toFixed(6)))
      return { pos, livePrice, costBasis, marketValue, pnl, pnlPct, frozen }
    })
    const totalMv = computed.reduce((sum, item) => sum + item.marketValue, 0)
    const totalCost = computed.reduce((sum, item) => sum + item.costBasis, 0)
    const totalPnl = totalMv - totalCost
    const totalPnlPct = totalCost > 0 ? (totalPnl / totalCost) * 100 : 0
    return {
      items: computed.map(item => ({ ...item, weightPct: totalMv > 0 ? (item.marketValue / totalMv) * 100 : 0 })),
      totalMv,
      totalCost,
      totalPnl,
      totalPnlPct,
    }
  }, [positions, quotes])

  async function removePosition(symbol: string) {
    try {
      await api(`/positions/${encodeURIComponent(symbol)}`, 'DELETE')
      onChange(positions.filter(p => p.symbol !== symbol), `已移除 ${symbol} 持仓`)
    } catch (e) {
      notify(errorText(e))
    }
  }

  async function handleRefresh() {
    setRefreshing(true)
    try { await onRefresh() }
    finally { setRefreshing(false) }
  }

  return <>
    <section className="panel overflow-hidden">
      <div className="panel-title">
        <Briefcase size={16} />
        <span>持仓监看</span>
        <span className="text-xs font-normal text-slate-400">({positions.length})</span>
        <div className="ml-auto flex items-center gap-1.5">
          <button className="icon" title="刷新同步状态" onClick={() => void handleRefresh()} disabled={refreshing} aria-label="刷新持仓">
            <RefreshCw size={13} className={refreshing ? 'animate-spin' : ''} />
          </button>
          <button className="chip active inline-flex items-center gap-1" onClick={() => { setEditing(null); setModalOpen(true) }}>
            <ClipboardPaste size={12} /> 同步 / 录入
          </button>
        </div>
      </div>

      {positions.length === 0 ? (
        <div className="space-y-2 p-4">
          <p className="muted">尚未同步持仓。点击右上角「同步 / 录入」粘贴汇丰持仓表，或使用油猴脚本一键推送。</p>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-3 gap-2 border-b border-white/[0.06] bg-black/20 px-4 py-2.5 text-xs">
            <div>
              <div className="text-[11px] text-slate-400">总市值</div>
              <div className="font-mono text-sm font-semibold text-slate-100">${fmt(rows.totalMv)}</div>
            </div>
            <div>
              <div className="text-[11px] text-slate-400">总成本</div>
              <div className="font-mono text-sm text-slate-300">${fmt(rows.totalCost)}</div>
            </div>
            <div className="text-right">
              <div className="text-[11px] text-slate-400">未变现盈亏</div>
              <div className={`font-mono text-sm font-semibold ${trend(rows.totalPnl)}`}>{signed(rows.totalPnl)}</div>
              <div className={`font-mono text-[11px] ${trend(rows.totalPnl)}`}>{signed(rows.totalPnlPct, '%')}</div>
            </div>
          </div>

          <ul className="divide-y divide-white/[0.05]">
            {rows.items.map(({ pos, livePrice, marketValue, pnl, pnlPct, frozen, weightPct }) => {
              const active = pos.symbol === selected
              return <li key={pos.symbol} className={`space-y-1.5 px-4 py-3 text-xs transition-colors hover:bg-white/[0.03] ${active ? 'bg-sky-400/[0.06]' : ''}`}>
                <div className="flex items-center justify-between gap-2">
                  <button type="button" className="flex items-center gap-2 text-left" onClick={() => select(pos.symbol)}>
                    <span className="font-mono text-sm font-semibold text-slate-100 hover:text-sky-300">{pos.symbol}</span>
                    <span className="rounded bg-white/[0.07] px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                      {fmt(pos.shares, pos.shares % 1 === 0 ? 0 : 2)} 股
                    </span>
                    {frozen > 0 && <span className="inline-flex items-center gap-0.5 rounded bg-amber-400/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300" title="挂单冻结股数">
                      <Lock size={10} /> 冻结 {fmt(frozen, frozen % 1 === 0 ? 0 : 2)}
                    </span>}
                  </button>
                  <div className="flex items-center gap-1">
                    <button className="icon" title="编辑持仓" aria-label={`编辑 ${pos.symbol}`} onClick={() => { setEditing(pos); setModalOpen(true) }}><Pencil size={12} /></button>
                    <button className="icon" title="删除持仓" aria-label={`删除 ${pos.symbol}`} onClick={() => void removePosition(pos.symbol)}><Trash2 size={12} /></button>
                  </div>
                </div>
                <div className="flex items-baseline justify-between font-mono">
                  <div className="text-slate-400">
                    成本 <span className="text-amber-300">${fmt(pos.avg_cost)}</span> · 现价 <span className="text-slate-200">${fmt(livePrice)}</span>
                  </div>
                  <div className={`text-right font-medium ${trend(pnl)}`}>
                    {signed(pnl)} ({signed(pnlPct, '%')})
                  </div>
                </div>
                <div className="flex items-center justify-between text-[11px] text-slate-400">
                  <span>市值 ${fmt(marketValue)} · 占比 {fmt(weightPct, 1)}%</span>
                  <span className="text-[10px] text-slate-500">{sourceBadge[pos.source]}</span>
                </div>
                <div className="h-1 overflow-hidden rounded-full bg-white/[0.06]">
                  <div className="h-full rounded-full bg-sky-400/60" style={{ width: `${Math.min(100, Math.max(2, weightPct))}%` }} />
                </div>
              </li>
            })}
          </ul>
        </>
      )}
    </section>

    {modalOpen && <PositionSyncModal
      defaultSymbol={selected}
      editing={editing}
      close={() => setModalOpen(false)}
      onSaved={(next, message) => onChange(next, message)}
    />}
  </>
})
