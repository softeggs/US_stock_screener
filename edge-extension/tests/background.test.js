import test from 'node:test'
import assert from 'node:assert/strict'
import '../background.js'

test('后台检查仅使用自己创建的标签页，并且不自动同步', async () => {
  const calls = []
  const runner = globalThis.HsbcBackground.createRunner({
    ensureTabs: async () => ({ holdings: 10, orders: 11 }),
    refreshAndInspect: async (id, kind) => { calls.push([id, kind]); return { ok: true } },
    save: async result => calls.push(['save', result]),
  })
  await runner.run()
  assert.deepEqual(calls, [[10, 'holdings'], [11, 'orders'], ['save', { holdings: { ok: true }, orders: { ok: true } }]])
})

test('后台检查不可并发重入', async () => {
  let release
  let executions = 0
  const runner = globalThis.HsbcBackground.createRunner({
    ensureTabs: async () => { executions++; await new Promise(resolve => { release = resolve }); return { holdings: 1, orders: 2 } },
    refreshAndInspect: async () => ({ ok: true }), save: async () => {},
  })
  const first = runner.run()
  assert.equal(await runner.run(), false)
  release()
  await first
  assert.equal(executions, 1)
})

test('持仓检查异常时停止本轮，不读取订单或保存结果', async () => {
  const calls = []
  const runner = globalThis.HsbcBackground.createRunner({
    ensureTabs: async () => ({ holdings: 1, orders: 2 }),
    refreshAndInspect: async (_id, kind) => { calls.push(kind); return { ok: false, diagnostic: '会话已过期' } },
    save: async () => calls.push('save'),
  })
  await assert.rejects(runner.run(), /会话已过期/)
  assert.deepEqual(calls, ['holdings'])
})

test('专用标签页在后台创建并仅复用由扩展保存的编号', async () => {
  const opened = []
  const api = { tabs: { get: async id => ({ id, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }),
    create: async options => { opened.push(options); return { id: 32 } } } }
  const ids = await globalThis.HsbcBackground.ensureOwnedTabs(api, { holdings: 31 })
  assert.deepEqual(ids, { holdings: 31, orders: 32 })
  assert.equal(opened.length, 1)
  assert.equal(opened[0].active, false)
  assert.match(opened[0].url, /\/order-status$/)
})

test('专用页面跳转登录或其他域名时停止，不重新创建', async () => {
  let created = 0
  const api = { tabs: { get: async id => ({ id, url: 'https://www.hsbc.com.hk/zh-hk/auth/' }),
    create: async () => { created++; return { id: 32 } } } }
  await assert.rejects(globalThis.HsbcBackground.ensureOwnedTabs(api, { holdings: 31 }), /登录|页面/)
  assert.equal(created, 0)
})

test('第二个标签页创建失败时，第一个标签页的归属已保存', async () => {
  let saved = null
  let count = 0
  const api = { tabs: { create: async () => {
    if (++count === 2) throw new Error('创建失败')
    return { id: 31 }
  } } }
  await assert.rejects(globalThis.HsbcBackground.ensureOwnedTabs(api, {}, async ids => { saved = { ...ids } }), /创建失败/)
  assert.deepEqual(saved, { holdings: 31 })
})

test('保存标签页归属失败时关闭未记录的新页面', async () => {
  const removed = []
  const api = { tabs: { create: async () => ({ id: 31 }), remove: async id => removed.push(id) } }
  await assert.rejects(globalThis.HsbcBackground.ensureOwnedTabs(api, {}, async () => { throw new Error('存储失败') }), /存储失败/)
  assert.deepEqual(removed, [31])
})

test('后台启用时安排定时检查，停止时清除定时器', async () => {
  const calls = []
  const alarm = { create: async (...args) => calls.push(['create', ...args]), clear: async name => calls.push(['clear', name]) }
  await globalThis.HsbcBackground.configureAlarm(alarm, true, 5)
  await globalThis.HsbcBackground.configureAlarm(alarm, false, 5)
  assert.deepEqual(calls, [
    ['clear', 'hsbc-background-check'],
    ['create', 'hsbc-background-check', { delayInMinutes: 0.1, periodInMinutes: 5 }],
    ['clear', 'hsbc-background-check'],
  ])
})

test('后台检查失败后释放并发锁，允许再次检查', async () => {
  let attempts = 0
  const runner = globalThis.HsbcBackground.createRunner({
    ensureTabs: async () => { if (++attempts === 1) throw new Error('失效'); return { holdings: 1, orders: 2 } },
    refreshAndInspect: async () => ({ ok: true }), save: async () => {},
  })
  await assert.rejects(runner.run(), /失效/)
  assert.equal(await runner.run(), true)
})

