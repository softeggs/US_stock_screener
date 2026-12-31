const $ = selector => document.querySelector(selector)
const labels = { connected: '汇丰已连接', expired: '会话已过期', unknown: '状态未知' }
const diffLabels = { added: '新增', removed: '当前页面未显示', changed: '数量/成本有变化' }
const logLabels = {
  monitor_started: '页面自动续签监测已启动',
  keepalive_detected: '检测到超时提示，已安排点击',
  keepalive_clicked: '已执行点击',
  keepalive_closed: '点击后按钮不再匹配（未验证续签）',
  keepalive_cancelled: '提示提前消失或变化，已取消点击',
  keepalive_changed: '点击前提示已变化，未点击',
  keepalive_click_failed: '点击执行失败',
  background_started: '已启动后台检查',
  background_stopped: '已停止后台检查',
  background_check_ok: '后台检查完成',
  background_check_failed: '后台检查失败并停止',
  execution_detail_failed: '成交详情读取失败',
  status_changed: '连接状态变更',
  session_redirect_detected: '检测到跳转登录/登出页',
  session_expired: '汇丰会话已失效',
  idle_tab_closed: '空闲收敛：已关闭多余汇丰页',
  query_tab_opened: '已打开临时查询页',
  query_tab_closed: '已关闭临时查询页',
  tab_snapshot: '页面状态快照',
  ws_connected: '本机服务工作通道已连接',
  ws_disconnected: '本机服务工作通道断开',
}
Object.assign(logLabels, { keepalive_started: '自动续签计时已启动', keepalive_stopped: '自动续签已手动停止', keepalive_expired: '自动续签已达到时长上限', primary_portfolio_opened: '已切换主页面至美股投资组合', bootstrap_failed: '切换美股投资组合失败' })
for (const [mode, modeLabel] of [['auto', '自动'], ['manual', '手动']]) {
  for (const [kind, kindLabel] of [['holdings', '持仓'], ['orders', '订单']]) {
    for (const [result, resultLabel] of [['start', '开始读取'], ['ok', '读取完成'], ['incomplete', '读取结果不完整'], ['failed', '读取失败']]) {
      logLabels[`${mode}_${kind}_${result}`] = `${modeLabel}${kindLabel}采集：${resultLabel}`
    }
  }
}
let displayedState = {}

function render(state) {
  displayedState = state
  $('#start-background').hidden = Boolean(state.backgroundEnabled)
  $('#stop-background').hidden = !state.backgroundEnabled
  $('#background-status').textContent = state.backgroundError ? `等待重新登录或检查：${state.backgroundError}` : state.backgroundEnabled ? '后台检查已启用，等待确认登录后采集' : '后台检查未启用'
  const result = state.lastResult
  const status = result?.status || 'unknown'
  $('#connection').textContent = labels[status] || labels.unknown
  $('#connection').className = `pill ${status}`
  $('#last-checked').textContent = result?.checkedAt ? `最近检查 ${new Date(result.checkedAt).toLocaleString()}` : state.lastError || '尚未检查'
  $('#interval').value = String(state.intervalMinutes || 1)
  $('#single-idle-session').checked = state.singleIdleSession !== false
  const pending = state.pending
  $('#diff-section').hidden = !pending
  $('#confirm').disabled = Boolean(pending && JSON.stringify(pending.positions) !== JSON.stringify(result?.positions))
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
    $('#current-summary').textContent = `当前页面已识别 ${result.positions.length} 项持仓；后台检查通过后自动同步`
  }
  $('#message').textContent = state.lastError || ''
  const pendingOrders = state.orderPending
  const orderResult = state.orderResult
  $('#order-list').replaceChildren()
  $('#sync-orders').hidden = !pendingOrders?.rows?.length || !orderResult?.ok || JSON.stringify(pendingOrders.rows) !== JSON.stringify(orderResult.rows)
  $('#review-latest-orders').hidden = !pendingOrders || !orderResult?.ok || JSON.stringify(pendingOrders.rows) === JSON.stringify(orderResult.rows)
  $('#dismiss-orders').hidden = !pendingOrders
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

$('#start-background').addEventListener('click', async () => {
  $('#start-background').disabled = true
  $('#background-status').textContent = '正在启动后台检查…'
  const response = await chrome.runtime.sendMessage({ type: 'START_BACKGROUND' })
  await refresh()
  if (!response?.ok) $('#background-status').textContent = response?.error || '启动失败'
  $('#start-background').disabled = false
})

