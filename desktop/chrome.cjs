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

async function openHsbcInChrome({ find = findChrome, launch = spawn } = {}) {
  const executable = await find()
  // 使用常规 Chrome 配置，让用户继续使用其浏览器资料及已安装的扩展。
  const child = launch(executable, ['https://www.hsbc.com.hk/zh-hk/online/dashboard/'], { detached: true, stdio: 'ignore', windowsHide: true })
  await new Promise((resolve, reject) => { child.once('spawn', resolve); child.once('error', reject) })
  child.unref()
}

module.exports = { findChrome, openHsbcInChrome }
