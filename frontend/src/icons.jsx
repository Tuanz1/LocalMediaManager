import React from 'react'

// 线性图标集（stroke 24x24，Lucide 风格）：统一 1.6 描边，继承 currentColor。
const PATHS = {
  home: 'M3 10.5 12 3l9 7.5M5.5 9.5V20h13V9.5',
  music: 'M9 18V6l10-2v12M9 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Zm10-2a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Z',
  film: 'M3 4h18v16H3zM3 9h18M3 15h18M8 4v16M16 4v16',
  tv: 'M3 6h18v12H3zM8 21h8M12 18v3M7 3l2 3M17 3l-2 3',
  inbox: 'M3 13h5l2 3h4l2-3h5M3 13 5.5 5h13L21 13v6H3z',
  activity: 'M3 12h4l2.5-6 4 12 2.5-6h5',
  settings: 'M12 15.2a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4Zm8-3.2a8 8 0 0 0-.2-1.6l2-1.6-2-3.4-2.4 1a8 8 0 0 0-2.8-1.6L14.2 2h-4l-.4 2.8a8 8 0 0 0-2.8 1.6l-2.4-1-2 3.4 2 1.6a8 8 0 0 0 0 3.2l-2 1.6 2 3.4 2.4-1a8 8 0 0 0 2.8 1.6l.4 2.8h4l.4-2.8a8 8 0 0 0 2.8-1.6l2.4 1 2-3.4-2-1.6c.1-.5.2-1 .2-1.6Z',
  search: 'M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Zm10 2-4.3-4.3',
  plus: 'M12 5v14M5 12h14',
  refresh: 'M21 12a9 9 0 1 1-2.6-6.4M21 4v5h-5',
  chevron: 'M9 6l6 6-6 6',
  down: 'M6 9l6 6 6-6',
  check: 'M4 12.5l5 5L20 6.5',
  edit: 'M4 20h4L19 9l-4-4L4 16v4ZM14 5l4 4',
  x: 'M6 6l12 12M18 6 6 18',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5',
  database: 'M12 7c4.4 0 8-1.1 8-2.5S16.4 2 12 2 4 3.1 4 4.5 7.6 7 12 7Zm8-2.5v15c0 1.4-3.6 2.5-8 2.5S4 20.9 4 19.5v-15',
  drive: 'M3 13h18M6 13l2.5-8h7L18 13v7H6zM8 17h.01M12 17h.01',
  sparkles: 'M12 3l1.8 4.7L18.5 9l-4.7 1.8L12 15.5l-1.8-4.7L5.5 9l4.7-1.3L12 3ZM18 15l.9 2.1 2.1.9-2.1.9L18 21l-.9-2.1-2.1-.9 2.1-.9L18 15Z',
  layers: 'M12 3 3 8l9 5 9-5-9-5ZM3 13l9 5 9-5M3 17.5l9 5 9-5',
  clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0-14v5l3.5 2',
  folder: 'M3 6h6l2 2.5h10V19H3z',
  globe: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM3.5 9h17M3.5 15h17M12 3c2.5 3 2.5 15 0 18M12 3c-2.5 3-2.5 15 0 18',
  alert: 'M12 3 2.5 20h19L12 3Zm0 6v5m0 3h.01',
  play: 'M8 5.5v13l11-6.5-11-6.5Z',
  grid: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  list: 'M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01',
  scissors: 'M6 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Zm0 9a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Zm12-11-9.5 9M18 4l-9.5 9M20 12.5a2.5 2.5 0 1 1 0 5 2.5 2.5 0 0 1 0-5Z',
  panel: 'M3 4h18v16H3zM9 4v16',
  lock: 'M7 11V7a5 5 0 0 1 10 0v4M5 11h14v10H5z',
  unlock: 'M7 11V7a5 5 0 0 1 9.6-2.5M5 11h14v10H5z',
}

export function Icon({ name, size = 16, stroke = 1.6, className = '' }) {
  const path = PATHS[name] || PATHS.folder
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth={stroke} strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true">
      <path d={path} />
    </svg>
  )
}

export default Icon
