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
  const pendingOrders = state.orderPending
  const orderResult = state.orderResult
  $('#order-list').replaceChildren()
  $('#sync-orders').hidden = !pendingOrders?.rows?.length
  if (orderResult?.preview?.length) {
    $('#order-preview').textContent = `当前页识别 ${orderResult.visibleCount} 行，完整 ${orderResult.rows.length} 项；${pendingOrders ? '请核对后确认同步' : '存在问题，禁止同步'}`
    for (const order of orderResult.preview) {
      const li = document.createElement('li')
      const show = value => value == null || value === '' ? '未识别' : String(value)
      li.textContent = `${show(order.symbol)} · ${show(order.dateText)} · ${show(order.status)}\n交易类别：${show(order.sideText)}；指示类别：${show(order.typeText)}\n价格：${show(order.priceText)}；委托：${show(order.quantity)}；成交：${show(order.executed)}；剩余：${show(order.remaining)}\n交易编号：${order.hasReference ? '已读取' : '未识别'}${order.issue ? `；${order.issue}` : ''}`
      $('#order-list').append(li)
    }
  } else {
    $('#order-preview').textContent = state.orderError || '尚未检查订单'
  }
  $('#order-message').textContent = state.orderError || ''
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

$('#check-orders').addEventListener('click', async () => {
  $('#order-message').textContent = '正在检查当前订单页…'
  const response = await chrome.runtime.sendMessage({ type: 'RUN_ORDER_CHECK' })
  $('#order-message').textContent = response?.ok ? '请核对下方预览后确认同步' : response?.error || '读取失败'
  await refresh()
})

$('#check-order-detail').addEventListener('click', async () => {
  $('#check-order-detail').disabled = true
  const response = await chrome.runtime.sendMessage({ type: 'RUN_ORDER_DETAIL_CHECK' })
  await refresh()
  $('#order-message').textContent = response?.ok ? (response.ready ? '详情匹配完成，请核对全部订单后确认同步' : '详情匹配完成，仍有其他问题待处理') : response?.error || '读取详情失败'
  $('#check-order-detail').disabled = false
})

$('#sync-orders').addEventListener('click', async () => {
  $('#sync-orders').disabled = true
  $('#order-message').textContent = '正在写入本地订单…'
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_ORDERS' })
  $('#order-message').textContent = response?.ok
    ? `同步完成：新增 ${response.result.inserted}，更新 ${response.result.updated}，未变化 ${response.result.unchanged}`
    : response?.error || '同步失败'
  await refresh()
  $('#sync-orders').disabled = false
})

void refresh()
