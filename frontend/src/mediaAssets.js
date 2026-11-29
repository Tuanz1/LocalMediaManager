// 影视图片（海报 / 季海报 / 剧照 / 艺术图）缓存版本号。
// 刮削或重命名后调用 bumpMediaAssets()，所有图片 URL 会带上新的 ?v=，
// 浏览器因此重新拉取，不必等页面切换或整页刷新。
let version = 0

export function bumpMediaAssets() {
  version += 1
  return version
}

export function assetUrl(url) {
  if (!url) return url
  if (version <= 0) return url
  return `${url}${url.includes('?') ? '&' : '?'}v=${version}`
}

// TMDB 直链图改走后端代理：客户端直连 image.tmdb.org 失败会弹
// 「资源加载失败」系统提示；走 /api/image-proxy 失败只触发 img onError，
// 前端静默隐藏，不再打扰用户。
export function tmdbProxy(url) {
  if (!url || !String(url).includes('image.tmdb.org')) return url
  return `/api/image-proxy?url=${encodeURIComponent(url)}`
}
