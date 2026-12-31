(() => {
  if (typeof window.__HSBC_DOM_PICKER_CLEANUP__ === 'function') {
    window.__HSBC_DOM_PICKER_CLEANUP__()
  }

  const helper = globalThis.HsbcDomHelper
  if (!helper) {
    console.warn('[元素拾取器] 缺少 dom-helper.js')
    return
  }

  const PANEL_ID = '__hsbc_dom_picker_panel__'
  const HIGHLIGHT_ID = '__hsbc_dom_picker_highlight__'
  const IGNORE_SELECTOR = `#${PANEL_ID}, #${HIGHLIGHT_ID}`

  const state = {
    picking: true,
    items: [],
    suppressUntil: 0,
    dragging: false,
    dragOffsetX: 0,
    dragOffsetY: 0,
  }

  // 使用纯 createElement 构建节点，避免 innerHTML 触发 Trusted Types 限制。
  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag)
    for (const [key, value] of Object.entries(attrs)) {
      if (key === 'style' && typeof value === 'object') {
        Object.assign(el.style, value)
      } else if (key.startsWith('on') && typeof value === 'function') {
        el.addEventListener(key.slice(2).toLowerCase(), value)
      } else if (key in el) {
        el[key] = value
      } else {
        el.setAttribute(key, value)
      }
    }
    for (const child of children) {
      if (child == null) continue
      el.appendChild(typeof child === 'object' ? child : document.createTextNode(String(child)))
    }
    return el
  }

  const highlightBox = h('div', {
    id: HIGHLIGHT_ID,
    style: {
      position: 'fixed',
      zIndex: '2147483646',
      pointerEvents: 'none',
      border: '2px solid #38bdf8',
      background: 'rgba(56, 189, 248, 0.14)',
      borderRadius: '4px',
      display: 'none',
      boxSizing: 'border-box',
    },
  })

  const statusText = h('div', {
    style: {
      fontSize: '11px',
      color: '#bae6fd',
      minHeight: '16px',
      marginTop: '6px',
      wordBreak: 'break-all',
    },
  }, '拾取中：点击页面元素即可捕获（零误触）')

  const listEl = h('ul', {
    style: {
      listStyle: 'none',
      margin: '8px 0 0',
      padding: '0',
      maxHeight: '220px',
      overflowY: 'auto',
      display: 'flex',
      flexDirection: 'column',
      gap: '6px',
    },
  })

  const btnStyle = {
    border: '1px solid #334155',
    borderRadius: '6px',
    padding: '5px 8px',
    background: '#1e293b',
    color: '#e2e8f0',
    fontSize: '12px',
    cursor: 'pointer',
  }

  const toggleBtn = h('button', {
    type: 'button',
    style: { ...btnStyle, background: '#0369a1', borderColor: '#38bdf8', fontWeight: '600' },
    onClick: () => setPicking(!state.picking),
  }, '暂停拾取')

  async function copyText(text) {
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
        return true
      }
    } catch {}
    try {
      const ta = h('textarea', {
        value: text,
        style: { position: 'fixed', left: '-9999px', top: '0', opacity: '0' },
      })
      document.body.appendChild(ta)
      ta.select?.()
      const ok = Boolean(document.execCommand?.('copy'))
      ta.remove?.()
      return ok
    } catch {
      return false
    }
  }

  function persistToExtension() {
    try {
      chrome?.runtime?.sendMessage?.({
        type: 'DOM_PICKER_CAPTURED',
        payload: {
          host: location.hostname,
          path: location.pathname,
          updatedAt: new Date().toISOString(),
          items: state.items,
        },
      })?.catch?.(() => {})
    } catch {}
  }

  function renderList() {
    listEl.replaceChildren?.()
    if (!listEl.replaceChildren) {
      while (listEl.firstChild) listEl.removeChild(listEl.firstChild)
    }
    state.items.forEach((item, index) => {
      const badge = item.matchCount === 1 ? '唯一' : `命中 ${item.matchCount}`
      const removeBtn = h('button', {
        type: 'button',
        title: '移除此条',
        style: {
          border: 'none',
          background: 'transparent',
          color: '#94a3b8',
          cursor: 'pointer',
          padding: '0 4px',
          fontSize: '13px',
        },
        onClick: () => {
          state.items.splice(index, 1)
          renderList()
          persistToExtension()
          statusText.textContent = `已移除，当前共 ${state.items.length} 条`
        },
      }, '×')
      const row = h(
        'li',
        {
          style: {
            border: '1px solid #334155',
            borderRadius: '6px',
            padding: '6px 8px',
            background: '#0f172a',
            fontSize: '11px',
            lineHeight: '1.4',
          },
        },
        h(
          'div',
          { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' } },
          h('strong', { style: { color: '#7dd3fc', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } },
            `${index + 1}. <${item.tag}> ${item.text || item.localeKey || item.id || '(无文本)'}`
          ),
          h('span', { style: { display: 'flex', alignItems: 'center', gap: '4px', flexShrink: '0' } },
            h('span', { style: { color: item.matchCount === 1 ? '#4ade80' : '#fbbf24' } }, badge),
            removeBtn
          )
        ),
        h('div', { style: { color: '#cbd5e1', fontFamily: 'ui-monospace, monospace', wordBreak: 'break-all', marginTop: '2px' } },
          item.recommendedSelector || item.pathSelector || '(无选择器)'
        )
      )
      listEl.appendChild(row)
    })
  }

  function setPicking(next) {
    state.picking = Boolean(next)
    toggleBtn.textContent = state.picking ? '暂停拾取' : '继续拾取'
    toggleBtn.style.background = state.picking ? '#0369a1' : '#1e293b'
    if (!state.picking) highlightBox.style.display = 'none'
    statusText.textContent = state.picking
      ? '拾取中：点击页面元素即可捕获（零误触）'
      : '已暂停：可正常操作页面（打开弹窗后按 Space 继续拾取）'
  }

  function hideHighlight() {
    highlightBox.style.display = 'none'
  }

  function onMouseMove(event) {
    if (!state.picking || state.dragging) return
    const raw = event.target
    if (!raw || raw.nodeType !== 1 || raw.closest?.(IGNORE_SELECTOR)) {
      hideHighlight()
      return
    }
    const target = helper.resolveClickable(raw, { ignoreSelector: IGNORE_SELECTOR })
    const rect = target?.getBoundingClientRect?.()
    if (!rect || rect.width <= 0 || rect.height <= 0) {
      hideHighlight()
      return
    }
    Object.assign(highlightBox.style, {
      display: 'block',
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
    })
  }

  function onMouseDownCapture(event) {
    if (!state.picking) return
    const raw = event.target
    if (!raw || raw.nodeType !== 1 || raw.closest?.(IGNORE_SELECTOR)) return
    event.preventDefault?.()
    event.stopImmediatePropagation?.()
    state.suppressUntil = Date.now() + 400
    const desc = helper.describeElement(raw, { ignoreSelector: IGNORE_SELECTOR })
    if (!desc) return
    state.items.push(desc)
    if (state.items.length > 30) state.items = state.items.slice(-30)
    renderList()
    persistToExtension()
    const payloadJson = JSON.stringify(state.items, null, 2)
    void copyText(payloadJson).then(copied => {
      statusText.textContent = `已捕获 ${state.items.length} 条（${desc.matchCount === 1 ? '唯一命中' : `命中 ${desc.matchCount} 个`}）${copied ? '，已复制 JSON' : '，可点复制按钮'}`
    })
  }

  function onSuppressClickCapture(event) {
    if (Date.now() > state.suppressUntil) return
    const raw = event.target
    if (raw?.closest?.(IGNORE_SELECTOR)) return
    event.preventDefault?.()
    event.stopImmediatePropagation?.()
  }

  function onKeyDown(event) {
    if (event.key === 'Escape') {
      event.preventDefault?.()
      if (state.picking) setPicking(false)
      else cleanup()
    } else if (event.code === 'Space' && !/^(INPUT|TEXTAREA|SELECT)$/i.test(event.target?.tagName || '')) {
      event.preventDefault?.()
      setPicking(!state.picking)
    }
  }

  const copyAllBtn = h('button', {
    type: 'button',
    style: btnStyle,
    onClick: () => {
      if (!state.items.length) {
        statusText.textContent = '暂无已拾取元素'
        return
      }
      const text = JSON.stringify(state.items, null, 2)
      void copyText(text).then(ok => {
        statusText.textContent = ok ? `已复制 ${state.items.length} 条脱敏 JSON 到剪贴板` : '复制失败，请检查页面焦点'
      })
    },
  }, '复制 JSON')

  const clearBtn = h('button', {
    type: 'button',
    style: btnStyle,
    onClick: () => {
      state.items = []
      renderList()
      persistToExtension()
      statusText.textContent = '已清空拾取列表'
    },
  }, '清空')

  const closeBtn = h('button', {
    type: 'button',
    title: '关闭拾取器',
    style: { ...btnStyle, padding: '2px 7px' },
    onClick: () => cleanup(),
  }, '×')

  const header = h(
    'div',
    {
      style: {
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '8px',
        cursor: 'move',
        paddingBottom: '6px',
        borderBottom: '1px solid #334155',
        marginBottom: '8px',
      },
      onMouseDown: event => {
        const rect = panel.getBoundingClientRect()
        state.dragging = true
        state.dragOffsetX = event.clientX - rect.left
        state.dragOffsetY = event.clientY - rect.top
      },
    },
    h('strong', { style: { fontSize: '13px', color: '#f8fafc' } }, '元素拾取器（脱敏）'),
    closeBtn
  )

  const panel = h(
    'div',
    {
      id: PANEL_ID,
      style: {
        position: 'fixed',
        top: '16px',
        right: '16px',
        width: '320px',
        zIndex: '2147483647',
        background: 'rgba(11, 18, 32, 0.96)',
        color: '#e2e8f0',
        border: '1px solid #38bdf8',
        borderRadius: '10px',
        padding: '10px 12px',
        boxShadow: '0 12px 32px rgba(0,0,0,0.45)',
        font: '12px/1.4 -apple-system, BlinkMacSystemFont, sans-serif',
      },
    },
    header,
    h('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } }, toggleBtn, copyAllBtn, clearBtn),
    statusText,
    listEl,
    h('div', { style: { fontSize: '10px', color: '#94a3b8', marginTop: '8px', lineHeight: '1.35' } },
      '提示：Space 暂停/继续 · ESC 先暂停再关闭。已自动脱敏账号与长数字。'
    )
  )

  function onDragMove(event) {
    if (!state.dragging) return
    panel.style.right = 'auto'
    panel.style.left = `${Math.max(0, event.clientX - state.dragOffsetX)}px`
    panel.style.top = `${Math.max(0, event.clientY - state.dragOffsetY)}px`
  }

  function onDragUp() {
    state.dragging = false
  }

  document.body.appendChild(highlightBox)
  document.body.appendChild(panel)

  window.addEventListener('mousemove', onMouseMove, true)
  window.addEventListener('mousedown', onMouseDownCapture, true)
  window.addEventListener('mouseup', onSuppressClickCapture, true)
  window.addEventListener('click', onSuppressClickCapture, true)
  window.addEventListener('keydown', onKeyDown, true)
  window.addEventListener('mousemove', onDragMove)
  window.addEventListener('mouseup', onDragUp)

  function cleanup() {
    window.removeEventListener('mousemove', onMouseMove, true)
    window.removeEventListener('mousedown', onMouseDownCapture, true)
    window.removeEventListener('mouseup', onSuppressClickCapture, true)
    window.removeEventListener('click', onSuppressClickCapture, true)
    window.removeEventListener('keydown', onKeyDown, true)
    window.removeEventListener('mousemove', onDragMove)
    window.removeEventListener('mouseup', onDragUp)
    panel.remove?.()
    highlightBox.remove?.()
    delete window.__HSBC_DOM_PICKER_CLEANUP__
  }

  window.__HSBC_DOM_PICKER_CLEANUP__ = cleanup
})()
