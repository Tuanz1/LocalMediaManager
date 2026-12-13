import React, { useState } from 'react'

// 品牌图标：评分来源与音乐刮削源。
// 全部内置到 public/icons，不依赖外部 CDN；加载异常时由调用方给文字回退（不显示破图）。
const ICON_BASE = `${import.meta.env.BASE_URL}icons/`

export const BRAND_ICONS = {
  netease: `${ICON_BASE}netease.svg`,
  imdb: `${ICON_BASE}imdb.webp`,
  rt: `${ICON_BASE}rotten-tomatoes.webp`,
  tmdb: `${ICON_BASE}tmdb.webp`,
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
