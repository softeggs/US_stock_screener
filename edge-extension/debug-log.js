(() => {
  const events = new Set(['monitor_started', 'keepalive_detected', 'keepalive_clicked', 'keepalive_closed', 'keepalive_cancelled', 'keepalive_changed', 'keepalive_click_failed', 'background_started', 'background_stopped', 'background_check_ok', 'background_check_failed'])
  for (const event of ['keepalive_started', 'keepalive_stopped', 'keepalive_expired']) events.add(event)
  for (const mode of ['auto', 'manual']) for (const kind of ['holdings', 'orders']) for (const result of ['start', 'ok', 'incomplete', 'failed']) events.add(`${mode}_${kind}_${result}`)
  function create(storage, limit = 200) {
    let queue = Promise.resolve()
    const enqueue = operation => {
      const result = queue.then(operation)
      queue = result.catch(() => {})
      return result
    }
    return {
      add(event, data = {}) {
        if (!events.has(event)) return Promise.reject(new Error('未知日志事件'))
        const entry = { time: Date.now(), event }
        if (data.dashboard === true) entry.dashboard = true
        if (event === 'keepalive_detected' && Number.isInteger(data.delayMs) && data.delayMs >= 0 && data.delayMs < 20000) entry.delayMs = data.delayMs
        // 串行化读取和写入，防止多个标签页的日志互相覆盖。
        return enqueue(async () => {
          const { debugLogs = [] } = await storage.get(['debugLogs'])
          await storage.set({ debugLogs: [...(Array.isArray(debugLogs) ? debugLogs : []), entry].slice(-limit) })
        })
      },
      clear() { return enqueue(() => storage.set({ debugLogs: [] })) },
    }
  }
  globalThis.HsbcDebugLog = { create }
})()
