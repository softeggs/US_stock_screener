import test from 'node:test'
import assert from 'node:assert/strict'
import '../debug-log.js'
import '../keepalive.js'

test('并发写入日志不丢失，限制数量且不保存任意字段', async () => {
  let state = {}
  const storage = { get: async () => { await new Promise(resolve => setTimeout(resolve, 1)); return state }, set: async value => { state = { ...state, ...value } } }
  const log = globalThis.HsbcDebugLog.create(storage, 2)
  await Promise.all([log.add('keepalive_detected', { delayMs: 12, secret: 'private' }), log.add('keepalive_clicked'), log.add('keepalive_closed')])
  assert.deepEqual(state.debugLogs.map(item => item.event), ['keepalive_clicked', 'keepalive_closed'])
  await log.add('keepalive_detected', { delayMs: 12, secret: 'private' })
  assert.equal(state.debugLogs[1].delayMs, 12)
  assert.equal('secret' in state.debugLogs[1], false)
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
