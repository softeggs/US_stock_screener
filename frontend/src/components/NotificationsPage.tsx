import { memo, useCallback, useEffect, useState, type FormEvent } from 'react'
import { ArrowRight, BellRing, CheckCircle2, History, MessageSquareMore, Radar, RefreshCw, RotateCcw, Save, Send, ShieldAlert, SlidersHorizontal, Sparkles, Trash2 } from 'lucide-react'
import {
  api,
  errorText,
  fmt,
  sourceNames,
  type AlertDraft,
  type AlertFeedbackOptionId,
  type AlertItem,
  type DefenseLineEvaluation,
  type DefenseStatus,
  type NotificationHistoryItem,
  type NotificationSettings,
} from '../api'

type SubTab = 'rules' | 'radar' | 'history'

interface RelayStatus {
  state: 'enabled' | 'disabled' | 'configuration-error'
  origin: string
  outbox: Record<string, number>
  alert_feedback?: Record<string, number>
}

const DEFAULT_NOTIFICATION_SETTINGS: NotificationSettings = {
  defense_lines: {
    enabled: false,
    scope: 'positions_and_watchlist',
    custom_symbols: [],
    interval: '1d',
    warn_threshold_pct: 1.5,
    cooldown_minutes: 60,
    notify_pre_white: true,
    notify_break_white: true,
    notify_pre_yellow: true,
    notify_break_yellow: true,
    attach_chart: true,
  },
  alert_followup: {
    enabled: true,
    apply_to_all_price_alerts: false,
    apply_to_defense_lines: true,
    price_alert_options: ['positions', 'orders', 'defense_chart'],
    defense_line_options: ['positions', 'orders'],
    question_template: '{symbol} 预警已触发，是否需要补充以下信息？',
  },
}

const FOLLOWUP_OPTION_META: Array<{
  id: AlertFeedbackOptionId
  label: string
  actionDesc: string
  badge: string
}> = [
  {
    id: 'positions',
    label: '查看持仓信息',
    actionDesc: '自动回传本机同步的该标的持仓股数、成本均价与持仓快照图',
    badge: '持仓快照',
  },
  {
    id: 'orders',
    label: '查看待交易订单',
    actionDesc: '自动回传该标的及账户当前汇丰待成交挂单列表快照',
    badge: '挂单快照',
  },
  {
    id: 'defense_chart',
    label: '查看知行双线图',
    actionDesc: '实时计算白线 / 黄线防线边界并回传知行双线 K 线附图与研判',
    badge: '双线附图',
  },
]

const defenseStatusMeta: Record<DefenseStatus, { label: string; cls: string }> = {
  ABOVE_BOTH: { label: '双线上方', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-400/35' },
  PRE_BREAK_WHITE: { label: '白线边界预警', cls: 'bg-sky-500/20 text-sky-200 border-sky-400/40' },
  BROKEN_WHITE: { label: '破白线警戒', cls: 'bg-amber-500/20 text-amber-200 border-amber-400/40' },
  PRE_BREAK_YELLOW: { label: '黄线边界预警', cls: 'bg-orange-500/20 text-orange-200 border-orange-400/45' },
  BROKEN_YELLOW: { label: '破黄线走弱', cls: 'bg-rose-500/20 text-rose-200 border-rose-400/45' },
  BEARISH_STRUCTURE: { label: '空头结构', cls: 'bg-white/[0.06] text-slate-300 border-white/15' },
  INSUFFICIENT_DATA: { label: '样本不足', cls: 'bg-white/[0.04] text-slate-400 border-white/10' },
}

const relayStateText: Record<RelayStatus['state'], { label: string; cls: string }> = {
  enabled: { label: 'Ras Notify 已启用', cls: 'text-emerald-300' },
  disabled: { label: 'Ras Notify 未配置', cls: 'text-slate-400' },
  'configuration-error': { label: 'Ras Notify 配置异常', cls: 'text-rose-300' },
}

const historyStateMeta: Record<string, { label: string; cls: string }> = {
  accepted: { label: '已送达', cls: 'text-emerald-300' },
  queued: { label: '排队中', cls: 'text-amber-300' },
  failed: { label: '失败', cls: 'text-rose-300' },
}

function formatUnixTime(sec: number) {
  return new Date(sec * 1000).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
  })
}

