import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Settings2, X } from 'lucide-react'
import { api, errorText, type ProxyResult, type Settings } from '../api'

interface RelayStatus {
  state: 'disabled' | 'configuration-error' | 'enabled'
  origin: 'https://42.194.144.122' | 'https://notify.lasi.club'
  outbox: Record<string, number>
  alert_feedback?: Record<string, number>
}
const relayLabels = {
  disabled: '未配置',
  'configuration-error': '配置或本机凭据有误',
  enabled: '已启用',
}

export default function SettingsModal({ settings, close, save }: { settings: Settings; close: () => void; save: (value: Settings) => Promise<void> }) {
  const [draft, setDraft] = useState(settings)
  const [result, setResult] = useState<ProxyResult>()
  const [testing, setTesting] = useState(false), [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [relay, setRelay] = useState<RelayStatus | null>()
  const [relayTesting, setRelayTesting] = useState(false)
  const [relayMessage, setRelayMessage] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { dialog.current?.showModal() }, [])
  useEffect(() => {
    const controller = new AbortController()
    let pending = false
    async function refreshRelay() {
      if (pending) return
      pending = true
      try { setRelay(await api<RelayStatus>('/relay/status', 'GET', undefined, controller.signal)) }
      catch { if (!controller.signal.aborted) setRelay(null) }
      finally { pending = false }
    }
    void refreshRelay()
    const poll = window.setInterval(() => void refreshRelay(), 5000)
    return () => { controller.abort(); window.clearInterval(poll) }
  }, [])
  const patch = <K extends keyof Settings,>(key: K, value: Settings[K]) => setDraft(current => ({ ...current, [key]: value }))
  const setProxy = (value: string) => { patch('proxy_url', value); setResult(undefined) }
  async function test() {
    setTesting(true); setResult(undefined); setError('')
    try { setResult(await api<ProxyResult>('/settings/test-proxy', 'POST', { proxy_url: draft.proxy_url })) }
    catch (e) { setError(errorText(e)) }
    finally { setTesting(false) }
  }
  async function testRelay() {
    setRelayTesting(true)
    setRelayMessage('')
    try {
      const { accepted, total } = await api<{ accepted: number; total: number }>('/relay/test', 'POST')
      setRelayMessage(accepted ? `推送服务已受理 ${accepted}/${total} 台设备，请查看设备通知。`
        : `推送服务未受理（0/${total} 台），请在通知平台检查设备订阅。`)
    } catch (error) { setRelayMessage(errorText(error)) }
    finally { setRelayTesting(false) }
  }
  async function submit(event: FormEvent) {
    event.preventDefault(); setSaving(true); setError('')
    try { await save(draft); close() }
    catch (e) { setError(errorText(e)) }
    finally { setSaving(false) }
  }

  return <dialog ref={dialog} onCancel={event => { event.preventDefault(); if (!saving) close() }} className="apple-dialog w-[min(94vw,540px)]" aria-labelledby="settings-title">
    <div className="panel-title"><Settings2 size={17} /><h2 id="settings-title">终端设置</h2><button className="icon ml-auto" onClick={close} disabled={saving} aria-label="关闭设置"><X size={17} /></button></div>
    <form className="space-y-4 p-5" onSubmit={submit}>
      <fieldset disabled={saving} className="space-y-4">
        <label className="field">本地代理地址<input value={draft.proxy_url} disabled={testing} onChange={event => setProxy(event.target.value)} placeholder="留空使用直连" /></label>
        <div className="flex flex-wrap gap-2">
          {[['Clash 7890', 'http://127.0.0.1:7890'], ['Clash Verge 7897', 'http://127.0.0.1:7897'], ['直连', '']].map(([label, url]) => <button type="button" className="chip" disabled={testing} key={label} onClick={() => setProxy(url)}>{label}</button>)}
          <button type="button" className="chip active" disabled={testing} onClick={() => void test()}>{testing ? '测试中…' : '测试连通性'}</button>
        </div>
        <p className="muted">本机使用 Clash 无需开启允许局域网连接。</p>
        {result && <p role="status" className={result.ok ? 'text-emerald-300' : 'text-amber-300'}>{result.message} · {result.latency_ms} ms</p>}
        <label className="field">数据源<select value={draft.data_source} onChange={event => patch('data_source', event.target.value as Settings['data_source'])}><option value="auto">自动（优先 Alpaca / Finnhub）</option><option value="alpaca">Alpaca 实时 (IEX)</option><option value="yahoo">Yahoo</option><option value="finnhub">Finnhub</option><option value="mock">模拟演示</option></select></label>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">Alpaca API Key ID<input type="password" autoComplete="off" value={draft.alpaca_api_key} onChange={event => patch('alpaca_api_key', event.target.value)} placeholder="免费注册 Alpaca 获取" /></label>
          <label className="field">Alpaca Secret Key<input type="password" autoComplete="off" value={draft.alpaca_api_secret} onChange={event => patch('alpaca_api_secret', event.target.value)} placeholder="与 Key ID 配对" /></label>
        </div>
        <label className="field">Finnhub API Key<input type="password" autoComplete="off" value={draft.finnhub_api_key} onChange={event => patch('finnhub_api_key', event.target.value)} placeholder="可选；仅存本地" /></label>
        <div className="grid grid-cols-2 gap-3">
          <label className="field">刷新频率（秒）<input required type="number" min="1" max="300" value={Number.isNaN(draft.refresh_interval_sec) ? '' : draft.refresh_interval_sec} onChange={event => patch('refresh_interval_sec', event.target.valueAsNumber)} /></label>
          <label className="field">汇丰最低佣金参考（USD）<input required type="number" min="0" step="0.01" value={Number.isNaN(draft.hsbc_commission_min) ? '' : draft.hsbc_commission_min} onChange={event => patch('hsbc_commission_min', event.target.valueAsNumber)} /></label>
        </div>
        <div className="field">
          <span>时间轴时区</span>
          <div className="segmented-control grid w-full grid-cols-2" role="group" aria-label="时间轴时区">
            <button type="button" aria-pressed={draft.time_zone === 'et'} onClick={() => patch('time_zone', 'et')}>北美时间 (ET · 默认)</button>
            <button type="button" aria-pressed={draft.time_zone === 'cn'} onClick={() => patch('time_zone', 'cn')}>北京时间 (BJT)</button>
          </div>
        </div>
        <div className="space-y-2">
          <h3 className="text-sm font-medium">汇丰 Trade25 免佣计划</h3>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.hsbc_trade25_enabled} onChange={event => patch('hsbc_trade25_enabled', event.target.checked)} />启用 Trade25 免佣（限额内免经纪佣金）</label>
          <label className="field">本月剩余免佣额度（USD）<input required type="number" min="0" step="100" disabled={!draft.hsbc_trade25_enabled} value={Number.isNaN(draft.hsbc_trade25_remaining_usd) ? '' : draft.hsbc_trade25_remaining_usd} onChange={event => patch('hsbc_trade25_remaining_usd', event.target.valueAsNumber)} /></label>
          <p className="muted">每月首 HKD 250,000（约 USD 32,000）免经纪佣金，超额部分按常规最低佣金参考估算。</p>
        </div>
      </fieldset>
      <div className="space-y-1 border-t border-white/10 pt-3">
        <h3 className="text-sm font-medium">Ras 价格预警转发</h3>
        <p className="muted">{relay === undefined ? '正在读取状态…' : relay === null ? '状态暂时不可用' : relayLabels[relay.state]}</p>
        {relay && relay.state !== 'disabled' && <p className="muted">待发送 {relay.outbox.queued ?? 0} · 中转已接收 {relay.outbox.accepted ?? 0} · 失败 {relay.outbox.failed ?? 0}</p>}
        {relay?.alert_feedback && <p className="muted">预警反馈 · 等待 {relay.alert_feedback.waiting ?? 0} · 已回传 {relay.alert_feedback.sent ?? 0} · 已结束 {relay.alert_feedback.closed ?? 0} · 失败 {relay.alert_feedback.failed ?? 0}</p>}
        <div><button type="button" className="button" disabled={relayTesting || relay?.state !== 'enabled'} onClick={() => void testRelay()}>
          {relayTesting ? '正在发送…' : '发送测试通知'}
        </button></div>
        {relayMessage && <p role="status" className="muted">{relayMessage}</p>}
        <a href={(relay?.origin === "https://notify.lasi.club" ? relay.origin : "https://42.194.144.122") + "/admin"} target="_blank" rel="noreferrer" className="text-xs underline">打开通知平台管理台</a>
      </div>
      {error && <p role="alert" className="text-sm text-amber-300">{error}</p>}
      <div className="flex justify-end gap-2"><button type="button" onClick={close} className="button" disabled={saving}>取消</button><button className="primary" disabled={saving || testing}>{saving ? '保存中…' : '保存设置'}</button></div>
    </form>
  </dialog>
}