$('#stop-background').addEventListener('click', async () => {
  $('#stop-background').disabled = true
  await chrome.runtime.sendMessage({ type: 'STOP_BACKGROUND' })
  await refresh()
  $('#stop-background').disabled = false
})

async function refresh() {
  const state = await chrome.runtime.sendMessage({ type: 'GET_STATE' })
  render(state || {})
  await refreshLogs()
  await refreshKeepalive()
  await refreshIdleSessionStatus(state)
  await refreshPickerStatus()
}

async function refreshIdleSessionStatus(state = displayedState) {
  const enabled = state?.singleIdleSession !== false
  try {
    const tabs = await chrome.tabs.query({
      url: [
        'https://investments4.personal-banking.hsbc.com.hk/stb/*',
        'https://www.hsbc.com.hk/zh-hk/online/*',
        'https://www.hsbc.com.hk/zh-hk/auth/*',
        'https://www.hsbc.com.hk/zh-hk/log-off/*',
        'https://www.hsbc.com.hk/zh-hk/login/*',
        'https://www.hsbc.com.hk/login*',
      ],
    })
    const count = Array.isArray(tabs) ? tabs.length : 0
    $('#idle-session-status').textContent = `当前汇丰标签页：${count} 个 · ${enabled ? '空闲收敛已开启（仅留 1 个主会话页）' : '空闲收敛已关闭'}`
  } catch {
    $('#idle-session-status').textContent = enabled ? '空闲收敛已开启（仅留 1 个主会话页）' : '空闲收敛已关闭'
  }
}

$('#single-idle-session').addEventListener('change', async event => {
  const enabled = Boolean(event.target.checked)
  const result = await chrome.runtime.sendMessage({ type: 'SET_SINGLE_IDLE_SESSION', enabled })
  if (!result?.ok) event.target.checked = !enabled
  await refresh()
})

async function refreshKeepalive(updateSelection = true) {
  const { keepaliveHours = 8, keepaliveUntil = 0 } = await chrome.storage.local.get(['keepaliveHours', 'keepaliveUntil'])
  if (updateSelection) {
    const optionValues = [...$('#keepalive-hours').options].map(opt => opt.value)
    $('#keepalive-hours').value = optionValues.includes(String(keepaliveHours)) ? String(keepaliveHours) : '8'
  }
  const active = keepaliveUntil > Date.now()
  $('#keepalive-status').textContent = active ? `已启用，截止 ${new Date(keepaliveUntil).toLocaleString()}` : keepaliveUntil ? '已达到时长上限，请重新启动' : '自动续签已停止'
  $('#stop-keepalive').disabled = !active
}

$('#start-keepalive').addEventListener('click', async () => {
  const result = await chrome.runtime.sendMessage({ type: 'START_KEEPALIVE', hours: Number($('#keepalive-hours').value) })
  await refreshKeepalive()
  if (!result?.ok) $('#keepalive-status').textContent = result?.error || '启动失败'
})
$('#stop-keepalive').addEventListener('click', async () => {
  const result = await chrome.runtime.sendMessage({ type: 'STOP_KEEPALIVE' })
  await refreshKeepalive()
  if (!result?.ok) $('#keepalive-status').textContent = result?.error || '停止失败'
})
setInterval(() => { void refreshKeepalive(false) }, 10000)

function formatLogDetail(entry) {
  const parts = []
  if (entry.status) parts.push(`状态:${entry.status}`)
  if (entry.page) parts.push(`页面:${entry.page}`)
  if (entry.path) parts.push(entry.path)
  if (Number.isInteger(entry.userTabCount) || Number.isInteger(entry.ownedTabCount)) {
    parts.push(`页数:${entry.userTabCount ?? 0}+${entry.ownedTabCount ?? 0}`)
  }
  if (Number.isInteger(entry.countdownSec)) parts.push(`倒计时:${entry.countdownSec}s`)
  if (Number.isInteger(entry.delayMs)) parts.push(`延迟:${(entry.delayMs / 1000).toFixed(2)}s`)
  if (Number.isInteger(entry.durationMs)) parts.push(`耗时:${entry.durationMs}ms`)
  if (entry.diagnostic) parts.push(`诊断:${entry.diagnostic}`)
  if (entry.reason) parts.push(`原因:${entry.reason}`)
  return parts.length ? `（${parts.join(' · ')}）` : ''
}