test('刷新完成后才读取专用页面，并再次检查页面地址', async () => {
  const calls = []
  const api = { tabs: {
    get: async () => ({ id: 1, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }),
    reload: async id => calls.push(['reload', id]),
    sendMessage: async (id, message) => { calls.push(['read', id, message.type]); return { ok: true } },
  } }
  await globalThis.HsbcBackground.refreshAndInspect(api, 1, 'holdings', async (_id, reload) => { await reload(); calls.push(['ready']) })
  assert.deepEqual(calls, [['reload', 1], ['ready'], ['read', 1, 'CHECK_HOLDINGS']])
})

test('刷新后页面跳转时不读取页面', async () => {
  let reads = 0
  let checks = 0
  const api = { tabs: {
    get: async () => ({ url: ++checks === 1 ? 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' : 'https://www.hsbc.com.hk/login' }),
    reload: async () => {}, sendMessage: async () => { reads++ },
  } }
  await assert.rejects(globalThis.HsbcBackground.refreshAndInspect(api, 1, 'holdings', async () => {}), /会话已过期/)
  assert.equal(reads, 0)
})

test('等待页面完成时先注册监听，并在完成后移除监听', async () => {
  let listener
  let removed = false
  const events = { addListener: fn => { listener = fn }, removeListener: fn => { removed = fn === listener } }
  await globalThis.HsbcBackground.waitForReload({ tabs: { onUpdated: events } }, 7, async () => {
    assert.equal(typeof listener, 'function')
    listener(8, { status: 'complete' })
    listener(7, { status: 'complete' })
  }, 100)
  assert.equal(removed, true)
})

test('页面异步加载时重试检查直到内容就绪', async () => {
  let attempts = 0
  const result = await globalThis.HsbcBackground.inspectWhenReady(async () => {
    attempts++
    return attempts === 1 ? { ok: false, status: 'unknown', diagnostic: 'page_state_not_confirmed' } : { ok: true, status: 'connected' }
  }, async () => {}, 3)
  assert.equal(result.status, 'connected')
  assert.equal(attempts, 2)
})

test('后台预览变化时保留正在审阅的快照并禁止旧快照同步', () => {
  const old = { rows: [{ reference: 'A' }], checkedAt: 1 }
  const next = { ok: true, rows: [{ reference: 'B' }], checkedAt: 2 }
  const result = globalThis.HsbcBackground.prepareOrderPreview({ orderPending: old }, next)
  assert.deepEqual(result.orderPending, old)
  assert.deepEqual(result.orderResult, next)
  assert.match(result.orderError, /变化/)
})

test('未变化的订单快照不重复创建待确认预览', () => {
  const rows = [{ reference: 'A' }]
  const result = globalThis.HsbcBackground.prepareOrderPreview({ orderBaseline: rows }, { ok: true, rows, checkedAt: 2 })
  assert.equal(result.orderPending, null)
})

test('订单仅调整显示顺序时不重复提示变化', () => {
  const a = { reference: 'A' }, b = { reference: 'B' }
  const result = globalThis.HsbcBackground.prepareOrderPreview({ orderBaseline: [a, b] }, { ok: true, rows: [b, a], checkedAt: 2 })
  assert.equal(result.orderPending, null)
})

test('订单详情逐项匹配后才可形成完整预览', async () => {
  const initial = { ok: false, unresolved: [{ order: { reference: 'A' } }] }
  const seen = []
  const result = await globalThis.HsbcBackground.completeOrderDetails(initial,
    async reference => { seen.push(reference); return { reference } },
    (current, detail) => ({ ...current, ok: true, unresolved: [], detail }))
  assert.deepEqual(seen, ['A'])
  assert.equal(result.ok, true)
})

test('无法唯一定位详情时保留不可同步的预览', async () => {
  const initial = { ok: false, unresolved: [{ order: { reference: 'A' } }], warnings: ['未识别'] }
  const result = await globalThis.HsbcBackground.completeOrderDetails(initial, async () => { throw new Error('未找到详情入口') }, () => { throw new Error('不能调用') })
  assert.equal(result.ok, false)
  assert.match(result.warnings.join('；'), /未找到详情入口/)
})

test('订单详情不完整仍保存带警告的预览供用户查看', async () => {
  let saved
  const runner = globalThis.HsbcBackground.createRunner({
    ensureTabs: async () => ({ holdings: 1, orders: 2 }),
    refreshAndInspect: async (_id, kind) => kind === 'holdings' ? { ok: true, status: 'connected' } : { ok: false, warnings: ['详情不可用'] },
    save: async data => { saved = data },
  })
  assert.equal(await runner.run(), true)
  assert.deepEqual(saved.orders.warnings, ['详情不可用'])
})

test('后台持仓变化时保留旧待确认快照并更新当前结果', () => {
  const pending = { positions: [{ symbol: 'A', shares: 1 }] }
  const checked = { positions: [{ symbol: 'A', shares: 2 }], checkedAt: 10 }
  const prepared = globalThis.HsbcBackground.prepareHoldingsPreview({ baseline: [{ symbol: 'A', shares: 0 }], pending }, checked, () => [{ symbol: 'A' }])
  assert.equal(prepared.pending, pending)
  assert.equal(prepared.lastResult, checked)
  assert.match(prepared.lastError, /变化/)
})

test('新建页面尚在加载时等待完成后才检查', async () => {
  let listener
  const api = { tabs: {
    onUpdated: { addListener: fn => { listener = fn }, removeListener: () => {} },
    get: async () => ({ status: 'loading' }),
  } }
  const ready = globalThis.HsbcBackground.waitForPage(api, 3, 100)
  await Promise.resolve()
  listener(3, { status: 'complete' })
  await ready
})
test('页面切换导致消息通道关闭时重试，但其他错误立即停止', async () => {
  let attempts = 0
  const result = await globalThis.HsbcBackground.sendWhenReady(async () => {
    if (++attempts < 3) throw new Error('The message channel closed before a response was received')
    return 'ready'
  }, async () => {})
  assert.equal(result, 'ready')
  assert.equal(attempts, 3)
  await assert.rejects(globalThis.HsbcBackground.sendWhenReady(async () => { throw new Error('专用页面已跳转') }, async () => {}), /专用页面已跳转/)
})

test('仅将汇丰官方登录或登出地址视为会话失效', () => {
  const { isSessionRedirect } = globalThis.HsbcBackground
  assert.equal(isSessionRedirect('https://www.hsbc.com.hk/zh-hk/auth/?targetAuthLevel=40'), true)
  assert.equal(isSessionRedirect('https://www.hsbc.com.hk/zh-hk/log-off/'), true)
  assert.equal(isSessionRedirect('https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/login'), true)
  assert.equal(isSessionRedirect('https://www.hsbc.com.hk/zh-hk/investments/products/stocks/'), false)
  assert.equal(isSessionRedirect('https://www.hsbc.com.hk.evil.example/zh-hk/auth/'), false)
  assert.equal(isSessionRedirect('http://www.hsbc.com.hk/zh-hk/auth/'), false)
})

test('withOwnedTab 串行创建单页、不触发冗余 reload 且结束后立即关闭', async () => {
  const events = []
  let reloads = 0
  const api = {
    tabs: {
      create: async ({ url, active }) => { events.push(['create', url, active]); return { id: 88 } },
      get: async id => ({ id, status: 'complete', url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio' }),
      reload: async () => { reloads++ },
      remove: async id => { events.push(['remove', id]) },
      onUpdated: { addListener: () => {}, removeListener: () => {} },
    },
  }
  const res = await globalThis.HsbcBackground.withOwnedTab(api, 'holdings', {
    saveOwned: async id => events.push(['saveOwned', id]),
    clearOwned: async id => events.push(['clearOwned', id]),
    work: async id => { events.push(['work', id]); return 'ok' },
  })
  assert.equal(res, 'ok')
  assert.equal(reloads, 0)
  assert.deepEqual(events, [
    ['create', 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', false],
    ['saveOwned', 88],
    ['work', 88],
    ['remove', 88],
    ['clearOwned', 88],
  ])
})

test('withOwnedTab 即使工作异常也立即关闭临时页', async () => {
  const events = []
  const api = {
    tabs: {
      create: async () => ({ id: 99 }),
      get: async () => ({ id: 99, status: 'complete', url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-status' }),
      remove: async id => { events.push(['remove', id]) },
      onUpdated: { addListener: () => {}, removeListener: () => {} },
    },
  }
  await assert.rejects(globalThis.HsbcBackground.withOwnedTab(api, 'orders', {
    saveOwned: async id => events.push(['save', id]),
    clearOwned: async id => events.push(['clear', id]),
    work: async () => { throw new Error('boom') },
  }), /boom/)
  assert.deepEqual(events, [['save', 99], ['remove', 99], ['clear', 99]])
})

test('selectIdleKeepTab 空闲时仅保留 1 个主会话页，保护激活页/预览页/登录页', () => {
  const tabs = [
    { id: 1, url: 'https://www.hsbc.com.hk/zh-hk/online/dashboard/', active: false },
    { id: 2, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio?secret=1', active: false },
    { id: 3, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/order-status', active: false },
    { id: 4, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', active: true },
    { id: 5, url: 'https://www.hsbc.com.hk/zh-hk/auth/', active: false },
    { id: 6, url: 'https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio', active: false },
  ]
  const res = globalThis.HsbcBackground.selectIdleKeepTab(tabs, { ownedTabIds: [6], protectedTabIds: [3] })
  assert.equal(res.keepTab.id, 4)
  assert.deepEqual(res.closeTabs.map(item => item.tab.id), [2, 1])

  const summary = globalThis.HsbcBackground.summarizeHsbcTabs(tabs, [6])
  assert.equal(summary.userTabCount, 5)
  assert.equal(summary.ownedTabCount, 1)
  assert.equal(summary.tabs.every(t => !t.path.includes('secret=1')), true)
})
