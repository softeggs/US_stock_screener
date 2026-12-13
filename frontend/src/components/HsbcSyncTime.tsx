import { useEffect, useState } from 'react'
import { api } from '../api'

export default function HsbcSyncTime({ kind }: { kind: 'positions' | 'orders' }) {
  const [value, setValue] = useState<string | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const read = async () => {
      try {
        const result = await api<Record<'positions' | 'orders', string | null>>('/hsbc/sync-times', 'GET', undefined, controller.signal)
        if (!controller.signal.aborted) { setValue(result[kind]); setUnavailable(false) }
      } catch {
        if (!controller.signal.aborted) setUnavailable(true)
      }
    }
    void read()
    const timer = window.setInterval(() => void read(), 15_000)
    window.addEventListener('focus', read)
    window.addEventListener('hsbc-sync-complete', read)
    return () => { controller.abort(); window.clearInterval(timer); window.removeEventListener('focus', read); window.removeEventListener('hsbc-sync-complete', read) }
  }, [kind])
  const date = value ? new Date(value) : null
  const label = unavailable ? '同步时间不可用' : date && !Number.isNaN(date.getTime())
    ? `最近同步 ${date.toLocaleString('zh-CN', { hour12: false })}` : '尚无同步记录'
  return <span className="hsbc-sync-time" title="汇丰数据最近一次成功同步到本机的时间">{label}</span>
}
