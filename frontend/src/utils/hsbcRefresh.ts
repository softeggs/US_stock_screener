import { api } from '../api'

export async function refreshHsbc(kind: 'positions' | 'orders'): Promise<void> {
  const request = await api<{ id: string }>(`/hsbc/refresh/${kind}`, 'POST')
  for (let i = 0; i < 125; i++) {
    await new Promise(resolve => window.setTimeout(resolve, 1000))
    const result = await api<{ status: string; message: string }>(`/hsbc/refresh/${request.id}`)
    if (result.status === 'done') {
      window.dispatchEvent(new Event('hsbc-sync-complete'))
      return
    }
    if (result.status === 'failed') throw new Error(result.message || '汇丰检查失败')
  }
  throw new Error('检查超时，请确认 Chrome 扩展已启用')
}
