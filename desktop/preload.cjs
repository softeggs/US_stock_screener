const { contextBridge, ipcRenderer } = require('electron')

// 只暴露固定的银行入口，不向网页开放系统命令或任意地址。
contextBridge.exposeInMainWorld('screenerDesktop', {
  openHsbc: () => ipcRenderer.invoke('open-hsbc'),
})
