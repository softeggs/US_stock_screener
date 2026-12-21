(() => {
  if (globalThis.HsbcKeepAlive) return
  const normalize = value => String(value || '').replace(/\s+/g, '')
  const controlLabel = control => normalize(control.innerText || control.value || control.getAttribute?.('aria-label'))
  const bankLabel = '保持登入狀態'
  const investmentLabel = '是的，保持繼續登入'
  const DEFAULT_KEEPALIVE_HOURS = 8
  const durationHours = value => Number.isInteger(value) && value >= 1 && value <= 12 ? value : DEFAULT_KEEPALIVE_HOURS
  const activeUntil = (now, hours) => now + durationHours(hours) * 3600000

  function isDashboard(url) {
    return url.origin === 'https://www.hsbc.com.hk' && /^\/zh-hk\/online\/dashboard\/?$/.test(url.pathname)
  }

  function isHsbcPage(url) {
    return url?.protocol === 'https:' && (url.hostname === 'hsbc.com.hk' || url.hostname.endsWith('.hsbc.com.hk'))
  }

  function inspectPrompt(doc, visible) {
    if (!isHsbcPage(doc.location)) return null
    // 汇丰不同页面会使用两种提示，按弹窗内容识别，避免把页面上的业务按钮当成续签。
    const controls = 'button, input[type="button"], input[type="submit"], [role="button"], a'
    const buttons = Array.from(doc.querySelectorAll(controls))
      .filter(button => [bankLabel, investmentLabel].includes(controlLabel(button)))
      .filter(button => visible(button) && !button.disabled && button.getAttribute('aria-disabled') !== 'true')
    const matches = []
    for (const button of buttons) {
      const hasCountdown = controlLabel(button) === bankLabel
      for (let parent = button.parentElement; parent && parent !== doc.body; parent = parent.parentElement) {
        const text = normalize(parent.innerText)
        if (hasCountdown) {
          // “自動登出”本身也含“登出”，必须另外核对独立的退出操作。
          const countdownMatch = text.match(/您將會在([1-9]\d*)秒後自動登出/)
          if (!text.includes('逾時警告') || !countdownMatch) continue
          if (visible(parent) && Array.from(parent.querySelectorAll(controls))
            .some(node => controlLabel(node) === '登出' && visible(node))) {
            matches.push({ button, promptKind: 'bank_countdown', countdownSec: Number(countdownMatch[1]) })
            break
          }
          continue
        }
        if (text.includes('您是次的登入時段即將完結') && text.includes('登出') && visible(parent)) {
          matches.push({ button, promptKind: 'investment_warning', countdownSec: null })
          break
        }
      }
    }
    return matches.length === 1 ? matches[0] : null
  }

  function findButton(doc, visible) {
    return inspectPrompt(doc, visible)?.button || null
  }

  function createMonitor({ find, inspect = null, click, random = Math.random, schedule = setTimeout, cancel = clearTimeout, log = () => {}, isActive = () => true, authorize = () => true, immediate = () => false }) {
    let timer = null, target = null, targetMeta = {}, clicked = false, generation = 0
    const resolvePrompt = () => {
      if (inspect) return inspect()
      const button = find()
      return button ? { button } : null
    }
    const buildMeta = info => {
      const meta = {}
      if (info?.promptKind) meta.promptKind = info.promptKind
      if (Number.isInteger(info?.countdownSec)) meta.countdownSec = info.countdownSec
      return meta
    }
    return {
      scan() {
        if (!isActive()) {
          if (timer !== null) { cancel(timer); log('keepalive_cancelled', targetMeta) }
          timer = null; target = null; targetMeta = {}; clicked = false; generation++
          return
        }
        const matched = resolvePrompt()
        const found = matched?.button || null
        if (!found) {
          if (timer !== null) { cancel(timer); log('keepalive_cancelled', targetMeta) }
          if (clicked) log('keepalive_closed', targetMeta)
          timer = null; target = null; targetMeta = {}; clicked = false; generation++
          return
        }
        if (clicked || timer !== null) return
        target = found
        targetMeta = buildMeta(matched)
        const currentGeneration = ++generation
        // 投资平台无秒级倒计时提示，缩短随机延迟至 2 秒内以防浏览器后台节流错过窗口。
        const delayMs = immediate(found) ? 0 : Math.floor(random() * 2000)
        log('keepalive_detected', { delayMs, ...targetMeta })
        timer = schedule(async () => {
          // 用户可能已手动关闭弹窗，延时结束时必须重新核验同一按钮。
          let allowed = false
          try { allowed = await authorize() } catch {}
          if (generation !== currentGeneration) return
          timer = null
          const latest = resolvePrompt()
          if (allowed && isActive() && latest?.button === target) {
            const latestMeta = buildMeta(latest)
            if (Object.keys(latestMeta).length) targetMeta = latestMeta
            try { click(target); clicked = true; log('keepalive_clicked', targetMeta) }
            catch { log('keepalive_click_failed', targetMeta) }
          } else log('keepalive_changed', targetMeta)
          target = null
        }, delayMs)
      },
    }
  }

  globalThis.HsbcKeepAlive = { inspectPrompt, findButton, createMonitor, DEFAULT_KEEPALIVE_HOURS, durationHours, activeUntil, isDashboard, isHsbcPage }
  if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') return
  const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible' && getComputedStyle(node).display !== 'none'
  const log = (event, data) => { void chrome.runtime.sendMessage({ type: 'DEBUG_LOG', event, data }).catch(() => {}) }
  let deadline = 0
  const isActive = () => Number.isFinite(deadline) && Date.now() < deadline
  const monitor = createMonitor({
    find: () => findButton(document, visible),
    inspect: () => inspectPrompt(document, visible),
    click: button => button.click(),
    log,
    isActive,
    immediate: button => controlLabel(button) === bankLabel,
    authorize: async () => { const stored = await chrome.storage.local.get(['keepaliveUntil']); return Number.isFinite(stored.keepaliveUntil) && Date.now() < stored.keepaliveUntil && deadline === stored.keepaliveUntil },
  })
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === 'local' && changes.keepaliveUntil) { deadline = changes.keepaliveUntil.newValue || 0; monitor.scan() }
  })
  new MutationObserver(() => monitor.scan()).observe(document.documentElement, { childList: true, subtree: true, attributes: true, characterData: true })
  if (typeof setInterval === 'function') setInterval(() => monitor.scan(), 5000)
  log('monitor_started')
  chrome.storage.local.get(['keepaliveUntil']).then(state => { deadline = state.keepaliveUntil || 0; monitor.scan() }).catch(() => {})
})()
