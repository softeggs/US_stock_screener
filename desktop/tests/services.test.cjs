const test = require('node:test')
const assert = require('node:assert/strict')
const { ensureService, stopOwned } = require('../services.cjs')

test('已有服务可用时复用，不启动或关闭外部进程', async () => {
  let started = 0
  const owned = []
  await ensureService({ probe: async () => true, start: () => { started++ }, owned })
  await stopOwned(owned)
  assert.equal(started, 0)
  assert.deepEqual(owned, [])
})

test('启动的服务由本应用记录，退出时仅关闭该进程', async () => {
  let ready = false
  let killed = 0
  const process = { kill: () => { killed++ }, exitCode: null }
  const owned = []
  await ensureService({ probe: async () => ready, start: () => { ready = true; return process }, owned, delay: async () => {} })
  await stopOwned(owned)
  assert.equal(killed, 1)
})

test('服务无法就绪时报告失败并保留进程以供清理', async () => {
  const owned = []
  const child = { kill: () => {}, exitCode: null }
  await assert.rejects(ensureService({ probe: async () => false, start: () => child, owned, delay: async () => {}, attempts: 2 }), /未就绪/)
  assert.equal(owned[0], child)
})

test('每个自启进程均尝试关闭，即使某个进程关闭失败', async () => {
  let closed = 0
  const owned = [{ exitCode: null, kill: () => { closed++ } }, { exitCode: null, kill: () => { throw new Error('退出失败') } }]
  await stopOwned(owned)
  assert.equal(closed, 1)
  assert.equal(owned.length, 0)
})
