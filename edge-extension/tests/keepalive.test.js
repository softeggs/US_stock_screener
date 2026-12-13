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
  assert.equal(delay, 15000)
  await callback(); monitor.scan()
  assert.equal(clicks, 1)
  current = null; monitor.scan(); current = {}; monitor.scan()
  current = null; await callback()
  assert.equal(clicks, 1)
})

test('无匹配时不安排操作，延迟严格小于二十秒', () => {
  let scheduled = 0, delay
  const monitor = globalThis.HsbcKeepAlive.createMonitor({
    find: () => scheduled ? {} : null, click: () => {}, random: () => 0.999999,
    schedule: (_fn, ms) => { delay = ms; return 1 }, cancel: () => {},
  })
  monitor.scan(); assert.equal(delay, undefined)
  scheduled = 1; monitor.scan(); assert.equal(delay, 19999)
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

test('配置默认一小时并限制为一到四个整小时', () => {
  const { durationHours, activeUntil } = globalThis.HsbcKeepAlive
  assert.equal(durationHours(undefined), 1)
  assert.equal(durationHours(4), 4)
  assert.equal(durationHours(5), 1)
  assert.equal(durationHours(1.5), 1)
  assert.equal(activeUntil(1000, 4), 14401000)
})
