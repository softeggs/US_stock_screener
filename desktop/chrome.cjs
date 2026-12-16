const { execFile, spawn } = require('node:child_process')
const { existsSync } = require('node:fs')
const path = require('node:path')

function registryChrome(key) {
  return new Promise(resolve => {
    execFile('reg.exe', ['query', key, '/ve'], { windowsHide: true }, (error, output) => {
      if (error) return resolve(null)
      resolve(output.match(/REG_(?:EXPAND_)?SZ\s+(.+?chrome\.exe)\s*$/im)?.[1]?.trim() || null)
    })
  })
}

async function findChrome({ readRegistry = registryChrome, fileExists = existsSync, env = process.env } = {}) {
  const keys = ['HKCU\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\chrome.exe', 'HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\chrome.exe']
  for (const key of keys) {
    const executable = await readRegistry(key)
    if (executable && fileExists(executable)) return executable
  }
  for (const root of [env.LOCALAPPDATA, env.ProgramFiles, env['ProgramFiles(x86)']]) {
    if (!root) continue
    const executable = path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe')
    if (fileExists(executable)) return executable
  }
  throw new Error('未找到 Google Chrome，请先安装 Chrome。')
}

async function openHsbcInChrome({ find = findChrome, launch = spawn, platform = process.platform } = {}) {
  const url = 'https://www.hsbc.com.hk/zh-hk/online/dashboard/'
  const executable = platform === 'darwin' ? '/usr/bin/open' : await find()
  const args = platform === 'darwin' ? ['-a', 'Google Chrome', url] : [url]
  // 使用常规 Chrome 配置，让用户继续使用其浏览器资料及已安装的扩展。
  const child = launch(executable, args, { detached: true, stdio: 'ignore', windowsHide: true })
  if (platform === 'darwin') {
    await new Promise((resolve, reject) => {
      child.once('error', reject)
      child.once('exit', code => code === 0 ? resolve() : reject(new Error('未能在 Google Chrome 中打开汇丰')))
    })
    return
  }
  await new Promise((resolve, reject) => { child.once('spawn', resolve); child.once('error', reject) })
  child.unref()
}

module.exports = { findChrome, openHsbcInChrome }
