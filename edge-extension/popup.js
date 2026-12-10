const $ = selector => document.querySelector(selector)
const labels = { connected: '汇丰已连接', expired: '会话已过期', unknown: '状态未知' }
const diffLabels = { added: '新增', removed: '当前页面未显示', changed: '数量/成本有变化' }

function render(state) {
  const result = state.lastResult
  const status = result?.status || 'unknown'
  $('#connection').textContent = labels[status] || labels.unknown
  $('#connection').className = `pill ${status}`
  $('#last-checked').textContent = result?.checkedAt ? `最近检查 ${new Date(result.checkedAt).toLocaleString()}` : state.lastError || '尚未检查'
  $('#interval').value = String(state.intervalMinutes || 1)
  const pending = state.pending
  $('#diff-section').hidden = !pending
  $('#diff-list').replaceChildren()
  if (pending) {
    for (const item of pending.diff) {
      const li = document.createElement('li')
      li.textContent = `${item.symbol} · ${diffLabels[item.kind] || item.kind}${item.after ? ` · ${item.after.shares} 股` : ''}`
      $('#diff-list').append(li)
    }
  }
  const hasCurrent = !pending && result?.status === 'connected' && Array.isArray(result.positions) && result.positions.length > 0
  $('#manual-sync-section').hidden = !hasCurrent
  if (hasCurrent) {
    $('#current-summary').textContent = `当前页面已识别 ${result.positions.length} 项持仓（仅手动点击才写入本地）`
  }
  $('#message').textContent = state.lastError || ''
}

async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: 'GET_STATE' })
  render(state || {})
}

$('#interval').addEventListener('change', async event => {
  const intervalMinutes = Math.max(1, Math.min(60, Number(event.target.value) || 1))
  await chrome.storage.local.set({ intervalMinutes })
  $('#message').textContent = `已设置为每 ${intervalMinutes} 分钟检查`
})

$('#check').addEventListener('click', async () => {
  $('#message').textContent = '正在检查…'
  await chrome.runtime.sendMessage({ type: 'RUN_CHECK' })
  await refresh()
})

$('#confirm').addEventListener('click', async () => {
  $('#confirm').disabled = true
  $('#message').textContent = '正在同步…'
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_PENDING' })
  $('#message').textContent = response?.ok ? `已同步 ${response.result.synced} 项持仓` : response?.error || '同步失败'
  await refresh()
  $('#confirm').disabled = false
})

$('#dismiss').addEventListener('click', async () => {
  await chrome.storage.local.remove('pending')
  await refresh()
})

$('#sync-current').addEventListener('click', async () => {
  $('#sync-current').disabled = true
  $('#message').textContent = '正在同步当前持仓…'
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_CURRENT' })
  $('#message').textContent = response?.ok ? `已同步 ${response.result.synced} 项持仓` : response?.error || '同步失败'
  await refresh()
  $('#sync-current').disabled = false
})

void refresh()
