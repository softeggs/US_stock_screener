import { useEffect, useRef, useState, type FormEvent } from 'react'
import { X } from 'lucide-react'
import { api, errorText } from '../api'

type Mode = 'choice' | 'text' | 'choice_or_text' | 'choice_with_text'
type Policy = 'first' | 'per_device'
type Target = { id: string; name: string }
type RecordItem = { id: string; relay_id: string | null; created: number; question: string; round: number; device_ids: string[] }
type Reply = { deviceId: string; name: string; optionId?: string; text?: string; submittedAt: number }
type Result = {
  question: string; round: number; status: string; deadlineAt: number
  options: { id: string; label: string }[]; replies: Reply[]
  devices: (Target & { status: string })[]
}

const modeNames: Record<Mode, string> = {
  choice: '单选',
  text: '文字',
  choice_or_text: '单选或文字',
  choice_with_text: '单选加补充说明',
}
const states: Record<string, string> = {
  pending: '等待回复', partial: '已收到部分回复', answered: '已回复',
  handled: '其他设备已处理', expired: '已截止', unavailable: '无法回复',
}

export default function ConfirmationDialog({ close }: { close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const request = useRef<{ key: string; id: string } | null>(null)
  const questionInput = useRef<HTMLTextAreaElement>(null)
  const [targets, setTargets] = useState<Target[]>([])
  const [records, setRecords] = useState<RecordItem[]>([])
  const [selected, setSelected] = useState<RecordItem>()
  const [previous, setPrevious] = useState<RecordItem>()
  const [deviceIds, setDeviceIds] = useState<string[]>([])
  const [question, setQuestion] = useState('')
  const [options, setOptions] = useState('')
  const [mode, setMode] = useState<Mode>('choice')
  const [policy, setPolicy] = useState<Policy>('first')
  const [deadline, setDeadline] = useState('')
  const [busy, setBusy] = useState(false)
  const [setupError, setSetupError] = useState('')
  const [sendError, setSendError] = useState('')
  const [queryError, setQueryError] = useState('')
  const [result, setResult] = useState<Result>()
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    dialog.current?.showModal()
    const controller = new AbortController()
    void api<{ targets: Target[] }>('/relay/feedback-targets', 'GET', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setTargets(data.targets) })
      .catch(error => { if (!controller.signal.aborted) setSetupError(errorText(error)) })
    void api<RecordItem[]>('/relay/confirmations', 'GET', undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setRecords(data) })
      .catch(error => { if (!controller.signal.aborted) setQueryError(errorText(error)) })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    setResult(undefined)
    setQueryError('')
    if (!selected?.relay_id) return
    const controller = new AbortController()
    let reading = false
    let finished = false
    const id = selected.id
    async function refresh() {
      if (reading || finished || document.hidden) return
      reading = true
      try {
        const data = await api<Result>('/relay/confirmations/' + id, 'GET', undefined, controller.signal)
        if (!controller.signal.aborted) {
          setResult(data)
          setQueryError('')
          finished = data.status !== 'pending' && data.status !== 'partial'
        }
      } catch (error) { if (!controller.signal.aborted) setQueryError(errorText(error)) }
      finally { reading = false }
    }
    void refresh()
    const timer = window.setInterval(() => void refresh(), 5000)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      controller.abort()
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [selected, revision])

  async function send(path: string, body?: object) {
    setBusy(true)
    setSendError('')
    try {
      const item = await api<RecordItem>(path, 'POST', body)
      setRecords(old => [item, ...old.filter(row => row.id !== item.id)].slice(0, 50))
      setSelected(item)
      if (body) {
        setPrevious(undefined)
        setQuestion('')
        setOptions('')
        setDeadline('')
        request.current = null
      }
    } catch (error) {
      setSendError(errorText(error))
      try { setRecords(await api<RecordItem[]>('/relay/confirmations', 'GET')) } catch { /* 本地列表暂时不可用 */ }
    } finally { setBusy(false) }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    if (busy || !question.trim() || !deviceIds.length) return
    const labels = mode === 'text' ? [] : options.split('\n').map(line => line.trim()).filter(Boolean)
    if (mode !== 'text' && (!labels.length || labels.length > 8 || new Set(labels).size !== labels.length)) {
      setSendError('请输入 1 至 8 个不同选项，每行一个。')
      return
    }
    const input = { previous_id: previous?.id, device_ids: [...deviceIds].sort(), question: question.trim(),
      mode, options: labels, policy, deadline_at: deadline ? new Date(deadline).getTime() : null }
    const key = JSON.stringify(input)
    if (request.current?.key !== key) request.current = { key, id: crypto.randomUUID() }
    void send('/relay/confirmations', { ...input, id: request.current.id })
  }

  function followUp(item: RecordItem, targetsForReply: string[]) {
    setPrevious(item)
    setDeviceIds(targetsForReply.filter(id => targets.some(device => device.id === id)))
    setQuestion('')
    setMode('text')
    setDeadline('')
    questionInput.current?.focus()
  }

  return <dialog ref={dialog} onCancel={event => { event.preventDefault(); if (!busy) close() }}
    className="apple-dialog w-[min(94vw,740px)]" aria-labelledby="confirmation-title">
    <div className="panel-title">
      <h2 id="confirmation-title">通知确认</h2>
      <button className="icon ml-auto" disabled={busy} onClick={close} aria-label="关闭确认窗口"><X size={17} /></button>
    </div>
    <div className="space-y-5 p-5">
      {setupError && <p role="alert" className="text-sm text-amber-500">{setupError}</p>}
      <form className="space-y-3" onSubmit={submit}>
        <fieldset className="space-y-3" disabled={busy || !targets.length}>
          <legend className="font-medium">{previous ? `追问 · 第 ${previous.round + 1} 轮` : '发起确认'}</legend>
          {previous && <button type="button" className="button" onClick={() => setPrevious(undefined)}>改为发起新确认</button>}
          <fieldset>
            <legend className="muted">接收设备</legend>
            <div className="mt-1 flex flex-wrap gap-3">
              {targets.map(device => <label key={device.id} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={deviceIds.includes(device.id)}
                  onChange={event => setDeviceIds(ids => event.target.checked ? [...ids, device.id] : ids.filter(id => id !== device.id))} />
                {device.name}
              </label>)}
            </div>
          </fieldset>
          <label className="field">问题<textarea ref={questionInput} rows={2} required maxLength={500} value={question} onChange={e => setQuestion(e.target.value)} /></label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="field">回复方式<select value={mode} onChange={e => setMode(e.target.value as Mode)}>
              {Object.entries(modeNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <label className="field">多设备策略<select value={policy} onChange={e => setPolicy(e.target.value as Policy)}>
              <option value="first">首份回复生效</option><option value="per_device">每台设备独立回复</option>
            </select></label>
          </div>
          {mode !== 'text' && <label className="field">选项（每行一个）
            <textarea rows={3} required value={options} onChange={e => setOptions(e.target.value)} />
          </label>}
          <label className="field">截止时间（可选）<input type="datetime-local" value={deadline} onChange={e => setDeadline(e.target.value)} /></label>
          <button className="primary" disabled={!deviceIds.length || !question.trim()}>{busy ? '正在发送…' : '发送确认通知'}</button>
        </fieldset>
      </form>
      {sendError && <p role="alert" className="text-sm text-amber-500">{sendError}</p>}
      {!!records.length && <section className="space-y-3 border-t border-white/10 pt-4" aria-label="确认记录">
        <label className="field">确认记录<select value={selected?.id ?? ''} onChange={event => setSelected(records.find(row => row.id === event.target.value))}>
          <option value="">选择一轮确认</option>
          {records.map(row => <option key={row.id} value={row.id}>第 {row.round} 轮 · {row.question}</option>)}
        </select></label>
        {selected && !selected.relay_id && <button className="button" disabled={busy}
          onClick={() => void send('/relay/confirmations/' + selected.id + '/retry')}>重试原通知</button>}
        {selected?.relay_id && <>
          <div className="flex items-center gap-3">
            <p role="status">{result ? states[result.status] ?? result.status : '正在查询回复…'}</p>
            <button className="button" onClick={() => setRevision(old => old + 1)}>刷新回复</button>
          </div>
          {result?.devices.map(device => <p key={device.id} className="muted">{device.name} · {states[device.status] ?? device.status}</p>)}
          {result?.replies.map(reply => <div key={reply.deviceId} className="space-y-1 rounded-lg border border-white/10 p-3">
            <p className="muted">{reply.name} · {new Date(reply.submittedAt).toLocaleString('zh-CN')}</p>
            {reply.optionId && <p>{result.options.find(option => option.id === reply.optionId)?.label ?? reply.optionId}</p>}
            {reply.text && <p className="whitespace-pre-wrap break-words">{reply.text}</p>}
            <button className="button" onClick={() => followUp(selected, [reply.deviceId])}>发起下一轮</button>
          </div>)}
        </>}
        {queryError && <p role="alert" className="text-sm text-amber-500">{queryError}</p>}
      </section>}
    </div>
  </dialog>
}
