import React, { useState } from 'react'

// 品牌图标：评分来源与音乐刮削源。
// 统一走 CDN，加载失败时由调用方给文字回退（不显示破图）。
export const BRAND_ICONS = {
  netease: 'https://cdn.simpleicons.org/neteasecloudmusic/D43C33',
  imdb: 'https://cdn.jsdelivr.net/gh/selfhst/icons/webp/imdb.webp',
  rt: 'https://cdn.jsdelivr.net/gh/selfhst/icons/webp/rotten-tomatoes.webp',
  tmdb: 'https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/webp/tmdb.webp',
}

export function BrandIcon({ name, alt = '', className = '', fallback = null }) {
  const [failed, setFailed] = useState(false)
  const src = BRAND_ICONS[name]
  if (!src || failed) return fallback
  return (
    <img
      className={`brand-icon${className ? ` ${className}` : ''}`}
      src={src}
      alt={alt}
      loading="lazy"
      decoding="async"
      referrerPolicy="no-referrer"
      onError={() => setFailed(true)}
    />
  )
}

// 带图标的刮削源下拉：图标绝对定位在 select 左侧，原生下拉行为不变。
export function SourceSelect({ value, onChange, children, className = '', ...rest }) {
  const hasIcon = Boolean(BRAND_ICONS[value])
  return (
    <span className={`source-select${hasIcon ? ' has-icon' : ''}${className ? ` ${className}` : ''}`}>
      <BrandIcon name={value} alt="" />
      <select value={value} onChange={onChange} {...rest}>{children}</select>
    </span>
  )
}
