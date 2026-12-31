(() => {
  const INTERACTIVE_SELECTOR = 'button, [role="button"], [role="tab"], [role="rowheader"], input[type="button"], input[type="submit"], a[href]'
  const INPUT_SELECTOR = 'input, select, textarea, [contenteditable="true"]'
  const VOLATILE_ID_PATTERN = /^(:r|radix-|headlessui-|el-id-|ant-|rc-|mui-)/i
  const VOLATILE_CLASS_PATTERN = /(active|hover|focus|disabled|loading|ripple|\d{4,})/i

  function cssEscape(value) {
    const raw = String(value ?? '')
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
      return CSS.escape(raw)
    }
    return raw.replace(/([^\w-])/g, '\\$1')
  }

  function isLikelyStableId(id) {
    return Boolean(id) && !VOLATILE_ID_PATTERN.test(id) && !/\d{5,}/.test(id)
  }

  function getStableClasses(el) {
    const list = el?.classList
    if (!list) return []
    return Array.from(list).filter(
      cls => cls && cls.length <= 50 && !VOLATILE_CLASS_PATTERN.test(cls)
    )
  }

  function isIgnored(el, ignoreSelector) {
    if (!ignoreSelector || !el?.closest) return false
    try { return Boolean(el.closest(ignoreSelector)) } catch { return false }
  }

  function resolveClickable(el, { ignoreSelector = '' } = {}) {
    if (!el || el.nodeType !== 1) return el
    if (isIgnored(el, ignoreSelector)) return el
    // 输入框、下拉框、文本域直接保留自身，避免误归位到外层表单按钮。
    const input = typeof el.closest === 'function' ? el.closest(INPUT_SELECTOR) : null
    if (input && !isIgnored(input, ignoreSelector)) return input
    const target = typeof el.closest === 'function' ? el.closest(INTERACTIVE_SELECTOR) : null
    if (target && !isIgnored(target, ignoreSelector)) return target
    return el
  }

  function isVisible(el, { ignoreSelector = '' } = {}) {
    if (!el || el.isConnected === false) return false
    if (isIgnored(el, ignoreSelector)) return false
    if (typeof getComputedStyle === 'function') {
      try {
        const style = getComputedStyle(el)
        if (style && (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0)) {
          return false
        }
      } catch { /* 测试环境或脱离文档节点忽略样式读取异常。 */ }
    }
    if (typeof el.getClientRects === 'function') {
      const rects = el.getClientRects()
      if (!rects || rects.length === 0) return false
    }
    if (typeof el.getBoundingClientRect === 'function') {
      const rect = el.getBoundingClientRect()
      if (rect && (rect.width <= 0 || rect.height <= 0)) return false
    }
    return true
  }

  function isEnabled(el) {
    if (!el) return false
    if (el.disabled) return false
    if (el.getAttribute?.('aria-disabled') === 'true') return false
    if (el.classList && (el.classList.contains('is-disabled') || el.classList.contains('disabled'))) return false
    return true
  }

  function buildPathSelector(el, { maxDepth = 5, doc = typeof document !== 'undefined' ? document : null } = {}) {
    const parts = []
    let cur = el
    let depth = 0
    while (cur && cur.nodeType === 1 && cur !== doc?.body && cur !== doc?.documentElement && depth < maxDepth) {
      if (isLikelyStableId(cur.id)) {
        parts.unshift(`#${cssEscape(cur.id)}`)
        break
      }
      let seg = String(cur.tagName || '').toLowerCase()
      if (!seg) break
      const classes = getStableClasses(cur).slice(0, 2)
      if (classes.length) seg += classes.map(cls => `.${cssEscape(cls)}`).join('')
      parts.unshift(seg)
      cur = cur.parentElement
      depth++
    }
    return parts.join(' > ')
  }

  function sanitizeText(raw, { maxLength = 40 } = {}) {
    const collapsed = String(raw ?? '').trim().replace(/\s+/g, ' ')
    if (!collapsed) return ''
    // 脱敏处理银行账号与 6 位以上长数字，防止开发取证意外带出敏感数值。
    const masked = collapsed
      .replace(/\b\d{3,}-\d{3,}(?:-\d{2,})?\b/g, '[ACCT]')
      .replace(/\b\d{6,}\b/g, '[NUM]')
    return masked.length > maxLength ? `${masked.slice(0, maxLength)}…` : masked
  }

  function safeQueryVisibleCount(selector, { doc, ignoreSelector }) {
    if (!selector || !doc?.querySelectorAll) return 0
    try {
      return Array.from(doc.querySelectorAll(selector)).filter(node => isVisible(node, { ignoreSelector })).length
    } catch {
      return 0
    }
  }

  function findContainerId(el) {
    let cur = el?.parentElement || null
    let depth = 0
    while (cur && cur.nodeType === 1 && depth < 12) {
      if (isLikelyStableId(cur.id)) return cur.id
      cur = cur.parentElement
      depth++
    }
    return ''
  }

  function describeElement(rawEl, {
    ignoreSelector = '',
    doc = typeof document !== 'undefined' ? document : null,
    loc = typeof location !== 'undefined' ? location : null,
  } = {}) {
    const target = resolveClickable(rawEl, { ignoreSelector })
    if (!target) return null
    const id = String(target.id || '')
    const stableId = isLikelyStableId(id) ? id : ''
    const ownLocaleKey = target.getAttribute?.('data-locale-key') || ''
    const childLocaleKey = !ownLocaleKey ? (target.querySelector?.('[data-locale-key]')?.getAttribute?.('data-locale-key') || '') : ''
    const localeKey = ownLocaleKey || childLocaleKey
    const ariaLabel = target.getAttribute?.('aria-label') || ''
    const classes = getStableClasses(target).slice(0, 5)
    const pathSelector = buildPathSelector(target, { doc })

    let recommendedSelector = pathSelector
    if (stableId) recommendedSelector = `#${cssEscape(stableId)}`
    else if (localeKey) recommendedSelector = `[data-locale-key="${cssEscape(localeKey)}"]`
    else if (ariaLabel) recommendedSelector = `[aria-label="${cssEscape(ariaLabel)}"]`

    const rawText = target.innerText || target.textContent || target.getAttribute?.('placeholder') || ariaLabel || target.getAttribute?.('title') || ''
    return {
      host: loc?.hostname || '',
      path: loc?.pathname || '',
      tag: String(target.tagName || '').toLowerCase(),
      id,
      stableId,
      role: target.getAttribute?.('role') || '',
      type: target.getAttribute?.('type') || '',
      name: target.getAttribute?.('name') || '',
      localeKey,
      ariaLabel: sanitizeText(ariaLabel),
      ariaControls: target.getAttribute?.('aria-controls') || '',
      ariaSelected: target.getAttribute?.('aria-selected') ?? '',
      ariaExpanded: target.getAttribute?.('aria-expanded') ?? '',
      text: sanitizeText(rawText),
      classes,
      pathSelector,
      recommendedSelector,
      matchCount: safeQueryVisibleCount(recommendedSelector, { doc, ignoreSelector }),
      containerId: findContainerId(target),
      capturedAt: new Date().toISOString(),
    }
  }

  function triggerClick(el) {
    if (!el) return
    try { el.scrollIntoView?.({ block: 'center', inline: 'center', behavior: 'instant' }) } catch {}
    const rect = typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect() : null
    const opts = {
      bubbles: true,
      cancelable: true,
      view: typeof window !== 'undefined' ? window : undefined,
      clientX: rect ? rect.left + rect.width / 2 : 0,
      clientY: rect ? rect.top + rect.height / 2 : 0,
      button: 0,
    }
    try {
      if (typeof PointerEvent === 'function') el.dispatchEvent?.(new PointerEvent('pointerdown', opts))
      if (typeof MouseEvent === 'function') el.dispatchEvent?.(new MouseEvent('mousedown', opts))
      if (typeof PointerEvent === 'function') el.dispatchEvent?.(new PointerEvent('pointerup', opts))
      if (typeof MouseEvent === 'function') el.dispatchEvent?.(new MouseEvent('mouseup', opts))
    } catch {}
    if (typeof el.click === 'function') {
      el.click()
    } else if (typeof MouseEvent === 'function') {
      el.dispatchEvent?.(new MouseEvent('click', opts))
    }
  }

  globalThis.HsbcDomHelper = {
    cssEscape,
    isLikelyStableId,
    getStableClasses,
    resolveClickable,
    isVisible,
    isEnabled,
    buildPathSelector,
    sanitizeText,
    describeElement,
    triggerClick,
  }
})()
