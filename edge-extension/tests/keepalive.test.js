import test from 'node:test'
import assert from 'node:assert/strict'
import '../keepalive.js'

test('仅安排一次随机点击，点击前再次核对弹窗', async () => {
  let current = {}, callback, delay, clicks = 0
  const monitor = globalThis.HsbcKeepAlive.createMonitor({
    find: () => current, click: () => { clicks++ }, random: () => 0.75,
    schedule: (fn, ms) => { callback = fn; delay = ms; return 1 }, cancel: () => {},
  })
  monitor.scan(); monitor.scan()
  assert.equal(delay, 1500)
  await callback(); monitor.scan()
  assert.equal(clicks, 1)
  current = null; monitor.scan(); current = {}; monitor.scan()
  current = null; await callback()
  assert.equal(clicks, 1)
})

test('无匹配时不安排操作，延迟严格小于两秒', () => {
  let scheduled = 0, delay
  const monitor = globalThis.HsbcKeepAlive.createMonitor({
    find: () => scheduled ? {} : null, click: () => {}, random: () => 0.999999,
    schedule: (_fn, ms) => { delay = ms; return 1 }, cancel: () => {},
  })
  monitor.scan(); assert.equal(delay, undefined)
  scheduled = 1; monitor.scan(); assert.equal(delay, 1999)
})

test('只匹配带超时标题和登出的唯一可见确认按钮', () => {
  const { findButton } = globalThis.HsbcKeepAlive
  const body = {}
  const dialog = { innerText: '您是次的登入時段即將完結 登出 是的，保持繼續登入', parentElement: body }
  const button = { innerText: '是的，保持繼續登入', parentElement: dialog, getAttribute: () => null }
  let buttons = [button]
  const doc = { location: new URL('https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio'), body, querySelectorAll: () => buttons }
  assert.equal(findButton(doc, () => true), button)
  assert.equal(findButton(doc, () => false), null)
  buttons = [button, { ...button }]; assert.equal(findButton(doc, () => true), null)
  buttons = [button]; dialog.innerText = '交易確認 登出 是的，保持繼續登入'
  assert.equal(findButton(doc, () => true), null)
  dialog.innerText = '您是次的登入時段即將完結 登出'; button.disabled = true
  assert.equal(findButton(doc, () => true), null)
})

test('停止或到期时不安排点击，延迟结束时再次检查是否允许', async () => {
  let enabled = false, timer, clicks = 0
  const monitor = globalThis.HsbcKeepAlive.createMonitor({ find: () => button, click: () => clicks++,
    isActive: () => enabled, authorize: async () => enabled,
    schedule: fn => { timer = fn; return 1 }, cancel: () => {} })
  const button = {}
  monitor.scan(); assert.equal(timer, undefined)
  enabled = true; monitor.scan(); enabled = false; await timer()
  assert.equal(clicks, 0)
})

test('配置默认八小时并限制为一到十二个整小时，且能提取弹窗倒计时元信息', () => {
  const { durationHours, activeUntil, inspectPrompt, DEFAULT_KEEPALIVE_HOURS } = globalThis.HsbcKeepAlive
  assert.equal(DEFAULT_KEEPALIVE_HOURS, 8)
  assert.equal(durationHours(undefined), 8)
  assert.equal(durationHours(12), 12)
  assert.equal(durationHours(13), 8)
  assert.equal(durationHours(1.5), 8)
  assert.equal(activeUntil(1000, 4), 14401000)

  const body = {}
  const logout = { innerText: '登出' }
  const dialog = {
    parentElement: body,
    innerText: '逾時警告 您將會在 45 秒後自動登出。 登出 保持登入狀態',
    querySelectorAll: () => [logout, button],
  }
  const button = { innerText: '保持登入狀態', parentElement: dialog, getAttribute: () => null }
  const doc = { location: new URL('https://www.hsbc.com.hk/zh-hk/online/dashboard/'), body, querySelectorAll: () => [button] }
  const info = inspectPrompt(doc, () => true)
  assert.equal(info.promptKind, 'bank_countdown')
  assert.equal(info.countdownSec, 45)
  assert.equal(info.button, button)
})
