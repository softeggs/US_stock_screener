const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { findChrome, openHsbcInChrome } = require('../chrome.cjs')

test('优先选择注册表中的 Chrome，缺少时给出明确错误', async () => {
  const calls = []
  const result = await findChrome({ readRegistry: async key => { calls.push(key); return 'C:\\Chrome\\chrome.exe' }, fileExists: () => true, env: {} })
  assert.equal(result, 'C:\\Chrome\\chrome.exe')
  assert.equal(calls.length, 1)
  await assert.rejects(findChrome({ readRegistry: async () => null, fileExists: () => false, env: {} }), /未找到 Google Chrome/)
})

test('以固定汇丰地址启动 Chrome，并传播启动错误', async () => {
  let received
  const launch = (...args) => { received = args; const child = new EventEmitter(); child.unref = () => {}; queueMicrotask(() => child.emit('spawn')); return child }
  await openHsbcInChrome({ find: async () => 'chrome.exe', launch })
  assert.equal(received[0], 'chrome.exe')
  assert.deepEqual(received[1], ['https://www.hsbc.com.hk/zh-hk/online/dashboard/'])
  const fail = () => { const child = new EventEmitter(); queueMicrotask(() => child.emit('error', new Error('启动失败'))); return child }
  await assert.rejects(openHsbcInChrome({ find: async () => 'chrome.exe', launch: fail }), /启动失败/)
})
