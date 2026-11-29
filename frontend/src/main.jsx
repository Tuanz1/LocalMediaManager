import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import './styles.css'

// Electron 壳下给根节点打标：CSS 据此启用原生标题栏拖拽区、红绿灯避让
if (window.embyNative?.isElectron) {
  document.documentElement.classList.add('electron')
}

// 防止模块脚本与兼容降级脚本重复执行造成双实例挂载
if (!window.__EMM_MOUNTED__) {
  window.__EMM_MOUNTED__ = true
  createRoot(document.getElementById('root')).render(<App />)
}
