const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

async function ensureService({ probe, start, owned, delay = wait, attempts = 60 }) {
  if (await probe()) return
  const child = start()
  owned.push(child)
  for (let i = 0; i < attempts; i++) {
    if (await probe()) return
    if (child.exitCode !== null || child.startError) throw new Error(`服务启动失败：${child.startError?.message || child.exitCode}`)
    await delay(500)
  }
  throw new Error('服务未就绪，请检查端口或依赖')
}

async function stopOwned(owned) {
  // 只关闭本次启动的进程，已有服务可能仍供网页入口使用。
  for (const child of owned.splice(0).reverse()) {
    try { if (child.exitCode === null && !child.killed) child.kill() } catch { /* 继续清理其他进程。 */ }
  }
}

module.exports = { ensureService, stopOwned }