async function refreshLogs() {
  const { debugLogs = [] } = await chrome.storage.local.get(['debugLogs'])
  const list = $('#debug-logs')
  list.replaceChildren()
  for (const entry of [...debugLogs].reverse()) {
    const li = document.createElement('li')
    li.textContent = `${new Date(entry.time).toLocaleString()} · ${entry.dashboard ? '网银主页 · ' : ''}${logLabels[entry.event] || entry.event || '未知事件'}${formatLogDetail(entry)}`
    list.append(li)
  }
  $('#log-status').textContent = debugLogs.length ? `共 ${debugLogs.length} 条` : '暂无日志'
}

$('#refresh-logs').addEventListener('click', () => { void refreshLogs() })
$('#export-logs').addEventListener('click', async () => {
  const { debugLogs = [] } = await chrome.storage.local.get(['debugLogs'])
  const blob = new Blob([JSON.stringify(debugLogs, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `hsbc-session-logs-${new Date().toISOString().replace(/[:.]/g, '-')}.json`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
})
$('#clear-logs').addEventListener('click', async () => {
  const result = await chrome.runtime.sendMessage({ type: 'CLEAR_DEBUG_LOGS' })
  await refreshLogs()
  if (!result?.ok) $('#log-status').textContent = '清除失败'
})
async function refreshPickerStatus() {
  const { domPickerResult = null } = await chrome.storage.local.get(['domPickerResult'])
  const count = Array.isArray(domPickerResult?.items) ? domPickerResult.items.length : 0
  $('#copy-picked-json').disabled = count === 0
  $('#picker-status').textContent = count
    ? `上次拾取 ${count} 个元素（${domPickerResult.path || domPickerResult.host || '未知页面'}）`
    : '暂无拾取记录'
}

$('#start-dom-picker').addEventListener('click', async () => {
  $('#picker-status').textContent = '正在注入拾取器…'
  const result = await chrome.runtime.sendMessage({ type: 'START_DOM_PICKER' })
  if (result?.ok) {
    window.close()
    return
  }
  $('#picker-status').textContent = result?.error || '开启失败，请在普通网页中重试'
})

$('#copy-picked-json').addEventListener('click', async () => {
  const { domPickerResult = null } = await chrome.storage.local.get(['domPickerResult'])
  const items = Array.isArray(domPickerResult?.items) ? domPickerResult.items : []
  if (!items.length) {
    $('#picker-status').textContent = '暂无拾取记录'
    return
  }
  try {
    await navigator.clipboard.writeText(JSON.stringify(items, null, 2))
    $('#picker-status').textContent = `已复制 ${items.length} 条脱敏 JSON 到剪贴板`
  } catch {
    $('#picker-status').textContent = '复制失败，请检查浏览器剪贴板权限'
  }
})

$('#clear-picked-json').addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'CLEAR_DOM_PICKER' })
  await refreshPickerStatus()
})

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes.debugLogs) void refreshLogs()
  if (area === 'local' && (changes.keepaliveHours || changes.keepaliveUntil)) void refreshKeepalive()
  if (area === 'local' && changes.domPickerResult) void refreshPickerStatus()
})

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
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_PENDING', expected: JSON.stringify(displayedState.pending?.positions) })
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
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_CURRENT', expected: JSON.stringify(displayedState.lastResult?.positions) })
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
  const response = await chrome.runtime.sendMessage({ type: 'SYNC_ORDERS', expected: JSON.stringify(displayedState.orderPending?.rows) })
  $('#order-message').textContent = response?.ok
    ? `同步完成：新增 ${response.result.inserted}，更新 ${response.result.updated}，未变化 ${response.result.unchanged}`
    : response?.error || '同步失败'
  await refresh()
  $('#sync-orders').disabled = false
})

$('#dismiss-orders').addEventListener('click', async () => {
  await chrome.storage.local.remove('orderPending')
  await refresh()
})

$('#review-latest-orders').addEventListener('click', async () => {
  const response = await chrome.runtime.sendMessage({ type: 'REVIEW_LATEST_ORDERS', expected: JSON.stringify(displayedState.orderResult?.rows) })
  await refresh()
  $('#order-message').textContent = response?.ok ? '已切换到最新预览，请核对后确认同步' : response?.error || '无法切换预览'
})

void refresh()
