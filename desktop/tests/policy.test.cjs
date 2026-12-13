const test = require('node:test')
const assert = require('node:assert/strict')
const { isLocalPage, isExternalUrl } = require('../policy.cjs')

test('桌面窗口只允许本机看盘入口导航', () => {
  assert.equal(isLocalPage('http://127.0.0.1:5173/'), true)
  assert.equal(isLocalPage('http://localhost:5173/anything'), true)
  assert.equal(isLocalPage('https://www.hsbc.com.hk/'), false)
  assert.equal(isLocalPage('http://localhost.evil.test:5173/'), false)
  assert.equal(isLocalPage('http://localhost:5173@evil.test/'), false)
})

test('外部浏览器仅接收 HTTPS 链接', () => {
  assert.equal(isExternalUrl('https://www.hsbc.com.hk/zh-hk/'), true)
  assert.equal(isExternalUrl('file:///C:/secret'), false)
  assert.equal(isExternalUrl('javascript:alert(1)'), false)
})
