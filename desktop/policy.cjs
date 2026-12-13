function isLocalPage(value) {
  try {
    const url = new URL(value)
    return url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname) && url.port === '5173'
  } catch { return false }
}

function isExternalUrl(value) {
  try { return new URL(value).protocol === 'https:' } catch { return false }
}

module.exports = { isLocalPage, isExternalUrl }
