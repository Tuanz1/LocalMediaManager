import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import './styles.css'

// 防止模块脚本与兼容降级脚本重复执行造成双实例挂载
if (!window.__EMM_MOUNTED__) {
  window.__EMM_MOUNTED__ = true
  createRoot(document.getElementById('root')).render(<App />)
}
