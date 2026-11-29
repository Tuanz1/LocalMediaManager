// 轻量全局通知：统一在右下角堆叠显示，几秒后自动消失。
// 任意组件（含弹窗内部）都可以调用 notify，不需要逐层传 prop。
const listeners = new Set()

// 默认停留时间：足够看清一句话，又不至于挡着后续操作
export const NOTIFY_MS = 4200

export function notify(text, ms = NOTIFY_MS) {
  if (!text) return
  listeners.forEach((fn) => fn(String(text), ms))
}

export function notifyClear() {
  listeners.forEach((fn) => fn('', 0))
}

export function subscribeNotify(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
