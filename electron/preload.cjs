// 安全桥接：只暴露极小的只读信息给渲染进程。
const { contextBridge } = require('electron')

contextBridge.exposeInMainWorld('embyNative', {
  isElectron: true,
  platform: process.platform,
})
