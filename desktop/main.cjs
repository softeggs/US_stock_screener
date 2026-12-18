const { app, BrowserWindow, Menu, Tray, dialog, ipcMain, nativeImage, shell } = require('electron')
const { spawn } = require('node:child_process')
const path = require('node:path')
const fs = require('node:fs')
const { ensureService, stopOwned } = require('./services.cjs')
const { isLocalPage, isExternalUrl } = require('./policy.cjs')
const { openHsbcInChrome } = require('./chrome.cjs')

const root = path.resolve(__dirname, '..')
const backend = path.join(root, 'backend')
const frontend = path.join(root, 'frontend')
const python = process.platform === 'win32'
  ? path.join(backend, '.venv', 'Scripts', 'python.exe')
  : path.join(backend, '.venv', 'bin', 'python')
const vite = path.join(frontend, 'node_modules', 'vite', 'bin', 'vite.js')
// 与前端共用图标文件，避免窗口和托盘使用不同版本。
const icon = path.join(frontend, 'public', 'app-logo.png')
const owned = []
let mainWindow
let tray
let quitting = false

async function probe(url, validate) {
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(1500) })
    return response.ok && validate(await response.text())
  } catch { return false }
}

function startChild(command, args, options) {
  const child = spawn(command, args, { ...options, windowsHide: true, stdio: 'ignore' })
  child.on('error', error => { child.startError = error })
  return child
}

async function startServices() {
  await ensureService({ owned, probe: () => probe('http://127.0.0.1:8000/api/health', text => {
    try { return JSON.parse(text).status === 'ok' } catch { return false }
  }), start: () => {
    if (!fs.existsSync(python)) throw new Error('缺少 Python 虚拟环境，请先按 README 完成安装')
    return startChild(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'], { cwd: backend })
  } })
  await ensureService({ owned, probe: async () => {
    const [page, api] = await Promise.all([
      probe('http://127.0.0.1:5173/', text => text.includes('id="root"') && text.includes('/src/main.tsx')),
      probe('http://127.0.0.1:5173/api/health', text => { try { return JSON.parse(text).status === 'ok' } catch { return false } }),
    ])
    return page && api
  }, start: () => {
    if (!fs.existsSync(vite)) throw new Error('缺少前端依赖，请先按 README 完成安装')
    return startChild(process.execPath, [vite, '--host', '127.0.0.1'], { cwd: frontend, env: { ...process.env, ELECTRON_RUN_AS_NODE: '1' } })
  } })
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440, height: 900, minWidth: 900, minHeight: 650,
    title: '美股看盘', icon, show: false, backgroundColor: '#18181a',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), nodeIntegration: false, contextIsolation: true, sandbox: true },
  })
  mainWindow.once('ready-to-show', () => mainWindow.show())
  mainWindow.on('close', event => { if (!quitting) { event.preventDefault(); mainWindow.hide() } })
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isExternalUrl(url)) void shell.openExternal(url)
    return { action: 'deny' }
  })
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isLocalPage(url)) { event.preventDefault(); if (isExternalUrl(url)) void shell.openExternal(url) }
  })
  void mainWindow.loadURL('http://127.0.0.1:5173/')
}

function createTrayIcon() {
  const source = nativeImage.createFromPath(icon)
  if (process.platform !== 'darwin' || source.isEmpty()) return source
  // macOS 顶部状态栏不会自动缩放高分辨率原图，显式构造 18pt (1x/2x) 图标兼顾尺寸与 Retina 清晰度。
  const trayIcon = nativeImage.createEmpty()
  trayIcon.addRepresentation({
    scaleFactor: 1,
    width: 18,
    height: 18,
    buffer: source.resize({ width: 18, height: 18, quality: 'best' }).toPNG(),
  })
  trayIcon.addRepresentation({
    scaleFactor: 2,
    width: 36,
    height: 36,
    buffer: source.resize({ width: 36, height: 36, quality: 'best' }).toPNG(),
  })
  return trayIcon
}

function createTray() {
  tray = new Tray(createTrayIcon())
  tray.setToolTip('美股看盘')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: '打开看盘工具', click: () => { mainWindow.show(); mainWindow.focus() } },
    { type: 'separator' },
    { label: '退出', click: () => app.quit() },
  ]))
  tray.on('double-click', () => { mainWindow.show(); mainWindow.focus() })
}

ipcMain.handle('open-hsbc', async event => {
  if (event.sender !== mainWindow?.webContents || !isLocalPage(event.senderFrame.url)) throw new Error('无权打开银行页面')
  await openHsbcInChrome()
})

if (!app.requestSingleInstanceLock()) app.quit()
else {
  app.on('second-instance', () => { if (mainWindow) { mainWindow.show(); mainWindow.focus() } })
  app.on('activate', () => { if (mainWindow && !quitting) { mainWindow.show(); mainWindow.focus() } })
  app.on('before-quit', event => {
    if (quitting) return
    event.preventDefault()
    quitting = true
    void stopOwned(owned).finally(() => app.quit())
  })
  app.whenReady().then(async () => {
    try { await startServices(); createWindow(); createTray() }
    catch (error) { dialog.showErrorBox('看盘工具启动失败', String(error?.message || error)); app.quit() }
  })
}
