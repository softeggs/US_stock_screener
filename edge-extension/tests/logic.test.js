import test from 'node:test'
import assert from 'node:assert/strict'
import '../logic.js'

const { classifyPage, computeDiff, isSafeSnapshot, makeParserText, syncPendingSnapshot } = globalThis.HsbcLogic

test('classifies login, holdings, warning, and uncertain pages conservatively', () => {
  assert.equal(classifyPage({ url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/login', text: '登入 Login' }).status, 'expired')
  assert.equal(classifyPage({ url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', text: '股票編號\nNVDA', headers: ['COMMON_STOCK_CODE', 'COMMON_LOGOFF'] }).page, 'holdings')
  assert.equal(classifyPage({ url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', text: '登入時段即將完結', headers: ['COMMON_STOCK_CODE', 'COMMON_LOGOFF'] }).status, 'unknown')
  assert.equal(classifyPage({ url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/home', text: 'Welcome' }).status, 'unknown')
  assert.equal(classifyPage({ url: 'https://example.com', text: '股票編號', headers: ['COMMON_STOCK_CODE'] }).status, 'unknown')
})

test('formats HSBC role-cell fields for the existing parser', () => {
  const text = makeParserText([{ symbol: 'NVDA', price: '132.820', shares: '3', available: '3', marketValue: '美元 398.460', pnl: '+14.760' }])
  assert.equal(text, 'NVDA\t132.820\t3 (3)\t美元 398.460\t+14.760')
})

test('compares normalized positions and sorts changes deterministically', () => {
  const previous = [{ symbol: 'NVDA', shares: 10, available_shares: 10, avg_cost: 100 }, { symbol: 'AMD', shares: 4, available_shares: 4, avg_cost: 90 }]
  const current = [{ symbol: 'NVDA', shares: 12, available_shares: 12, avg_cost: 100 }, { symbol: 'AAPL', shares: 2, available_shares: 2, avg_cost: 190 }]
  assert.deepEqual(computeDiff(previous, current).map(item => [item.symbol, item.kind]), [['AAPL', 'added'], ['AMD', 'removed'], ['NVDA', 'changed']])
  assert.deepEqual(computeDiff(current, [...current].reverse()), [])
})

test('rejects empty, warned, duplicate, invalid, or incomplete snapshots', () => {
  const good = [{ symbol: 'NVDA', shares: 1, available_shares: 1, avg_cost: 100 }]
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: true, items: good, warnings: [] }), true)
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: false, items: good, warnings: [] }), false)
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: true, items: [], warnings: [] }), false)
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: true, items: good, warnings: ['warning'] }), false)
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: true, items: [...good, ...good], warnings: [] }), false)
  assert.equal(isSafeSnapshot({ page: 'holdings', complete: true, items: [{ ...good[0], shares: Number.NaN }], warnings: [] }), false)
})

test('retains pending snapshot on sync failure and never deletes unlisted positions', async () => {
  let writes = 0
  let removed = false
  const positions = [{ symbol: 'NVDA', shares: 1, available_shares: 1, avg_cost: 100 }]
  const input = {
    pending: { positions },
    lastResult: { status: 'connected', page: 'holdings', complete: true, warnings: [], positions, checkedAt: Date.now() },
    fetchImpl: async (_url, options) => {
      writes += 1
      assert.equal(JSON.parse(options.body).replace_all, false)
      return { ok: false, json: async () => ({ detail: 'local write failed' }) }
    },
    storage: { set: async () => {}, remove: async () => { removed = true } },
  }
  assert.equal(writes, 0)
  await assert.rejects(syncPendingSnapshot(input), /local write failed/)
  assert.equal(writes, 1)
  assert.equal(removed, false)
})

test('successful explicit confirmation advances baseline only after local sync', async () => {
  let removed = false
  let saved = false
  const positions = [{ symbol: 'NVDA', shares: 1, available_shares: 1, avg_cost: 100 }]
  const result = await syncPendingSnapshot({
    pending: { positions },
    lastResult: { status: 'connected', page: 'holdings', complete: true, warnings: [], positions, checkedAt: Date.now() },
    fetchImpl: async (_url, options) => {
      const body = JSON.parse(options.body)
      assert.equal(body.replace_all, false)
      assert.equal(body.positions[0].symbol, 'NVDA')
      return { ok: true, json: async () => ({ synced: 1 }) }
    },
    storage: { set: async values => { saved = values.baseline[0].symbol === 'NVDA' }, remove: async () => { removed = true } },
  })
  assert.equal(result.synced, 1)
  assert.equal(saved, true)
  assert.equal(removed, true)
})

test('rejects stale pending snapshots before any write', async () => {
  let writes = 0
  const oldItem = { symbol: 'NVDA', shares: 1, available_shares: 1, avg_cost: 100 }
  const newItem = { ...oldItem, shares: 2, available_shares: 2 }
  await assert.rejects(syncPendingSnapshot({
    pending: { positions: [oldItem] },
    lastResult: { status: 'connected', page: 'holdings', complete: true, warnings: [], positions: [newItem], checkedAt: Date.now() },
    fetchImpl: async () => { writes += 1; return { ok: true, json: async () => ({}) } },
    storage: { set: async () => {}, remove: async () => {} },
  }), /已过期/)
  assert.equal(writes, 0)
})