export default memo(function NotificationsPage({
  alerts,
  addAlert,
  resetAlert,
  removeAlert,
  onSelectSymbol,
  onOpenConfirmation,
  notify,
}: {
  alerts: AlertItem[]
  addAlert: (draft: AlertDraft) => Promise<boolean>
  resetAlert: (id: number) => void
  removeAlert: (id: number) => void
  onSelectSymbol: (symbol: string) => void
  onOpenConfirmation: () => void
  notify: (text: string) => void
}) {
  const [subTab, setSubTab] = useState<SubTab>('rules')
  const [notifSettings, setNotifSettings] = useState<NotificationSettings>(DEFAULT_NOTIFICATION_SETTINGS)
  const [customText, setCustomText] = useState('')
  const [savingSettings, setSavingSettings] = useState(false)
  const [relayStatus, setRelayStatus] = useState<RelayStatus | null>(null)
  const [testingPush, setTestingPush] = useState(false)
  const [radar, setRadar] = useState<DefenseLineEvaluation[]>([])
  const [scanning, setScanning] = useState(false)
  const [history, setHistory] = useState<NotificationHistoryItem[]>([])
  const [loadingHistory, setLoadingHistory] = useState(false)

  // 快速新增价格预警表单状态
  const [alertSymbol, setAlertSymbol] = useState('')
  const [alertCond, setAlertCond] = useState<'above' | 'below'>('below')
  const [alertPrice, setAlertPrice] = useState('')
  const [alertNote, setAlertNote] = useState('')
  const [alertAskFeedback, setAlertAskFeedback] = useState(true)
  const [submittingAlert, setSubmittingAlert] = useState(false)

  const loadSettingsAndStatus = useCallback(async () => {
    try {
      const [cfg, status] = await Promise.all([
        api<NotificationSettings>('/notifications/settings'),
        api<RelayStatus>('/relay/status'),
      ])
      setNotifSettings(cfg)
      setCustomText(cfg.defense_lines.custom_symbols.join(', '))
      setRelayStatus(status)
    } catch (error) {
      notify(`加载通知配置失败：${errorText(error)}`)
    }
  }, [notify])

  const loadRadar = useCallback(async () => {
    setScanning(true)
    try {
      const items = await api<DefenseLineEvaluation[]>('/defense-lines/scan')
      setRadar(items)
    } catch (error) {
      notify(`防线扫描失败：${errorText(error)}`)
    } finally {
      setScanning(false)
    }
  }, [notify])

  const loadHistory = useCallback(async () => {
    setLoadingHistory(true)
    try {
      const items = await api<NotificationHistoryItem[]>('/notifications/history?limit=80')
      setHistory(items)
    } catch (error) {
      notify(`加载通知记录失败：${errorText(error)}`)
    } finally {
      setLoadingHistory(false)
    }
  }, [notify])

  useEffect(() => {
    void loadSettingsAndStatus()
    void loadRadar()
    void loadHistory()
  }, [loadSettingsAndStatus, loadRadar, loadHistory])

  async function handleSaveSettings(event: FormEvent) {
    event.preventDefault()
    setSavingSettings(true)
    try {
      const parsedCustom = Array.from(
        new Set(
          customText
            .split(/[\s,，;；]+/)
            .map(s => s.trim().toUpperCase())
            .filter(Boolean),
        ),
      )
      const payload: NotificationSettings = {
        ...notifSettings,
        defense_lines: {
          ...notifSettings.defense_lines,
          custom_symbols: parsedCustom,
        },
      }
      const saved = await api<NotificationSettings>('/notifications/settings', 'PUT', payload)
      setNotifSettings(saved)
      setCustomText(saved.defense_lines.custom_symbols.join(', '))
      notify('通知规则与参数已保存')
      void loadRadar()
    } catch (error) {
      notify(`保存失败：${errorText(error)}`)
    } finally {
      setSavingSettings(false)
    }
  }

  async function handleTestPush() {
    setTestingPush(true)
    try {
      const result = await api<{ accepted: number; total: number }>('/relay/test', 'POST')
      notify(`测试推送已发出：${result.accepted} / ${result.total} 台设备接收`)
      void loadSettingsAndStatus()
    } catch (error) {
      notify(errorText(error))
    } finally {
      setTestingPush(false)
    }
  }

  async function handleAddAlert(event: FormEvent) {
    event.preventDefault()
    const cleanSymbol = alertSymbol.trim().toUpperCase()
    const priceNum = Number(alertPrice)
    if (!cleanSymbol || !(priceNum > 0)) {
      notify('请输入有效的股票代码和目标价格')
      return
    }
    setSubmittingAlert(true)
    try {
      const ok = await addAlert({
        symbol: cleanSymbol,
        condition: alertCond,
        target_price: priceNum,
        note: alertNote.trim(),
        ask_feedback: alertAskFeedback,
      })
      if (ok) {
        setAlertPrice('')
        setAlertNote('')
        notify(`已添加 ${cleanSymbol} 价格预警`)
      }
    } finally {
      setSubmittingAlert(false)
    }
  }

  const dl = notifSettings.defense_lines
  const followup = notifSettings.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup

  function toggleFollowupOption(target: 'price_alert_options' | 'defense_line_options', optionId: AlertFeedbackOptionId) {
    setNotifSettings(cur => {
      const currentFollowup = cur.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup
      const list = currentFollowup[target]
      const nextList = list.includes(optionId)
        ? list.filter(item => item !== optionId)
        : FOLLOWUP_OPTION_META.map(m => m.id).filter(id => id === optionId || list.includes(id))
      return {
        ...cur,
        alert_followup: {
          ...currentFollowup,
          [target]: nextList,
        },
      }
    })
  }
  const relayInfo = relayStatus ? relayStateText[relayStatus.state] : { label: '读取通道状态…', cls: 'text-slate-400' }
  const outboxQueued = relayStatus?.outbox?.queued ?? 0
  const outboxAccepted = relayStatus?.outbox?.accepted ?? 0
  const outboxFailed = relayStatus?.outbox?.failed ?? 0

  return (
    <main className="mx-auto max-w-[1600px] space-y-4 p-4">
      {/* 通道状态与快捷操作顶栏 */}
      <section className="panel p-4">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2.5">
            <BellRing size={18} className="text-sky-400" />
            <div>
              <h2 className="text-sm font-semibold text-slate-100">通用通知中心</h2>
              <p className="text-xs text-slate-400">统一管理知行双线防线预警/报警、价格预警与 Ras Notify 推送通道</p>
            </div>
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-2.5 text-xs">
            <span className={`inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 font-medium ${relayInfo.cls}`}>
              <CheckCircle2 size={13} />
              {relayInfo.label}
            </span>
            <span className="rounded-full border border-white/10 bg-white/[0.03] px-3 py-1 font-mono text-slate-300">
              已送达 {outboxAccepted} · 排队 {outboxQueued} · 失败 {outboxFailed}
            </span>
            <button type="button" className="button" disabled={testingPush} onClick={() => void handleTestPush()}>
              <Send size={13} /> {testingPush ? '发送中…' : '测试推送'}
            </button>
            <button type="button" className="button" onClick={onOpenConfirmation}>
              <MessageSquareMore size={13} /> 手动追问 / 记录
            </button>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-white/[0.06] pt-3">
          <button
            type="button"
            className={`chip ${subTab === 'rules' ? 'active' : ''}`}
            onClick={() => setSubTab('rules')}
          >
            <SlidersHorizontal size={13} className="mr-1 inline" /> 通知规则与参数
          </button>
          <button
            type="button"
            className={`chip ${subTab === 'radar' ? 'active' : ''}`}
            onClick={() => { setSubTab('radar'); void loadRadar() }}
          >
            <Radar size={13} className="mr-1 inline" /> 防线边界雷达 ({radar.length})
          </button>
          <button
            type="button"
            className={`chip ${subTab === 'history' ? 'active' : ''}`}
            onClick={() => { setSubTab('history'); void loadHistory() }}
          >
            <History size={13} className="mr-1 inline" /> 投递历史 ({history.length})
          </button>
        </div>
      </section>

      {subTab === 'rules' && (
        <div className="space-y-4">
          {/* 顶部全宽：预警后自动选择反馈可视化规则 */}
          <form className="panel space-y-4 p-5" onSubmit={e => void handleSaveSettings(e)}>
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] pb-3">
              <div className="flex items-center gap-2.5">
                <Sparkles size={17} className="text-violet-300" />
                <div>
                  <h3 className="text-sm font-semibold text-slate-100">预警后自动选择反馈规则（GUI 后台自动追问）</h3>
                  <p className="text-xs text-slate-400">超阈值预警下发并携带默认 K 线图后，自动向手机询问是否需要补充信息，点击选项即刻回传</p>
                </div>
              </div>
              <div className="flex items-center gap-3">
                <label className="inline-flex cursor-pointer items-center gap-2 rounded-full border border-white/10 bg-white/[0.04] px-3 py-1 text-xs">
                  <input
                    type="checkbox"
                    checked={followup.enabled}
                    onChange={e => setNotifSettings(cur => ({
                      ...cur,
                      alert_followup: { ...(cur.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup), enabled: e.target.checked },
                    }))}
                  />
                  <span className={followup.enabled ? 'font-semibold text-emerald-300' : 'text-slate-400'}>
                    {followup.enabled ? '自动追问已启用' : '自动追问已暂停'}
                  </span>
                </label>
                <button type="submit" className="button primary" disabled={savingSettings}>
                  <Save size={14} /> {savingSettings ? '保存中…' : '保存规则'}
                </button>
              </div>
            </div>

            {/* 触发链路可视化 */}
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-violet-400/20 bg-violet-500/[0.06] px-3.5 py-2.5 text-xs text-slate-200">
              <span className="rounded-md bg-white/[0.08] px-2 py-0.5 font-medium text-sky-200">1. 超阈值 / 防线触发</span>
              <ArrowRight size={13} className="text-slate-400" />
              <span className="rounded-md bg-white/[0.08] px-2 py-0.5 font-medium text-amber-200">2. 推送默认 K 线图 + 选择询问</span>
              <ArrowRight size={13} className="text-slate-400" />
              <span className="rounded-md bg-white/[0.08] px-2 py-0.5 font-medium text-violet-200">3. 手机点击补充项</span>
              <ArrowRight size={13} className="text-slate-400" />
              <span className="rounded-md bg-white/[0.08] px-2 py-0.5 font-medium text-emerald-200">4. GUI 后台自动生成并回传</span>
              {relayStatus?.alert_feedback && (
                <span className="ml-auto font-mono text-[11px] text-slate-300">
                  反馈统计 · 等待 {relayStatus.alert_feedback.waiting ?? 0} · 已回传 {relayStatus.alert_feedback.sent ?? 0} · 失败 {relayStatus.alert_feedback.failed ?? 0}
                </span>
              )}
            </div>

            <div className="grid gap-4 lg:grid-cols-12">
              {/* 场景 1：价格超阈值预警 */}
              <div className="space-y-2.5 rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5 lg:col-span-4">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-100">价格超阈值预警（附 5m/15m/1h K 线）</span>
                  <span className="rounded-full bg-sky-500/15 px-2 py-0.5 text-[10px] text-sky-300">默认规则</span>
                </div>
                <label className="inline-flex items-center gap-2 text-xs text-slate-300">
                  <input
                    type="checkbox"
                    checked={followup.apply_to_all_price_alerts}
                    onChange={e => setNotifSettings(cur => ({
                      ...cur,
                      alert_followup: { ...(cur.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup), apply_to_all_price_alerts: e.target.checked },
                    }))}
                  />
                  强制覆盖所有历史价格预警（不限于单条勾选）
                </label>
                <div className="space-y-2 pt-1">
                  {FOLLOWUP_OPTION_META.map(opt => {
                    const checked = followup.price_alert_options.includes(opt.id)
                    return (
                      <label
                        key={`price-${opt.id}`}
                        className={`flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2 text-xs transition ${
                          checked ? 'border-violet-400/35 bg-violet-500/10 text-slate-100' : 'border-white/[0.06] bg-white/[0.01] text-slate-400'
                        }`}
                      >
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={checked}
                          onChange={() => toggleFollowupOption('price_alert_options', opt.id)}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium">{opt.label}</span>
                            <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-300">{opt.badge}</span>
                          </div>
                          <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">{opt.actionDesc}</p>
                        </div>
                      </label>
                    )
                  })}
                </div>
              </div>

              {/* 场景 2：知行双线防线预警 */}
              <div className="space-y-2.5 rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5 lg:col-span-4">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-100">知行双线防线预警（已附双线图）</span>
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300">
                    <input
                      type="checkbox"
                      checked={followup.apply_to_defense_lines}
                      onChange={e => setNotifSettings(cur => ({
                        ...cur,
                        alert_followup: { ...(cur.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup), apply_to_defense_lines: e.target.checked },
                      }))}
                    />
                    启用追问
                  </label>
                </div>
                <div className="space-y-2 pt-1">
                  {FOLLOWUP_OPTION_META.map(opt => {
                    const checked = followup.defense_line_options.includes(opt.id)
                    return (
                      <label
                        key={`defense-${opt.id}`}
                        className={`flex cursor-pointer items-start gap-2.5 rounded-lg border px-3 py-2 text-xs transition ${
                          checked ? 'border-amber-400/35 bg-amber-500/10 text-slate-100' : 'border-white/[0.06] bg-white/[0.01] text-slate-400'
                        }`}
                      >
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={checked}
                          onChange={() => toggleFollowupOption('defense_line_options', opt.id)}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium">{opt.label}</span>
                            <span className="rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-300">{opt.badge}</span>
                          </div>
                          <p className="mt-0.5 text-[11px] leading-relaxed text-slate-400">{opt.actionDesc}</p>
                        </div>
                      </label>
                    )
                  })}
                </div>
              </div>

              {/* 实时手机端下发预览（以 SNDK 为例） */}
              <div className="flex flex-col justify-between space-y-3 rounded-xl border border-white/[0.08] bg-black/25 p-3.5 lg:col-span-4">
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-200">手机端下发效果预览</span>
                    <span className="font-mono text-[10px] text-slate-400">示例：SNDK 价格预警</span>
                  </div>
                  <div className="rounded-xl border border-white/10 bg-zinc-900/90 p-3 text-xs shadow-inner">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-100">SNDK 价格预警</span>
                      <span className="text-[10px] text-slate-500">刚刚 · Ras Notify</span>
                    </div>
                    <p className="mt-1 text-[11px] leading-relaxed text-slate-300">
                      触发条件：达到或高于 48.5 USD · 已附带默认 5m/15m/1h K 线图
                    </p>
                    <div className="mt-2.5 border-t border-white/10 pt-2">
                      <p className="text-[11px] font-medium text-violet-200">
                        {followup.enabled
                          ? (followup.question_template || '{symbol} 预警已触发，是否需要补充以下信息？').replace('{symbol}', 'SNDK')
                          : '（当前已暂停自动追问，仅发送预警与默认 K 线图）'}
                      </p>
                      {followup.enabled && (
                        <div className="mt-2 flex flex-wrap gap-1.5">
                          {followup.price_alert_options.length > 0 ? followup.price_alert_options.map(id => {
                            const meta = FOLLOWUP_OPTION_META.find(m => m.id === id)
                            return (
                              <span key={id} className="rounded-lg border border-violet-400/35 bg-violet-500/15 px-2.5 py-1 text-[11px] font-medium text-violet-100">
                                {meta?.label ?? id}
                              </span>
                            )
                          }) : (
                            <span className="text-[11px] text-amber-300">未勾选任何选项，将不附带选择按钮</span>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
                <label className="field text-xs">
                  <span>提问文案模板（<code className="font-mono text-sky-300">{'{symbol}'}</code> 自动替换为标的）</span>
                  <input
                    type="text"
                    maxLength={200}
                    value={followup.question_template}
                    onChange={e => setNotifSettings(cur => ({
                      ...cur,
                      alert_followup: { ...(cur.alert_followup ?? DEFAULT_NOTIFICATION_SETTINGS.alert_followup), question_template: e.target.value },
                    }))}
                  />
                </label>
              </div>
            </div>
          </form>

          <div className="grid gap-4 lg:grid-cols-12">
          {/* 左侧：知行双线防线监控规则 */}
          <form className="panel space-y-4 p-5 lg:col-span-7" onSubmit={e => void handleSaveSettings(e)}>
            <div className="flex items-center justify-between border-b border-white/[0.06] pb-3">
              <div className="flex items-center gap-2">
                <ShieldAlert size={17} className="text-amber-300" />
                <div>
                  <h3 className="text-sm font-semibold text-slate-100">知行双线 · 防线突破预警与报警</h3>
                  <p className="text-xs text-slate-400">白线 EMA(EMA(C,10),10) · 黄线 (MA14+MA28+MA57+MA114)/4 · 仅多头结构生效</p>
                </div>
              </div>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-200">
                <input
                  type="checkbox"
                  checked={dl.enabled}
                  onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, enabled: e.target.checked } }))}
                />
                启用监控
              </label>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="field">
                监控周期（推荐日 K）
                <select
                  value={dl.interval}
                  onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, interval: e.target.value as '1d' | '1h' } }))}
                >
                  <option value="1d">日 K (1d) · 推荐波段持仓防线</option>
                  <option value="1h">小时 K (1h) · 短线提前预警</option>
                </select>
              </label>

              <label className="field">
                监控标的范围
                <select
                  value={dl.scope}
                  onChange={e => setNotifSettings(cur => ({
                    ...cur,
                    defense_lines: { ...cur.defense_lines, scope: e.target.value as NotificationSettings['defense_lines']['scope'] },
                  }))}
                >
                  <option value="positions_and_watchlist">持仓股 + 自选股</option>
                  <option value="positions">仅当前持仓股</option>
                  <option value="custom">自定义标的列表</option>
                </select>
              </label>

              <label className="field">
                突破边界预警阈值（%）
                <input
                  type="number"
                  min={0.1}
                  max={10}
                  step={0.1}
                  value={dl.warn_threshold_pct}
                  onChange={e => setNotifSettings(cur => ({
                    ...cur,
                    defense_lines: { ...cur.defense_lines, warn_threshold_pct: Number(e.target.value) || 1.5 },
                  }))}
                />
              </label>

              <label className="field">
                同事件冷却时间（分钟）
                <input
                  type="number"
                  min={1}
                  max={1440}
                  step={5}
                  value={dl.cooldown_minutes}
                  onChange={e => setNotifSettings(cur => ({
                    ...cur,
                    defense_lines: { ...cur.defense_lines, cooldown_minutes: Number(e.target.value) || 60 },
                  }))}
                />
              </label>
            </div>

            {dl.scope === 'custom' && (
              <label className="field">
                自定义监控代码（逗号或空格分隔）
                <input
                  type="text"
                  placeholder="例如：AAPL, NVDA, MSFT, QQQ"
                  value={customText}
                  onChange={e => setCustomText(e.target.value)}
                />
              </label>
            )}

            <div className="space-y-2 rounded-xl border border-white/[0.08] bg-white/[0.02] p-3.5 text-xs">
              <p className="font-medium text-slate-200">触发事件订阅（通过 Ras Notify 推送，Mock 模拟报价不触发）</p>
              <div className="grid gap-2 sm:grid-cols-2">
                <label className="inline-flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={dl.notify_pre_white}
                    onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, notify_pre_white: e.target.checked } }))}
                  />
                  白线边界预警（临近第一道防线）
                </label>
                <label className="inline-flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={dl.notify_break_white}
                    onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, notify_break_white: e.target.checked } }))}
                  />
                  跌破白线报警（进入警戒区间）
                </label>
                <label className="inline-flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={dl.notify_pre_yellow}
                    onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, notify_pre_yellow: e.target.checked } }))}
                  />
                  黄线边界预警（临近最后防线）
                </label>
                <label className="inline-flex items-center gap-2 text-slate-300">
                  <input
                    type="checkbox"
                    checked={dl.notify_break_yellow}
                    onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, notify_break_yellow: e.target.checked } }))}
                  />
                  跌破黄线报警（中期走弱确认）
                </label>
              </div>
              <label className="mt-2 inline-flex items-center gap-2 border-t border-white/[0.06] pt-2 text-slate-300">
                <input
                  type="checkbox"
                  checked={dl.attach_chart}
                  onChange={e => setNotifSettings(cur => ({ ...cur, defense_lines: { ...cur.defense_lines, attach_chart: e.target.checked } }))}
                />
                推送时附带知行双线 K 线截图
              </label>
            </div>

            <div className="flex items-center justify-between pt-1">
              <span className="text-xs text-slate-400">后续新增 MACD / KDJ / 持仓异动等通知规则也将集中在此页面配置。</span>
              <button type="submit" className="button primary" disabled={savingSettings}>
                <Save size={14} /> {savingSettings ? '保存中…' : '保存通知配置'}
              </button>
            </div>
          </form>

          {/* 右侧：全量价格预警统一管理 */}
          <section className="panel flex flex-col p-5 lg:col-span-5">
            <div className="mb-3 flex items-center justify-between border-b border-white/[0.06] pb-3">
              <h3 className="text-sm font-semibold text-slate-100">价格预警总览 ({alerts.length})</h3>
              <span className="text-xs text-slate-400">跨标的统一管理</span>
            </div>

            <form className="mb-4 grid grid-cols-2 gap-2" onSubmit={e => void handleAddAlert(e)}>
              <input
                type="text"
                placeholder="代码如 NVDA"
                value={alertSymbol}
                onChange={e => setAlertSymbol(e.target.value)}
              />
              <select value={alertCond} onChange={e => setAlertCond(e.target.value as 'above' | 'below')}>
                <option value="below">跌破 / 低于 (≤)</option>
                <option value="above">突破 / 高于 (≥)</option>
              </select>
              <input
                type="number"
                step="any"
                min={0}
                placeholder="目标价 USD"
                value={alertPrice}
                onChange={e => setAlertPrice(e.target.value)}
              />
              <input
                type="text"
                placeholder="备注（可选）"
                value={alertNote}
                onChange={e => setAlertNote(e.target.value)}
              />
              <label className="col-span-2 inline-flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={alertAskFeedback}
                  onChange={e => setAlertAskFeedback(e.target.checked)}
                />
                触发推送后附带选择反馈（按上方规则询问持仓 / 订单 / 知行双线图）
              </label>
              <button type="submit" className="button col-span-2 justify-center" disabled={submittingAlert}>
                {submittingAlert ? '添加中…' : '新增价格预警'}
              </button>
            </form>

            <div className="max-h-[380px] space-y-2 overflow-y-auto pr-1">
              {!alerts.length && <p className="muted py-6 text-center text-xs">暂无价格预警</p>}
              {alerts.map(item => (
                <div key={item.id} className="flex items-center justify-between gap-2 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2 text-xs">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <button type="button" className="font-mono font-semibold text-sky-300 hover:underline" onClick={() => onSelectSymbol(item.symbol)}>
                        {item.symbol}
                      </button>
                      <span className="font-mono text-slate-200">
                        {item.condition === 'above' ? '≥' : '≤'} ${fmt(item.target_price, 3)}
                      </span>
                      <span className={`rounded-full px-2 py-0.5 text-[10px] ${item.triggered ? 'bg-amber-400/20 text-amber-200' : 'bg-emerald-400/15 text-emerald-300'}`}>
                        {item.triggered ? '已触发' : '监控中'}
                      </span>
                      {(item.ask_feedback || (followup.enabled && followup.apply_to_all_price_alerts)) && (
                        <span className="rounded-full bg-violet-500/15 px-2 py-0.5 text-[10px] text-violet-200">
                          自动追问
                        </span>
                      )}
                    </div>
                    {item.note && <p className="mt-0.5 truncate text-slate-400">{item.note}</p>}
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    {item.triggered && (
                      <button type="button" className="icon" title="重新启用" onClick={() => resetAlert(item.id)}>
                        <RotateCcw size={13} />
                      </button>
                    )}
                    <button type="button" className="icon" title="删除" onClick={() => removeAlert(item.id)}>
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
          </div>
        </div>
      )}

      {subTab === 'radar' && (
        <section className="panel overflow-hidden">
          <div className="panel-title">
            <Radar size={16} />
            <span>知行双线 · 防线边界实时雷达</span>
            <span className="ml-2 text-xs font-normal text-slate-400">周期：{dl.interval} · 预警阈值：{dl.warn_threshold_pct}%</span>
            <button type="button" className="button ml-auto" disabled={scanning} onClick={() => void loadRadar()}>
              <RefreshCw size={13} className={scanning ? 'animate-spin' : ''} /> {scanning ? '扫描中…' : '立即扫描'}
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-white/[0.08] text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">代码</th>
                  <th className="px-4 py-2.5">当前价</th>
                  <th className="px-4 py-2.5">白线(短) / 临界价</th>
                  <th className="px-4 py-2.5">距白线边界</th>
                  <th className="px-4 py-2.5">黄线(中) / 临界价</th>
                  <th className="px-4 py-2.5">距黄线边界</th>
                  <th className="px-4 py-2.5">防线状态</th>
                  <th className="px-4 py-2.5">数据源</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05] font-mono">
                {!radar.length && (
                  <tr>
                    <td colSpan={8} className="px-4 py-8 text-center font-sans text-slate-400">
                      {scanning ? '正在扫描监控标的…' : '暂无可扫描标的，请先添加自选股或持仓。'}
                    </td>
                  </tr>
                )}
                {radar.map(item => {
                  const meta = defenseStatusMeta[item.status]
                  return (
                    <tr
                      key={item.symbol}
                      className="cursor-pointer transition-colors hover:bg-white/[0.03]"
                      onClick={() => onSelectSymbol(item.symbol)}
                    >
                      <td className="px-4 py-3 font-semibold text-sky-300">{item.symbol}</td>
                      <td className="px-4 py-3 text-slate-100">${fmt(item.current_price)}</td>
                      <td className="px-4 py-3 text-slate-200">
                        {fmt(item.white_line)} <span className="text-slate-400">/ {fmt(item.white_break_price)}</span>
                      </td>
                      <td className={`px-4 py-3 ${(item.dist_to_white_pct ?? 0) < 0 ? 'text-rose-300' : 'text-emerald-300'}`}>
                        {item.dist_to_white_pct != null ? `${item.dist_to_white_pct > 0 ? '+' : ''}${item.dist_to_white_pct.toFixed(2)}%` : '—'}
                      </td>
                      <td className="px-4 py-3 text-amber-300">
                        {fmt(item.yellow_line)} <span className="text-slate-400">/ {fmt(item.yellow_break_price)}</span>
                      </td>
                      <td className={`px-4 py-3 ${(item.dist_to_yellow_pct ?? 0) < 0 ? 'text-rose-300' : 'text-emerald-300'}`}>
                        {item.dist_to_yellow_pct != null ? `${item.dist_to_yellow_pct > 0 ? '+' : ''}${item.dist_to_yellow_pct.toFixed(2)}%` : '—'}
                      </td>
                      <td className="px-4 py-3 font-sans">
                        <span className={`inline-flex rounded-full border px-2 py-0.5 text-[11px] font-medium ${meta.cls}`}>
                          {meta.label}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-sans text-slate-400">{sourceNames[item.source]}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {subTab === 'history' && (
        <section className="panel overflow-hidden">
          <div className="panel-title">
            <History size={16} />
            <span>通知投递历史（最近 80 条）</span>
            <button type="button" className="button ml-auto" disabled={loadingHistory} onClick={() => void loadHistory()}>
              <RefreshCw size={13} className={loadingHistory ? 'animate-spin' : ''} /> 刷新
            </button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-white/[0.08] text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">时间</th>
                  <th className="px-4 py-2.5">类型</th>
                  <th className="px-4 py-2.5">标的</th>
                  <th className="px-4 py-2.5">摘要</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5">重试</th>
                  <th className="px-4 py-2.5">回执 / 说明</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {!history.length && (
                  <tr>
                    <td colSpan={7} className="px-4 py-8 text-center text-slate-400">暂无投递记录</td>
                  </tr>
                )}
                {history.map(row => {
                  const st = historyStateMeta[row.state] ?? { label: row.state, cls: 'text-slate-300' }
                  return (
                    <tr key={row.id} className="hover:bg-white/[0.02]">
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono text-slate-400">{formatUnixTime(row.created)}</td>
                      <td className="whitespace-nowrap px-4 py-2.5">
                        <span className={`rounded-full px-2 py-0.5 text-[10px] ${
                          row.kind === 'defense_line'
                            ? 'bg-amber-400/20 text-amber-200'
                            : row.kind === 'watch_rule'
                              ? 'bg-[#beb3ff]/20 text-[#dfd8ff]'
                              : row.kind === 'sim_signal'
                                ? 'bg-emerald-400/20 text-emerald-200'
                                : row.kind === 'hsbc_session'
                                  ? 'bg-rose-400/20 text-rose-200'
                                  : 'bg-sky-400/20 text-sky-200'
                        }`}>
                          {row.kind === 'defense_line'
                            ? '知行防线'
                            : row.kind === 'watch_rule'
                              ? '看盘规则'
                              : row.kind === 'sim_signal'
                                ? '模型模拟盘'
                                : row.kind === 'hsbc_session'
                                  ? '汇丰登录'
                                  : '价格预警'}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 font-mono font-semibold text-sky-300">{row.symbol || '—'}</td>
                      <td className="px-4 py-2.5 text-slate-200">{row.summary || row.id}</td>
                      <td className={`whitespace-nowrap px-4 py-2.5 font-medium ${st.cls}`}>{st.label}</td>
                      <td className="px-4 py-2.5 font-mono text-slate-400">{row.attempts}</td>
                      <td className="max-w-[260px] truncate px-4 py-2.5 font-mono text-[11px] text-slate-400">{row.message || '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </main>
  )
})
