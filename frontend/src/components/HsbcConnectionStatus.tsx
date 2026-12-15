import type { HsbcStatus } from '../api'
import { ConnectedText } from './TerminalMotion'

const labels: Record<HsbcStatus['status'], string> = {
  connected: '汇丰已连接',
  expired: '汇丰需重新登录',
  unknown: '汇丰连接状态未知',
}

const colors: Record<HsbcStatus['status'], string> = {
  connected: 'bg-[#30d158] shadow-[0_0_8px_rgba(48,209,88,0.7)]',
  expired: 'bg-amber-400',
  unknown: 'bg-slate-500',
}

interface Props { status: HsbcStatus | null; unavailable?: boolean }

export default function HsbcConnectionStatus({ status, unavailable = false }: Props) {
  const extensionOffline = status?.extension_online === false
  const state = unavailable || extensionOffline ? 'unknown' : status?.status ?? 'unknown'
  const label = unavailable ? '本机服务未连接'
    : extensionOffline ? '汇丰扩展未连接'
      : state === 'connected' && status?.diagnostic === 'dashboard_authenticated' ? '汇丰已登录'
        : state === 'connected' && status?.diagnostic === 'trading_platform_initializing' ? '股票交易平台准备中'
          : labels[state]
  const checkedAt = status?.checked_at ? new Date(status.checked_at).toLocaleTimeString() : null
  const detail = unavailable
    ? '本机状态服务暂不可用'
    : extensionOffline ? '等待 Chrome 扩展连接'
    : checkedAt
      ? `最近检查 ${checkedAt}${status?.page === 'holdings' ? ' · 持仓页' : status?.page === 'other' && status?.diagnostic === 'dashboard_authenticated' ? ' · 银行主页' : ''}`
      : '等待浏览器扩展首次检查'
  return <span className="connection-status" title={detail}>
    <i aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${colors[state]}`} />
    {state === 'connected' ? <><span className="sr-only">{label}</span><ConnectedText label={label} /></> : label}
    <span className="sr-only md:not-sr-only text-slate-500">{detail}</span>
  </span>
}
