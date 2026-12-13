import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import '../keepalive.js'

function timeoutFixture() {
  const body = {}
  const logout = { innerText: '登出' }
  const dialog = {
    parentElement: body, innerText: '逾時警告\n您將會在 32 秒後自動登出。\n登出 保持登入狀態',
    querySelectorAll: () => [logout, button],
  }
  const button = { innerText: '保持登入狀態', parentElement: dialog, getAttribute: () => null }
  const buttons = [button]
  const document = { location: new URL('https://www.hsbc.com.hk/zh-hk/online/dashboard/'), body, querySelectorAll: () => buttons }
  return { document, button, buttons, dialog, logout }
}

test('主页要求有效倒计时、独立登出操作及唯一可用按钮', () => {
  const { document, button, buttons, dialog, logout } = timeoutFixture()
  const find = () => globalThis.HsbcKeepAlive.findButton(document, node => !node.hidden)
  assert.equal(find(), button)
  document.location = new URL('https://hsbc.com.hk/zh-hk/online/accounts/')
  assert.equal(find(), button)
  document.location = new URL('https://personal-banking.hsbc.com.hk/other-page')
  assert.equal(find(), button)
  document.location = new URL('https://hsbc.com.hk.example.com/zh-hk/online/dashboard/')
  assert.equal(find(), null)
  document.location = new URL('http://www.hsbc.com.hk/zh-hk/online/dashboard/')
  assert.equal(find(), null)
  document.location = new URL('https://www.hsbc.com.hk/zh-hk/online/accounts/')
  buttons.push({ ...button }); assert.equal(find(), null); buttons.pop()
  logout.hidden = true; assert.equal(find(), null); logout.hidden = false
  button.disabled = true; assert.equal(find(), null); button.disabled = false
  for (const text of ['逾時警告 您將會在 0 秒後自動登出。', '交易確認 您將會在 32 秒後自動登出。', '逾時警告 登出']) {
    dialog.innerText = text
    assert.equal(find(), null)
  }
})

test('汇丰全域续签脚本加载后复核弹窗、停止状态并只点击一次', async () => {
  const manifest = JSON.parse(await readFile(new URL('../manifest.json', import.meta.url), 'utf8'))
  const scripts = manifest.content_scripts.filter(group => group.js.includes('keepalive.js'))
  assert.equal(scripts.length, 1)
  assert.deepEqual(scripts[0].matches, ['https://*.hsbc.com.hk/*'])
  const { document, button, dialog, logout } = timeoutFixture()
  let scan, change, callback, clicks = 0
  const events = []
  const state = { keepaliveUntil: Date.now() + 60000 }
  for (const node of [button, dialog, logout]) node.getClientRects = () => [1]
  button.click = () => clicks++
  const source = await readFile(new URL('../keepalive.js', import.meta.url), 'utf8')
  vm.runInNewContext(source, {
    document, MutationObserver: class { constructor(fn) { scan = fn } observe() {} },
    getComputedStyle: () => ({ visibility: 'visible', display: 'block' }),
    setTimeout(fn, ms) { assert.equal(ms, 0); callback = fn; return 1 }, clearTimeout() {},
    chrome: { runtime: { sendMessage: async message => events.push(message.event) },
      storage: { local: { get: async () => state }, onChanged: { addListener(fn) { change = fn } } } },
  })
  await new Promise(resolve => setImmediate(resolve))
  document.location.pathname = '/zh-hk/online/accounts/'
  const timeoutText = dialog.innerText
  dialog.innerText = '新页面没有超时提示'
  await callback(); assert.equal(clicks, 0)
  dialog.innerText = timeoutText
  scan(); change({ keepaliveUntil: { newValue: 0 } }, 'local')
  await callback(); assert.equal(clicks, 0)
  change({ keepaliveUntil: { newValue: state.keepaliveUntil } }, 'local')
  await callback(); scan(); scan()
  assert.equal(clicks, 1)
  assert.equal(events.at(-1), 'keepalive_clicked')
})

test('主页同时显示登出和股票交易入口时通知后台，隐藏菜单不会遮挡入口', async () => {
  const messages = []
  const visible = { getClientRects: () => [1] }
  const hidden = { getClientRects: () => [] }
  const document = { documentElement: {}, querySelectorAll: selector => selector === 'button'
    ? [{ ...visible, innerText: '登出' }]
    : [hidden, visible] }
  const source = await readFile(new URL('../dashboard.js', import.meta.url), 'utf8')
  vm.runInNewContext(source, { document, MutationObserver: class { observe() {} }, setTimeout,
    chrome: { runtime: { sendMessage: async message => { messages.push(message.type) } } } })
  assert.deepEqual(messages, ['DASHBOARD_CONNECTED'])
})
