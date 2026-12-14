(() => {
  let reported = ''
  let timer = null
  const check = () => {
    timer = null
    const link = [...document.querySelectorAll('a[href^="https://investments4.personal-banking.hsbc.com.hk/stb/"]')].find(item => item.getClientRects().length)
    const logout = [...document.querySelectorAll('button')].find(button => /^(登出|log off)$/i.test(button.innerText.trim()) && button.getClientRects().length)
    const dashboard = typeof location !== 'undefined' && /^\/zh-hk\/online\/dashboard\/?$/.test(location.pathname)
    if (!logout || (!link && !dashboard)) { reported = ''; return }
    const evidence = link ? 'trading_link' : 'dashboard'
    if (reported === evidence) return
    reported = evidence
    // 已登录主页可以立即回传，只有看到交易入口才启动已有的交易平台准备流程。
    void chrome.runtime.sendMessage({ type: 'DASHBOARD_CONNECTED', hasTradingLink: Boolean(link) })
      .catch(() => { if (reported === evidence) reported = '' })
  }
  new MutationObserver(() => { if (!timer) timer = setTimeout(check, 300) }).observe(document.documentElement, { subtree: true, childList: true })
  check()
})()
