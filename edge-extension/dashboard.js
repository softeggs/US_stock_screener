(() => {
  let reported = false
  let timer = null
  const check = () => {
    timer = null
    const link = [...document.querySelectorAll('a[href^="https://investments4.personal-banking.hsbc.com.hk/stb/"]')].find(item => item.getClientRects().length)
    const logout = [...document.querySelectorAll('button')].find(button => /^(登出|log off)$/i.test(button.innerText.trim()) && button.getClientRects().length)
    if (!reported && link?.getClientRects().length && logout) {
      reported = true
      chrome.runtime.sendMessage({ type: 'DASHBOARD_CONNECTED' }).catch(() => { reported = false })
    }
  }
  new MutationObserver(() => { if (!timer) timer = setTimeout(check, 300) }).observe(document.documentElement, { subtree: true, childList: true })
  check()
})()
