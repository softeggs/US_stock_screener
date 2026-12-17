import test from 'node:test'
import assert from 'node:assert/strict'
import '../debug-log.js'
import '../keepalive.js'

test('并发写入日志不丢失，限制数量、保留结构化白名单并触发回调', async () => {
  let state = {}
  const forwarded = []
  const storage = { get: async () => { await new Promise(resolve => setTimeout(resolve, 1)); return state }, set: async value => { state = { ...state, ...value } } }
  const log = globalThis.HsbcDebugLog.create(storage, 2, {
    onEntry: async entry => {
      forwarded.push(entry)
      if (entry.event === 'keepalive_closed') throw new Error('callback fail isolated')
    },
  })
  await Promise.all([log.add('keepalive_detected', { delayMs: 12, secret: 'private' }), log.add('keepalive_clicked'), log.add('keepalive_closed')])
  assert.deepEqual(state.debugLogs.map(item => item.event), ['keepalive_clicked', 'keepalive_closed'])
  await log.add('keepalive_detected', {
    delayMs: 12,
    promptKind: 'bank_countdown',
    countdownSec: 25,
    userTabCount: 1,
    ownedTabCount: 0,
    status: 'connected',
    page: 'dashboard',
    host: 'www.hsbc.com.hk',
    path: '/zh-hk/online/dashboard/',
    secret: 'private',
  })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(state.debugLogs[1].delayMs, 12)
  assert.equal(state.debugLogs[1].promptKind, 'bank_countdown')
  assert.equal(state.debugLogs[1].countdownSec, 25)
  assert.equal(state.debugLogs[1].userTabCount, 1)
  assert.equal('secret' in state.debugLogs[1], false)
  assert.equal(forwarded.length, 4)
  await assert.rejects(log.add('unknown'))
  await log.clear()
  assert.deepEqual(state.debugLogs, [])
})

test('续签记录计划、点击和弹窗消失，人工关闭不记录点击', async () => {
  let button = {}, callback
  const events = []
  const monitor = globalThis.HsbcKeepAlive.createMonitor({ find: () => button, click: () => {}, random: () => 0.5,
    schedule: fn => { callback = fn; return 1 }, cancel: () => {}, log: (event, data) => events.push([event, data]) })
  monitor.scan(); await callback(); button = null; monitor.scan()
  assert.deepEqual(events.map(x => x[0]), ['keepalive_detected', 'keepalive_clicked', 'keepalive_closed'])
  button = {}; monitor.scan(); button = null; monitor.scan()
  assert.deepEqual(events.slice(-2).map(x => x[0]), ['keepalive_detected', 'keepalive_cancelled'])
})
