(() => {
  if (globalThis.HsbcKeepAlive) return
  const normalize = value => String(value || '').replace(/\s+/g, '')
  const controlLabel = control => normalize(control.innerText || control.value || control.getAttribute?.('aria-label'))
  const bankLabel = '保持登入狀態'
  const investmentLabel = '是的，保持繼續登入'
  const durationHours = value => Number.isInteger(value) && value >= 1 && value <= 4 ? value : 1
  const activeUntil = (now, hours) => now + durationHours(hours) * 3600000

  function isDashboard(url) {
    return url.origin === 'https://www.hsbc.com.hk' && /^\/zh-hk\/online\/dashboard\/?$/.test(url.pathname)
  }

  function isHsbcPage(url) {
    return url?.protocol === 'https:' && (url.hostname === 'hsbc.com.hk' || url.hostname.endsWith('.hsbc.com.hk'))
  }

  function findButton(doc, visible) {
    if (!isHsbcPage(doc.location)) return null
    // 汇丰不同页面会使用两种提示，按弹窗内容识别，避免把页面上的业务按钮当成续签。
    const controls = 'button, input[type="button"], input[type="submit"], [role="button"], a'
    const buttons = Array.from(doc.querySelectorAll(controls))
      .filter(button => [bankLabel, investmentLabel].includes(controlLabel(button)))
      .filter(button => visible(button) && !button.disabled && button.getAttribute('aria-disabled') !== 'true')
    const matches = buttons.filter(button => {
      const hasCountdown = controlLabel(button) === bankLabel
      for (let parent = button.parentElement; parent && parent !== doc.body; parent = parent.parentElement) {
        const text = normalize(parent.innerText)
        if (hasCountdown) {
          // “自動登出”本身也含“登出”，必须另外核对独立的退出操作。
          if (!text.includes('逾時警告') || !/您將會在[1-9]\d*秒後自動登出/.test(text)) continue
          return visible(parent) && Array.from(parent.querySelectorAll(controls))
            .some(node => controlLabel(node) === '登出' && visible(node))
        }
        if (text.includes('您是次的登入時段即將完結') && text.includes('登出')) return visible(parent)
      }
      return false
    })
    return matches.length === 1 ? matches[0] : null
  }

  function createMonitor({ find, click, random = Math.random, schedule = setTimeout, cancel = clearTimeout, log = () => {}, isActive = () => true, authorize = () => true, immediate = () => false }) {
    let timer = null, target = null, clicked = false, generation = 0
    return {
      scan() {
        if (!isActive()) {
          if (timer !== null) { cancel(timer); log('keepalive_cancelled') }
          timer = null; target = null; clicked = false; generation++
          return
        }
        const found = find()
        if (!found) {
          if (timer !== null) { cancel(timer); log('keepalive_cancelled') }
          if (clicked) log('keepalive_closed')
          timer = null; target = null; clicked = false; generation++
          return
        }
        if (clicked || timer !== null) return
        target = found
        const currentGeneration = ++generation
        // 有倒计时的弹窗立即复核，避免随机等待超过剩余时间。
        const delayMs = immediate(found) ? 0 : Math.floor(random() * 20000)
        log('keepalive_detected', { delayMs })
        timer = schedule(async () => {
          // 用户可能已手动关闭弹窗，延时结束时必须重新核验同一按钮。
          let allowed = false
          try { allowed = await authorize() } catch {}
          if (generation !== currentGeneration) return
          timer = null
          if (allowed && isActive() && find() === target) {
            try { click(target); clicked = true; log('keepalive_clicked') }
            catch { log('keepalive_click_failed') }
          } else log('keepalive_changed')
          target = null
        }, delayMs)
      },
    }
  }

  globalThis.HsbcKeepAlive = { findButton, createMonitor, durationHours, activeUntil, isDashboard, isHsbcPage }
  if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') return
  const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible' && getComputedStyle(node).display !== 'none'
  const log = (event, data) => { void chrome.runtime.sendMessage({ type: 'DEBUG_LOG', event, data }).catch(() => {}) }
  let deadline = 0
  const isActive = () => Number.isFinite(deadline) && Date.now() < deadline
  const monitor = createMonitor({ find: () => findButton(document, visible), click: button => button.click(), log, isActive,
    immediate: button => controlLabel(button) === bankLabel,
    authorize: async () => { const stored = await chrome.storage.local.get(['keepaliveUntil']); return Number.isFinite(stored.keepaliveUntil) && Date.now() < stored.keepaliveUntil && deadline === stored.keepaliveUntil } })
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === 'local' && changes.keepaliveUntil) { deadline = changes.keepaliveUntil.newValue || 0; monitor.scan() }
  })
  new MutationObserver(() => monitor.scan()).observe(document.documentElement, { childList: true, subtree: true, attributes: true, characterData: true })
  log('monitor_started')
  chrome.storage.local.get(['keepaliveUntil']).then(state => { deadline = state.keepaliveUntil || 0; monitor.scan() }).catch(() => {})
})()
