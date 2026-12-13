import React, { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, deleteConfirm } from './api'
import {
  FIELD_LABELS, Modal, TaskPanel, BatchModal, ScrapeModal, OrganizeModal,
  SettingsModal, DeleteModal, DuplicateModal, MarkScrapedModal, VideoScrapeModal,
  TvCompareModal, VideoBatchModal, TvNodeDetail, formatRating, applyTheme,
  VideoNamingModal, NamingNotice, VideoDuplicateModal, EpisodeAuditModal, IngestModal,
} from './components'
import { Player, PlaylistModal } from './player'
import { notify, notifyClear, subscribeNotify } from './notify'
import { assetUrl, bumpMediaAssets } from './mediaAssets'
import { BrandIcon } from './brandIcons'
import Icon from './icons'
import IngestV2 from './IngestV2'

// 影视详情可编辑字段：改动后才会出现「保存修改」按钮
const VIDEO_EDIT_KEYS = [
  'title', 'original_title', 'year', 'release_date', 'overview', 'tagline', 'rating',
  'genres', 'countries', 'languages', 'studios', 'networks', 'status', 'runtime',
  'certification',
]
// 只展示真正可写的字段；只读 ID / 系列 / 剧集组不再伪装成输入框占位置。
const VIDEO_EDIT_LABELS = {
  title: '标题', original_title: '原题目', year: '年份', release_date: '首播日期',
  tagline: '副标题', rating: '评分', genres: '类型', countries: '国家/地区',
  languages: '语言', studios: '工作室', networks: '播出网络', status: '状态',
  runtime: '片长(分)', certification: '分级', overview: '简介',
}
// 这些字段仍由刮削写入/展示，但不再出现在手工编辑区：
// 电影隐藏工作室、播出网络、状态、片长；节目隐藏工作室、片长。
const HIDDEN_EDIT_KEYS = {
  movie: new Set(['studios', 'networks', 'status', 'runtime']),
  tv: new Set(['studios', 'runtime']),
}
const editableVideoKeys = (tab) =>
  VIDEO_EDIT_KEYS.filter((k) => k !== 'overview' && !(HIDDEN_EDIT_KEYS[tab] || new Set()).has(k))

function CreditTable({ groups }) {
  const roleName = (r) => ({ director: '导演', writer: '编剧', producer: '制片', cast: '演员' }[r] || r || '-')
  const visible = (groups || []).filter((g) => g.rows?.length)
  if (!visible.length) return null
  return (
    <table className="tmm-table detail-cast-table">
      <thead><tr><th>姓名</th><th>角色 / 职务</th></tr></thead>
      <tbody>
        {visible.map((g) => (
          <Fragment key={g.title}>
            <tr className="credit-group"><td colSpan="2">{g.title}</td></tr>
            {g.rows.map((c, i) => (
              <tr key={c.id || i}>
                {/* 制片与演员的姓名加粗，导演/编剧保持常规，形成主次层级 */}
                <td className={['producer', 'cast'].includes(c.role_type) ? 'credit-name-strong' : ''}>
                  {c.person_name || c.name}
                </td>
                <td>{c.role_type === 'cast' ? (c.character_name || c.character || roleName(c.role_type)) : roleName(c.role_type)}</td>
              </tr>
            ))}
          </Fragment>
        ))}
      </tbody>
    </table>
  )
}

// 单个视频文件的技术详情卡：路径 / 视频 / 音频 / 字幕 分组展示。
// 字段来自已扫描的 movie_files；未探测到的项显示「-」，不编造数据。
function FileDetailCard({ f, episodeLabel = '', onOpenPath }) {
  const name = f.rel_path?.split('/').pop() || fileKind(f.rel_path)
  const res = String(f.resolution || '')
  const wh = res.match(/(\d{3,4})\s*[x×]\s*(\d{3,4})/)
  const sizeWh = wh ? `${wh[1]}x${wh[2]}` : (res || '-')
  const ratio = wh ? `${(wh[1] / wh[2]).toFixed(2)}:1` : ''
  const added = f.mtime ? new Date(f.mtime * 1000).toLocaleString('zh-CN', { hour12: false }) : '-'
  const hdr = [f.hdr].filter(Boolean).join(' · ') || '-'
  const subs = Array.isArray(f.subtitles) ? f.subtitles : []
  const streamInfo = f.stream_info || {}
  const rawAudio = Array.isArray(streamInfo.audio) ? streamInfo.audio : []
  // ffprobe 偶尔把同一音轨上报两次；字段完全相同才视为重复，不同语言/标题的独立轨保留
  const audioTracks = rawAudio.filter((a, i) => {
    const sig = [a.codec, a.channels, a.bitrate, a.language, a.title].join('|')
    return rawAudio.findIndex((b) => [b.codec, b.channels, b.bitrate, b.language, b.title].join('|') === sig) === i
  })
  const embeddedSubs = Array.isArray(streamInfo.subtitle) ? streamInfo.subtitle : []
  const subCount = Number(f.stream_subtitle_count || 0)
  const bitDepth = Number(f.bit_depth || 0)
  return (
    <div className="file-detail-card">
      <div className="file-detail-title">{episodeLabel || name}</div>
      <div className="file-detail-grid">
        <span className="fd-k">路径</span>
        {onOpenPath && (f.path || f.rel_path) ? (
          <button type="button" className="fd-v fd-path fd-path-link" title="打开所在文件夹"
            onClick={(e) => { e.stopPropagation(); onOpenPath(f.path || f.rel_path) }}>
            {f.rel_path || f.path}
          </button>
        ) : (
          <span className="fd-v fd-path">{f.rel_path || f.path || '-'}</span>
        )}
        <span className="fd-k">添加日期</span><span className="fd-v">{added}</span>
        <span className="fd-k">原文件名</span><span className="fd-v">{name}</span>
      </div>
      <div className="file-detail-section">视频</div>
      <div className="file-detail-grid fd-two">
        <span className="fd-k">来源</span><span className="fd-v">{f.source_tag || '-'}</span>
        <span className="fd-k">时长</span><span className="fd-v">{duration(f.duration)}</span>
        <span className="fd-k">视频编码</span><span className="fd-v">{f.codec || '-'}</span>
        <span className="fd-k">位深</span><span className="fd-v">{bitDepth ? `${bitDepth} bit` : '-'}</span>
        <span className="fd-k">帧率</span><span className="fd-v">{f.frame_rate ? `${f.frame_rate} fps` : '-'}</span>
        <span className="fd-k">分辨率</span><span className="fd-v">{sizeWh}{ratio ? ` (${ratio})` : ''}</span>
        <span className="fd-k">视频比特率</span><span className="fd-v">{bitrateText(f.bitrate)}</span>
        <span className="fd-k">HDR 格式</span><span className="fd-v">{hdr}</span>
        <span className="fd-k">文件大小</span><span className="fd-v">{fileSize(f.size)}</span>
      </div>
      <table className="fd-table"><thead><tr><th>音频</th><th>编码</th><th>声道</th><th>比特率</th><th>语言</th></tr></thead>
        <tbody>
          {audioTracks.length > 0 ? audioTracks.map((a, i) => (
            <tr key={`a${i}`}>
              <td title={a.title || ''}>{audioTracks.length > 1 ? `内置 ${i + 1}` : '内置'}</td>
              <td title={a.title || ''}>{a.codec || '-'}</td>
              <td>{a.channels ? `${a.channels}ch` : '-'}</td>
              <td>{bitrateText(a.bitrate)}</td>
              <td title={a.title || ''}>{a.language || '未知'}</td>
            </tr>
          )) : (
            <tr>
              <td>内置</td><td>{f.audio_codec || '-'}</td>
              <td>{f.audio_channels ? `${f.audio_channels}ch` : '-'}</td>
              <td>-</td><td>未知</td>
            </tr>
          )}
        </tbody>
      </table>
      <table className="fd-table"><thead><tr><th>字幕</th><th>语言</th><th>格式</th><th>名称</th></tr></thead>
        <tbody>
          {embeddedSubs.length || subCount || subs.length ? (
            <>
              {embeddedSubs.length > 0 ? embeddedSubs.map((s, i) => (
                <tr key={`s${i}`}>
                  <td>{embeddedSubs.length > 1 ? `内置 ${i + 1}` : '内置'}</td>
                  <td>{s.language || '未知'}</td>
                  <td>{s.codec || '-'}</td>
                  <td className="fd-sub-file" title={s.title || ''}>{s.title || '-'}</td>
                </tr>
              )) : subCount > 0 && (
                <tr>
                  <td>内置</td><td>{`${subCount} 轨`}</td><td>-</td><td>-</td>
                </tr>
              )}
              {subs.map((s, i) => (
                <tr key={`x${i}`}>
                  <td>本地外挂</td><td>{s.language || '未知'}</td>
                  <td>{String(s.format || '').toUpperCase() || '-'}</td>
                  <td className="fd-sub-file" title={s.file}>{s.file}</td>
                </tr>
              ))}
            </>
          ) : (
            <tr>
              <td>无</td>
              <td>-</td>
              <td>-</td><td>-</td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

// 系列电影海报墙：卡片网格 + 点击海报打开系列详情弹层。
// 海报缺失时用图标占位，加载中显示同尺寸骨架，避免整块布局跳动。
function SeriesWall({ data, loading, error, onRetry, onOpenMovie }) {
  const [activeId, setActiveId] = useState(null)
  const items = data?.items || []
  const active = items.find((f) => f.id === activeId) || null
  const tmdbId = String(active?.tmdb_collection_id || '').trim()
  const openMovie = (id) => {
    setActiveId(null)
    onOpenMovie(id)
  }
  return (
    <div className="series-wall">
      <div className="series-wall-head">
        <div className="series-wall-title">
          <strong>系列电影</strong>
          <span className="muted small">{data ? `共 ${data.total} 个系列` : '加载中…'}</span>
        </div>
        <button type="button" className="btn subtle small-btn" onClick={onRetry} disabled={loading}>
          {loading ? '刷新中…' : '刷新'}
        </button>
      </div>
      {error ? (
        <div className="state-block error-state">
          <span>系列电影加载失败：{error}</span>
          <button type="button" className="btn subtle small-btn" onClick={onRetry}>重新加载</button>
        </div>
      ) : loading && !data ? (
        <div className="series-grid" aria-busy="true">
          {Array.from({ length: 12 }, (_, i) => (
            <div className="series-card series-skeleton" key={`sk-${i}`}>
              <span className="skeleton series-sk-poster" />
              <span className="series-card-body">
                <span className="skeleton sk-title" />
                <span className="skeleton sk-year" />
              </span>
            </div>
          ))}
        </div>
      ) : !items.length ? (
        <div className="state-block empty-state">
          <strong>还没有系列电影</strong>
          <span>刮削带系列信息的电影后会自动归类到这里。</span>
          <button type="button" className="btn subtle small-btn" onClick={onRetry}>重新加载</button>
        </div>
      ) : (
        <div className="series-grid">
          {items.map((f) => (
            <button type="button" key={f.id}
              className={`series-card${active?.id === f.id ? ' active' : ''}`}
              onClick={() => setActiveId(f.id)}
              title={`${f.name} · ${f.movie_count} 部`}>
              <span className="series-poster">
                {f.poster_url ? (
                  <img src={assetUrl(f.poster_url)} alt="" loading="lazy"
                    onError={(e) => { e.currentTarget.style.display = 'none' }} />
                ) : (
                  <span className="series-poster-empty" aria-hidden="true"><Icon name="film" size={24} /></span>
                )}
              </span>
              <span className="series-card-body">
                <strong>{f.name}</strong>
                <small>{f.movie_count} 部{f.years ? ` · ${f.years}` : ''}</small>
              </span>
            </button>
          ))}
        </div>
      )}
      {active && (
        <Modal title={active.name} onClose={() => setActiveId(null)} wide className="series-modal">
          <div className="series-detail">
            <div className="series-detail-poster">
              {active.poster_url ? (
                <img src={assetUrl(active.poster_url)} alt="" loading="lazy"
                  onError={(e) => { e.currentTarget.style.display = 'none' }} />
              ) : (
                <span className="series-poster-empty" aria-hidden="true"><Icon name="film" size={30} /></span>
              )}
            </div>
            <div className="series-detail-info">
              <strong>{active.name}</strong>
              {!!active.original_name && (
                <span className="series-detail-original">{active.original_name}</span>
              )}
              <div className="series-detail-facts">
                <span>{active.movie_count} 部影片</span>
                {!!active.years && <span>{active.years} 年</span>}
                <span>TMDB 合集 {tmdbId || '未关联'}</span>
              </div>
              {!!tmdbId && (
                <a className="btn subtle small-btn series-detail-link"
                  href={`https://www.themoviedb.org/collection/${encodeURIComponent(tmdbId)}`}
                  target="_blank" rel="noreferrer">
                  <Icon name="globe" size={12} />在 TMDB 查看合集
                </a>
              )}
            </div>
          </div>
          <div className="series-detail-members-title">
            <strong>系列电影</strong>
            <span className="muted small">{active.movie_count} 部</span>
          </div>
          <div className="series-members series-member-scroll">
            {(active.movies || []).map((m) => (
              <button type="button" className="series-member" key={m.id}
                onClick={() => openMovie(m.id)} title={`查看《${m.title}》详情`}>
                <span className="series-member-poster">
                  {m.poster_url
                    ? <img src={assetUrl(m.poster_url)} alt="" loading="lazy" />
                    : <Icon name="film" size={14} />}
                </span>
                <span className="series-member-body">
                  <strong>{m.title}</strong>
                  <small>{m.year || '年份未知'}</small>
                </span>
              </button>
            ))}
          </div>
        </Modal>
      )}
    </div>
  )
}

// 全库列表默认一次加载全部条目，不再分页；后端 size<=0 即返回全量。
const DEFAULT_PAGE_SIZE = 0
const MEDIA_TAB_KEY = 'emmm_media_tab'
// 左侧栏是否收起为图标，刷新后保持
const RAIL_COLLAPSE_KEY = 'emmm_rail_collapsed'
const MEDIA_TABS = ['music', 'movie', 'tv']

function duration(seconds) {
  if (!seconds) return '-'
  const total = Math.floor(seconds)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const mm = String(m).padStart(2, '0')
  const ss = String(s).padStart(2, '0')
  return h ? `${h}:${mm}:${ss}` : `${m}:${ss}`
}

// 码率：库里存的是 bps，展示按 1e6 折算 Mbps（与播放器/Emby 口径一致）。
const bitrateText = (bps) => {
  const n = Number(bps || 0)
  if (!n) return '-'
  if (n >= 1e6) return `${(n / 1e6).toFixed(2)} Mbps`
  return `${Math.round(n / 1000)} kbps`
}

const MEDIA_LABELS = { music: '音乐', movie: '电影', tv: '节目' }

// 文件类型 / 大小：详情里的视频文件表用
const fileKind = (name = '') => {
  const ext = String(name).split('.').pop()?.toLowerCase() || ''
  if (['mkv', 'mp4', 'mov', 'avi', 'ts', 'm2ts', 'wmv', 'flv', 'webm'].includes(ext)) return '视频'
  if (['srt', 'ass', 'ssa', 'sub', 'vtt', 'sup'].includes(ext)) return '字幕'
  if (ext === 'nfo') return 'NFO'
  if (['jpg', 'jpeg', 'png', 'webp', 'bmp'].includes(ext)) return '图片'
  return ext.toUpperCase() || '其他'
}
const fileSize = (bytes) => {
  const n = Number(bytes || 0)
  if (!n) return '-'
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`
  return `${Math.round(n / 1024)} KB`
}
// 列表能力标签：只保留独立列没有表达的技术亮点（分辨率/格式已各有列，不再重复徽标）
const mediaBadges = (m = {}) => {
  const out = []
  const codec = String(m.codec || '')
  const hdr = String(m.hdr || '')
  const audio = String(m.audio_codec || '')
  const ch = Number(m.audio_channels || 0)
  const fps = Number(m.frame_rate || 0)
  if (/hevc|h\.?265|x265/i.test(codec)) out.push(['H.265', 'codec'])
  else if (/h\.?264|avc|x264/i.test(codec)) out.push(['H.264', 'codec'])
  if (/davinci|dolby.?vision|dv:/i.test(hdr)) out.push(['Dolby Vision', 'hdr'])
  else if (/hdr10\+/i.test(hdr)) out.push(['HDR10+', 'hdr'])
  else if (/hdr/i.test(hdr)) out.push(['HDR10', 'hdr'])
  if (/truehd/i.test(audio)) out.push(['TrueHD', 'audio'])
  if (/atmos/i.test(audio)) out.push(['Atmos', 'audio'])
  else if (/dts.?hd|dts/i.test(audio)) out.push(['DTS', 'audio'])
  else if (/aac/i.test(audio)) out.push(['AAC', 'audio'])
  if (ch >= 6) out.push([`${ch}声道`, 'audio'])
  if (fps >= 50) out.push([`${Math.round(fps)}fps`, 'codec'])
  else if (fps > 0) out.push([`${fps.toFixed(fps % 1 ? 2 : 0)}fps`, 'codec'])
  return out.slice(0, 5)
}
// 分集列表标签：分辨率（4K/1080p）、编码/HDR/音轨沿用影视徽标，再补字幕信息。
const episodeBadges = (ep = {}) => {
  const out = mediaBadges(ep)
  const res = String(ep.resolution || '')
  if (/2160|4k|uhd/i.test(res)) out.unshift(['4K', 'res'])
  else if (/1080/i.test(res)) out.unshift(['1080p', 'res'])
  else if (/720/i.test(res)) out.unshift(['720p', 'res'])
  else if (res) out.unshift([res, 'res'])
  const subs = Number(ep.stream_subtitle_count || 0)
  if (subs > 0) out.push([`内嵌字幕${subs > 1 ? ` ${subs}` : ''}`, 'sub'])
  if (Number(ep.has_subtitle)) out.push(['外挂字幕', 'sub'])
  return out.slice(0, 6)
}

// ---- 音乐条目状态：与影视保持同一套语义 ----
// 绿 = 核心字段齐全、有封面；黄 = 存在短板（缺核心字段 / 无封面）；红 = 元数据不完整
// 注：genre / track 在现有库里大面积为空（流派缺 534/551、音轨缺 327/551），属于源标签缺失，
//     不计入状态判定，否则整张表恒为黄色、状态色失去意义；只在详情里作为提示展示。
const TRACK_CORE_FIELDS = [
  ['title', '标题'], ['artist', '艺术家'], ['album', '专辑'], ['year', '年份'],
]
const trackMissingFields = (t = {}) =>
  TRACK_CORE_FIELDS.filter(([key]) => !String(t[key] || '').trim()).map(([, label]) => label)
const trackStatus = (t = {}) => {
  if (!Number(t.scraped)) return 'red'
  if (trackMissingFields(t).length || !Number(t.has_cover)) return 'yellow'
  return 'green'
}
const trackStatusText = (t = {}) => ({
  green: '元数据与封面齐全',
  yellow: '存在缺失字段或没有封面',
  red: '元数据不完整',
}[trackStatus(t)])
// 列表徽标：只显示格式列之外的辅助信息（格式/封面状态已有独立列与行状态色）
const trackBadges = (t = {}) => {
  const out = []
  const rate = Number(t.sample_rate || 0)
  if (rate >= 88200) out.push([`${(rate / 1000).toFixed(1).replace(/\.0$/, '')}kHz`, 'res'])
  if (Number(t.channels) >= 2) out.push(['立体声', 'audio'])
  return out
}
// 歌词三态徽标：缺=无内嵌歌词，残=有但 <100 字符（判不完整），全=完整
const lyricBadge = (t = {}) => {
  if (!Number(t.has_lyrics)) {
    return <span className="lyric-badge missing" title="未内嵌歌词（.lrc 未随音频写入标签）">缺</span>
  }
  const len = Number(t.lyric_len || 0)
  if (len < 100) {
    return <span className="lyric-badge short" title={`歌词不完整（${len} 字符）`}>残</span>
  }
  return <span className="lyric-badge ok" title={`歌词完整（${len} 字符）`}>全</span>
}

// 第 0 季是 Emby 的 Specials（花絮/特别篇）
const seasonLabel = (n) => (Number(n) === 0 ? '特别篇' : `第 ${n} 季`)
// 兜底展示：文件名去掉扩展名、发布组前缀和纯技术性括号块（分辨率/编码/音轨）
const episodeFileName = (rel) => {
  let name = String(rel || '').split('/').pop().replace(/\.[A-Za-z0-9]{2,4}$/, '')
  name = name.replace(/^\s*\[[^\]]*\]\s*/, '')
  name = name.replace(/\s*\[([^\]]*)\]/g, (m, core) =>
    (/[\u3040-\u30ff\u4e00-\u9fff]/.test(core) ? m : ''))
  name = name.replace(/[._]+/g, ' ').replace(/\s{2,}/g, ' ').trim()
  return name || String(rel || '').split('/').pop()
}

// 评分列前的平台图标：按条目实际使用的刮削平台动态匹配（scrape_provider），
// 未刮削/未知来源回退到 TMDB——影视列表的主评分字段本来就是 TMDB 的 rating。
const RATING_PLATFORMS = {
  tmdb: { icon: 'tmdb', label: 'TMDB', short: 'TM' },
  imdb: { icon: 'imdb', label: 'IMDb', short: 'IMDb' },
  rt: { icon: 'rt', label: '烂番茄', short: 'RT' },
  mc: { icon: '', label: 'Metacritic', short: 'MC' },
}
const ratingPlatform = (item = {}) => {
  const provider = String(item.scrape_provider || '').toLowerCase()
  if (provider === 'imdb') return RATING_PLATFORMS.imdb
  if (['rt', 'rottentomatoes', 'rotten_tomatoes'].includes(provider)) return RATING_PLATFORMS.rt
  if (['mc', 'metacritic'].includes(provider)) return RATING_PLATFORMS.mc
  return RATING_PLATFORMS.tmdb
}
function RatingCell({ item }) {
  const score = formatRating(item.rating)
  // 没有 TMDB 评分时整格留空：评分图标也不该出现。
  if (score === '-') return null
  const platform = ratingPlatform(item)
  return (
    <span className="rating-cell" title={`${platform.label} 评分`}>
      <BrandIcon name={platform.icon} alt={platform.label} className="rating-platform-icon"
        fallback={<span className="rating-platform-text">{platform.short}</span>} />
      {score}
    </span>
  )
}

function App() {
  const [sources, setSources] = useState([])
  const [filters, setFilters] = useState({})
  const [mediaFilters, setMediaFilters] = useState({})
  // 刷新后回到上次浏览的栏目（音乐/电影/节目）。
  const [mediaTab, setMediaTab] = useState(() => {
    try {
      const saved = localStorage.getItem(MEDIA_TAB_KEY)
      return MEDIA_TABS.includes(saved) ? saved : 'music'
    } catch (_) { return 'music' }
  })
  const [settings, setSettings] = useState({})
  // 电影库视图：表格列表 / 系列电影海报墙（海报墙独立取数，不替换列表）
  const [movieView, setMovieView] = useState('list')
  const [franchiseData, setFranchiseData] = useState(null)
  const [franchiseLoading, setFranchiseLoading] = useState(false)
  const [franchiseError, setFranchiseError] = useState('')
  const franchiseReqRef = useRef(0)
  const [libStats, setLibStats] = useState(null)  // 音乐库统计（曲目/艺术家/专辑）
  const [libHealth, setLibHealth] = useState(null)  // 顶部统计卡聚合（按当前栏目）
  const [selection, setSelection] = useState({ source_id: '', artist: '', album: '', genre: '', q: '', status: '', locked: '', lyrics: '' })
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [sort, setSort] = useState('title')
  const [order, setOrder] = useState('asc')
  const [result, setResult] = useState({ items: [], total: 0 })
  // 列表异步状态：未加载 / 加载中 / 出错分开记录，空数组只表示「确实没有条目」。
  const [listLoading, setListLoading] = useState(true)
  const [listError, setListError] = useState('')
  // 列表行状态色：绿=已刮削且命名合规，红=未刮削，黄=缺集/命名不合规。
  // 惰性按批加载，避免一次对上千条目发起命名检查拖慢列表。
  const [rowStatus, setRowStatus] = useState({})
  const rowStatusReqRef = useRef(0)
  // 缺集统计：全库审计快照给基线，本次列表的实时比对负责纠正快照里的过期记录。
  const [auditMissingIds, setAuditMissingIds] = useState([])
  const [liveMissingStatus, setLiveMissingStatus] = useState({})
  const [selectedIds, setSelectedIds] = useState([])
  const [detail, setDetail] = useState(null)
  const [lockError, setLockError] = useState('')  // 加锁失败时后端返回的原因，展示在详情状态行
  // 主导航视图：媒体库 / 下载整理（新整理工作台）
  const [view, setView] = useState('library')
  const [ingestCounts, setIngestCounts] = useState(null)
  const [ingestDirs, setIngestDirs] = useState([])
  const [ingestRefresh, setIngestRefresh] = useState(0)
  const [form, setForm] = useState({})
  const [modal, setModal] = useState('')
  // 设置弹窗的初始页：媒体库的「目录」统计卡直接跳到对应目录管理页
  const [settingsTab, setSettingsTab] = useState('')
  // 从「整理下载目录」进入刮削时记住来路，刮削确认后回到整理清单而不是空白页。
  const [returnToIngest, setReturnToIngest] = useState(false)
  // 离开整理清单前的滚动位置：刮削弹窗关闭后按原位置恢复，不回到列表顶部。
  const ingestScrollRef = useRef(null)
  // 待收尾的「整理条目 → 影视条目」映射；任务成功时把对应条目从待办里移除。
  const ingestScrapeItemRef = useRef(null)
  const [tvCompare, setTvCompare] = useState(null)  // { externalId } — 剧集比较窗口
  // 任务中心：停靠在列表区最下方，全部后台任务并列展示，短任务不再覆盖长任务。
  // 每项 { id, meta, label, done, autoClear, startedAt }；running 优先，完成后数秒自动清除，
  // 完整历史走后端 tasks 表，可在设置的「任务记录」里查看。
  const [tasks, setTasks] = useState([])
  const [taskCenterOpen, setTaskCenterOpen] = useState(true)
  const [namingPrompt, setNamingPrompt] = useState(null)  // 命名检查结果（弹窗）
  const [namingNotice, setNamingNotice] = useState(null)  // 右下角待确认提示（不会自动消失）
  const [toasts, setToasts] = useState([])  // 右下角轻提示（自动消失）
  const [refreshTick, setRefreshTick] = useState(0)  // 任务结束后就地刷新（列表 / 详情 / 图片）
  const [tvNodeVersion, setTvNodeVersion] = useState(0)  // 季/集详情面板重新拉取
  const [queue, setQueue] = useState([])
  const [queueIndex, setQueueIndex] = useState(0)
  const [expandedShows, setExpandedShows] = useState({})
  const [expandedSeasons, setExpandedSeasons] = useState({})
  const [tvTrees, setTvTrees] = useState({})
  const [tvStack, setTvStack] = useState([])  // 季/集详情栈：[]=剧集详情
  const [videoBatchMode, setVideoBatchMode] = useState(false)
  const [organizing, setOrganizing] = useState(false)
  const [videoDetailTab, setVideoDetailTab] = useState('info')  // info|cast|files|art|themes
  const [themes, setThemes] = useState(null)        // { items, source, updated_at }
  const [themesLoading, setThemesLoading] = useState(false)
  const [themesScraping, setThemesScraping] = useState(false)
  const [themesAudioBusy, setThemesAudioBusy] = useState(false)
  const [overviewEditing, setOverviewEditing] = useState(false)  // 简介默认只读文本，点击后切换为输入框

  // 所有操作结果统一走右下角轻提示：几秒后自动消失，不再用挡住界面的居中浮条。
  const toastSeq = useRef(0)
  useEffect(() => subscribeNotify((text, ms) => {
    if (!text) { setToasts([]); return }
    const id = ++toastSeq.current
    // 同样的文案只保留一条，避免连点重复堆叠
    setToasts((list) => [...list.filter((t) => t.text !== text), { id, text }].slice(-4))
    setTimeout(() => setToasts((list) => list.filter((t) => t.id !== id)), ms || 4200)
  }), [])
  const dismissToast = (id) => setToasts((list) => list.filter((t) => t.id !== id))
  const setToast = (text, ms) => (text ? notify(text, ms) : notifyClear())

  const playQueue = (tracks, start = 0) => {
    if (!tracks?.length) return
    setQueue(tracks); setQueueIndex(start)
  }

  const loadBase = async () => {
    const [s, f, cfg, mFilterMovie, mFilterTv, st, ingestCfg, health] = await Promise.all([
      api.sources(), api.filters(), api.settings(),
      api.mediaFilters('movie').catch(() => ({})), api.mediaFilters('tv').catch(() => ({})),
      api.stats().catch(() => null), api.ingestConfig().catch(() => ({ dirs: [] })),
      api.libraryHealth(mediaTab).catch(() => null),
    ])
    setSources(s); setFilters(f); setSettings(cfg); setLibStats(st)
    setMediaFilters({ movie: mFilterMovie, tv: mFilterTv })
    setIngestDirs(ingestCfg?.dirs || [])
    setLibHealth(health)
  }
  const listReqRef = useRef(0)
  const loadTracks = async () => {
    const reqId = ++listReqRef.current
    setListLoading(true); setListError('')
    const params = Object.fromEntries(Object.entries(selection).filter(([, v]) => v))
    // size=0 让后端一次返回全量，不再分页；保留 sort/order，page 固定 1。
    try {
      let data = mediaTab === 'music'
        ? await api.tracks({ ...params, page: 1, size: 0, sort, order })
        : await api.mediaList(mediaTab, { ...params, page: 1, size: 0, sort, order })
      // 命名状态在一次搜索里只取一次：状态筛选和行状态共用，避免重复请求。
      let namingStatus = null
      const getNamingStatus = async () => {
        if (namingStatus) return namingStatus
        try { namingStatus = (await api.videoNamingBatch(mediaTab)).status || {} }
        catch (_) { namingStatus = {} }
        return namingStatus
      }
      // 「未刮削 / 待整理 / 已整理」是列表层面的状态筛选：未刮削直接按 DB 字段，
      // 待整理按批量命名合规结果（已刮削但目录/文件不符合 Emby 规则）。
      if (mediaTab !== 'music' && ['unscraped', 'todo', 'done'].includes(params.status)) {
        let items = data.items || []
        if (params.status === 'unscraped') {
          items = items.filter((t) => !Number(t.scraped))
        } else {
          const naming = await getNamingStatus()
          const isTodo = (t) => !Number(t.scraped) || naming[String(t.id)] === false
          items = params.status === 'todo'
            ? items.filter(isTodo)
            : items.filter((t) => !isTodo(t))
        }
        data = { ...data, items, total: items.length }
      }
      if (reqId !== listReqRef.current) return
      setResult(data); setPage(1)
      loadRowStatuses(data.items || [], mediaTab, namingStatus)
    } catch (e) {
      if (reqId === listReqRef.current) setListError(e.message || '列表加载失败')
      throw e
    } finally {
      if (reqId === listReqRef.current) setListLoading(false)
    }
  }

  // 系列电影海报墙独立取数：只在切到该视图时请求，列表数据仍由 loadTracks 维护。
  const loadFranchises = async () => {
    const reqId = ++franchiseReqRef.current
    setFranchiseLoading(true); setFranchiseError('')
    try {
      const data = await api.mediaFranchises({ page: 1, size: 0, sort: 'name', order: 'asc' })
      if (reqId === franchiseReqRef.current) setFranchiseData(data)
    } catch (e) {
      if (reqId === franchiseReqRef.current) setFranchiseError(e.message || '系列电影加载失败')
    } finally {
      if (reqId === franchiseReqRef.current) setFranchiseLoading(false)
    }
  }

  // 列表行状态色：未刮削判红；命名合规状态一次批量取回（原先逐条请求数百次，
  // 切换栏目时会打满后端并拖慢随后打开的详情）。剧集缺集检测仍分批，避免过载。
  const loadRowStatuses = async (items, tab, prefetchedNaming = null) => {
    if (tab === 'music') return
    const reqId = ++rowStatusReqRef.current
    const candidates = items.filter((t) => t.scraped)
    const initial = {}
    items.forEach((t) => { if (!t.scraped) initial[t.id] = 'red' })
    setRowStatus(initial)
    if (tab === 'tv') {
      setLiveMissingStatus({})
      // 审计快照是本地表查询，无网络开销；没跑过检测时基线为空，实时比对结果随后补上。
      api.episodeAudit().then((a) => setAuditMissingIds(
        (a.items || []).filter((i) => Number(i.missing_count) > 0).map((i) => Number(i.title_id)),
      )).catch(() => {})
    }

    // 一次请求拿到全部条目的命名合规状态；状态筛选已取过就直接复用。
    let naming = prefetchedNaming
    if (!naming) {
      try {
        const res = await api.videoNamingBatch(tab)
        naming = res.status || {}
      } catch (_) { /* 批量失败：命名状态留空，按合规处理 */ }
    }
    const next = {}
    candidates.forEach((t) => { next[t.id] = naming[String(t.id)] === false ? 'yellow' : 'green' })
    if (reqId !== rowStatusReqRef.current) return
    setRowStatus((prev) => ({ ...prev, ...next }))

    // 剧集：分批补一次缺集检测（仅对当前判绿的条目，减少无谓请求）
    const needAudit = candidates.filter((t) =>
      next[t.id] === 'green' && tab === 'tv' && t.tmdb_id && Number(t.episode_count || 0) <= 400)
    for (let i = 0; i < needAudit.length; i += 8) {
      if (reqId !== rowStatusReqRef.current) return
      const batch = needAudit.slice(i, i + 8)
      const results = await Promise.all(batch.map(async (t) => {
        try {
          const cmp = await api.tvCompare({ media_id: t.id })
          return [t.id, (cmp.stats?.remote_only || 0) > 0 ? 'yellow' : 'green']
        } catch (_) { return [t.id, 'green'] }
      }))
      if (reqId !== rowStatusReqRef.current) return
      setRowStatus((prev) => ({ ...prev, ...Object.fromEntries(results) }))
      setLiveMissingStatus((prev) => ({
        ...prev,
        ...Object.fromEntries(results.map(([id, status]) => [id, status === 'yellow'])),
      }))
      await new Promise((r) => setTimeout(r, 0))
    }
  }

  const toggleSort = (key) => {
    if (sort === key) {
      setOrder((prev) => prev === 'asc' ? 'desc' : 'asc')
    } else {
      setSort(key); setOrder('asc')
    }
  }
  const sortMark = (key) => sort === key ? (order === 'asc' ? ' ↑' : ' ↓') : ''

  // 节目：剧集 → 季 → 分集三级展开
  const loadTvTree = async (showId) => {
    if (tvTrees[showId]) return tvTrees[showId]
    try {
      const tree = await api.tvTree(showId)
      setTvTrees((prev) => ({ ...prev, [showId]: tree }))
      return tree
    } catch (e) { setToast(e.message); return [] }
  }
  const toggleShow = async (showId) => {
    const willOpen = !expandedShows[showId]
    setExpandedShows((prev) => ({ ...prev, [showId]: willOpen }))
    if (willOpen) await loadTvTree(showId)
  }
  const toggleSeason = (key) => {
    setExpandedSeasons((prev) => ({ ...prev, [key]: !prev[key] }))
  }
  // 点击季/集时在右侧展示对应信息；剧集详情作为返回目标保留在栈底。
  const openTvSeason = (showId, season) => {
    setTvStack([{ type: 'season', id: season.id, showId, seasonId: season.id }])
    if (detail?.id !== showId) openTrack(showId)
  }
  const openTvEpisode = (showId, seasonId, episodeId) => {
    setTvStack((prev) => {
      const node = { type: 'episode', id: episodeId, showId, seasonId }
      const base = prev.length && prev[0].showId === showId
        ? prev
        : [{ type: 'season', id: seasonId, showId, seasonId }]
      return [...base, node]
    })
    if (detail?.id !== showId) openTrack(showId)
  }
  const backTvNode = () => setTvStack((prev) => prev.slice(0, -1))
  const openShowFromNode = (showId) => { setTvStack([]); openTrack(showId) }
  const expandAllTv = async () => {
    const ids = result.items.map((t) => t.id)
    if (!ids.length) return
    try {
      const trees = await Promise.all(ids.map((id) => loadTvTree(id)))
      const seasonKeys = {}
      ids.forEach((id, i) => (trees[i] || []).forEach((s) => { seasonKeys[`${id}:${s.id}`] = true }))
      setExpandedShows(Object.fromEntries(ids.map((id) => [id, true])))
      setExpandedSeasons(seasonKeys)
    } catch (e) { setToast(e.message) }
  }
  const collapseAllTv = () => {
    setExpandedShows({}); setExpandedSeasons({})
  }
  const regroupTv = async () => {
    try {
      const res = await api.tvRegroup(selection.source_id ? Number(selection.source_id) : null)
      setToast('已开始按目录重新归类剧集层级…')
      startTask(res.task_id, null, '重新归类')
    } catch (e) { setToast(e.message) }
  }

  // 影视条目右键菜单：{ x, y, item }；删除另走确认弹窗
  const [contextMenu, setContextMenu] = useState(null)
  const menuRef = useRef(null)
  const [menuPos, setMenuPos] = useState(null)  // 量出真实宽高后算好的定位；为 null 时先隐藏定位
  const [mediaDeleteTarget, setMediaDeleteTarget] = useState(null)
  // 筛选收拢在搜索框后的单一按钮：点击展开浮层，选项变化时自动关闭
  const [filterOpen, setFilterOpen] = useState(false)
  const filterRef = useRef(null)
  const filterBtnRef = useRef(null)
  // 浮层用 fixed 定位：左侧栏是滚动容器，absolute 会被裁掉
  const [filterPos, setFilterPos] = useState({ top: 0, left: 0 })
  // 左侧栏收起为图标（只留导航与筛选图标），状态记住
  const [railCollapsed, setRailCollapsed] = useState(() => {
    try { return localStorage.getItem(RAIL_COLLAPSE_KEY) === '1' } catch (_) { return false }
  })
  const toggleRail = () => setRailCollapsed((prev) => {
    const next = !prev
    try { localStorage.setItem(RAIL_COLLAPSE_KEY, next ? '1' : '0') } catch (_) {}
    return next
  })
  const toggleFilter = () => {
    if (filterOpen) { setFilterOpen(false); return }
    const rect = filterBtnRef.current?.getBoundingClientRect()
    if (rect) {
      // 浮层高度约 420px，靠近底部时向上收，避免超出视口
      setFilterPos({ top: Math.max(12, Math.min(rect.top, window.innerHeight - 470)), left: rect.right + 10 })
    }
    setFilterOpen(true)
  }
  const FILTER_KEYS = mediaTab === 'music'
    ? ['artist', 'album', 'genre', 'year', 'scraped']
    : ['year', 'scraped', 'status']
  const activeFilterCount = FILTER_KEYS.filter((k) => selection[k]).length
  useEffect(() => {
    if (!filterOpen) return
    const onDown = (e) => { if (filterRef.current && !filterRef.current.contains(e.target)) setFilterOpen(false) }
    // 左侧栏滚动或窗口尺寸变化后锚点位置会失效，直接关闭
    const onMove = () => setFilterOpen(false)
    document.addEventListener('mousedown', onDown)
    window.addEventListener('resize', onMove)
    document.addEventListener('scroll', onMove, true)
    return () => {
      document.removeEventListener('mousedown', onDown)
      window.removeEventListener('resize', onMove)
      document.removeEventListener('scroll', onMove, true)
    }
  }, [filterOpen])

  useEffect(() => { loadBase().catch((e) => setToast(e.message)) }, [])
  // 切换栏目时单独刷新顶部统计卡（loadBase 只在首屏跑一次）
  useEffect(() => {
    api.libraryHealth(mediaTab).then(setLibHealth).catch(() => setLibHealth(null))
  }, [mediaTab])
  // 抽屉不抢弹窗的 Esc：有弹窗时由最上层 Dialog 处理。
  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape' || modal || tvCompare || namingPrompt || namingNotice) return
      setDetail(null); setTvStack([])
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [modal, tvCompare, namingPrompt, namingNotice])
  useEffect(() => {
    try { localStorage.setItem(MEDIA_TAB_KEY, mediaTab) } catch (_) {}
  }, [mediaTab])
  useEffect(() => {
    setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '', status: '', locked: '', lyrics: '' })
    setSelectedIds([]); setDetail(null); setForm({})
    setExpandedShows({}); setExpandedSeasons({}); setTvTrees({}); setTvStack([])
    setVideoDetailTab('info'); setVideoBatchMode(false)
  }, [mediaTab])
  useEffect(() => { loadTracks(1).catch((e) => setToast(e.message)) }, [selection, pageSize, sort, order, mediaTab])
  // 海报墙按需加载：首次切到「系列电影」或任务完成后刷新，避免空视图停留。
  useEffect(() => {
    if (mediaTab === 'movie' && movieView === 'series') loadFranchises()
  }, [mediaTab, movieView, refreshTick])
  // 目录是在设置里删的，删除后左侧筛选可能还指向一个已经不存在的目录，会得到空列表
  useEffect(() => {
    if (!selection.source_id) return
    if (sources.some((s) => String(s.id) === String(selection.source_id))) return
    setSelection((prev) => ({ ...prev, source_id: '' }))
  }, [sources])

  // 主题：light / dark / system（随系统媒体查询变化实时切换）
  // v3 只有一套「影院深色」主题：不再跟随系统切亮色，避免两套色板分叉。
  useEffect(() => { applyTheme('dark') }, [])

  // 主题按钮点击后立即生效并持久化，无需再点底部保存
  const changeTheme = async (mode) => {
    applyTheme(mode)
    setSettings((prev) => ({ ...prev, theme: mode }))
    try {
      const saved = await api.saveSettings({ theme: mode })
      setSettings(saved)
    } catch (e) { setToast(`主题保存失败：${e.message}`) }
  }

  const detailReqRef = useRef(0)
  // 打开详情只拉一次 mediaDetail：不再额外请求命名合规检查（要扫描整棵目录树），
  // 避免快速切换栏目后点开条目时卡顿。
  const openTrack = async (id) => {
    const reqId = ++detailReqRef.current
    setOverviewEditing(false)
    setLockError('')
    try {
      if (mediaTab === 'music') {
        const track = await api.track(id)
        if (reqId !== detailReqRef.current) return
        setDetail(track)
        setForm({ ...track.current_tags })
      } else {
        const track = await api.mediaDetail(id)
        if (reqId !== detailReqRef.current) return
        setDetail(track)
        setForm({ ...track })
      }
    } catch (e) { if (reqId === detailReqRef.current) setToast(e.message) }
  }

  const toggleLock = async () => {
    if (!detail) return
    const locked = Number(detail.locked) === 1
    if (locked) {
      if (!window.confirm('解锁该条目？解锁后将重新参与扫描、整理、刮削与去重删除。')) return
      try {
        await api.mediaLock(detail.id, false)
        setLockError('')
        setToast('已解锁')
        await openTrack(detail.id)
        loadTracks().catch(() => {})
      } catch (e) { setToast(e.message) }
      return
    }
    try {
      const res = await api.mediaLock(detail.id, true)
      setLockError('')
      setToast(`已锁定：${res.reason || '刮削完整'}`)
      await openTrack(detail.id)
      loadTracks().catch(() => {})
    } catch (e) {
      // 加锁失败：把后端 reason 落到详情状态行，toast 只提示一句。
      const m = e.message || ''
      setLockError(m.replace(/^当前不满足加锁条件[：:]\s*/, ''))
      setToast('未满足加锁条件')
    }
  }

  const startTask = (id, meta = null, label = '任务') => {
    setTasks((ts) => (ts.some((t) => t.id === id) ? ts
      : [...ts, { id, meta, label, done: false, startedAt: Date.now() }]))
    setTaskCenterOpen(true)
  }

  // 从「整理下载目录」的识别结果直接进入刮削界面。
  // 后端已确认候选并完成归集/登记，这里只需载入对应影视条目并打开既有弹窗。
  const openIngestScrape = async (mediaId, itemId, mediaType) => {
    try {
      setReturnToIngest(true)
      ingestScrapeItemRef.current = { itemId, mediaId }
      if (mediaType && mediaTab !== mediaType) setMediaTab(mediaType)
      const media = await api.mediaDetail(mediaId)
      // 切换媒体页签会清空详情（现有行为），等该 effect 先跑完再写入本次详情。
      if (mediaType && mediaTab !== mediaType) await new Promise((r) => setTimeout(r, 50))
      setDetail(media)
      setForm({ ...media })
      setModal('videoscrape')
      setToast('已带入选定候选，确认后开始刮削与命名')
    } catch (e) {
      setReturnToIngest(false)
      ingestScrapeItemRef.current = null
      setToast(`打开刮削界面失败：${e.message}`)
    }
  }

  // 完成后保留数秒供查看结果，再自动从任务中心清除（历史记录仍可在设置里查）。
  const scheduleTaskClear = (taskId) => {
    setTimeout(() => {
      setTasks((ts) => ts.filter((x) => x.id !== taskId))
    }, 6000)
  }

  // ---- 任务结束后的就地刷新 ----
  // 任务回调可能来自旧的闭包，统一用 ref 读取“当前”状态，避免刷新到旧页面/旧条目。
  const detailRef = useRef(null)
  const pageRef = useRef(page)
  const expandedShowsRef = useRef(expandedShows)
  const pendingMediaRef = useRef(null)
  useEffect(() => { detailRef.current = detail }, [detail])
  useEffect(() => { pageRef.current = page }, [page])
  useEffect(() => { expandedShowsRef.current = expandedShows }, [expandedShows])

  // 主题曲标签页：切到「主题曲」时按条目拉取；切走或换条目时由依赖变化重新请求。
  useEffect(() => {
    if (!detail || videoDetailTab !== 'themes') return
    let alive = true
    setThemesLoading(true)
    api.mediaThemes(detail.id)
      .then((res) => { if (alive) setThemes(res) })
      .catch(() => { if (alive) setThemes(null) })
      .finally(() => { if (alive) setThemesLoading(false) })
    return () => { alive = false }
  }, [videoDetailTab, detail?.id])

  const scrapeThemes = async () => {
    if (!detail || themesScraping) return
    setThemesScraping(true)
    try {
      const res = await api.scrapeMediaThemes(detail.id, { force: true })
      setThemes({ items: res.items || [], source: res.source || '', updated_at: res.updated_at || '' })
      setToast(res.message || '主题曲已更新')
    } catch (e) {
      setToast(`主题曲刮削失败：${e.message}`)
    } finally {
      setThemesScraping(false)
    }
  }

  // 下载 Emby 可播放的主题曲：首首写节目根目录 theme.mp3，多首写 theme-music/。
  const downloadThemesAudio = async () => {
    if (!detail || themesAudioBusy) return
    setThemesAudioBusy(true)
    try {
      const res = await api.downloadThemeAudio(detail.id, { force: false, max_songs: 1 })
      const fresh = await api.mediaThemes(detail.id)
      setThemes(fresh)
      setToast(res.message || `已下载 ${res.downloaded || 0} 首主题曲`)
    } catch (e) {
      setToast(`主题曲下载失败：${e.message}`)
    } finally {
      setThemesAudioBusy(false)
    }
  }

  // 展开中的剧集重新拉取季/集树，分集标题与集号随刮削/重命名立即更新
  const reloadTvTrees = async () => {
    if (mediaTab !== 'tv') return
    const openIds = Object.keys(expandedShowsRef.current)
      .filter((key) => expandedShowsRef.current[key])
    if (!openIds.length) return
    const pairs = await Promise.all(openIds.map(async (key) => {
      try {
        return [key, await api.tvTree(Number(key))]
      } catch (_) { return null }
    }))
    setTvTrees((prev) => {
      const next = { ...prev }
      for (const pair of pairs) if (pair) next[pair[0]] = pair[1]
      return next
    })
  }

  // 任务完成后：刷新列表 + 当前条目详情 + 展开中的剧集树 + 季/集详情面板，
  // 并给图片 URL 换版本号，海报/剧照不再需要切换页面才更新。
  // 只刷新「用户当前正在看的那一条」：任务结束时用户已切到别的条目，就只刷列表，
  // 不再把详情改回刚刮削完的那条；250ms 防抖让连续多个任务完成只跑一次。
  useEffect(() => {
    if (!refreshTick) return
    let alive = true
    const viewedId = detailRef.current?.id
    const timer = setTimeout(() => {
      ;(async () => {
        try { await loadBase() } catch (_) {}
        try { await loadTracks(pageRef.current) } catch (e) { if (alive) setToast(e.message) }
        if (!alive || detailRef.current?.id !== viewedId) return
        const target = pendingMediaRef.current
        pendingMediaRef.current = null
        if (target && target === detailRef.current?.id) {
          await openTrack(target)
          if (!alive || detailRef.current?.id !== viewedId) return
        }
        await reloadTvTrees()
        bumpMediaAssets()
        if (alive) setTvNodeVersion((v) => v + 1)
      })()
    }, 250)
    return () => { alive = false; clearTimeout(timer) }
  }, [refreshTick])

  // 命名检查：刮削完成后自动检查（右下角常驻提示，需用户确认），也可由详情页「检查命名」手动打开弹窗。
  const closeNamingNotice = () => setNamingNotice(null)
  const checkNaming = async (mediaId, opts = {}) => {
    const { quiet = false, notify = false } = opts
    if (!mediaId) return
    try {
      const info = await api.videoNaming(mediaId)
      // junk/empty_dir 是待确认删除项，也属于「检查未通过」：后端 ok=false 时
      // 不能再提示「命名已符合」。改名项与清理项分开统计，但都算需要处理。
      const actionable = (info.items || []).filter((i) => !['junk', 'empty_dir'].includes(i.kind))
      const cleanup = (info.items || []).filter((i) => ['junk', 'empty_dir'].includes(i.kind))
      if (!actionable.length && !cleanup.length) {
        if (!quiet) setToast('命名已符合 Emby 规则')
        if (notify) setNamingNotice(null)
        return
      }
      if (!actionable.length && cleanup.length) {
        // 只有待清理项（如传颂之物根目录的孤儿剧照）：用户主动点击时必须打开
        // 整理弹窗给出执行入口——此前只弹 toast 提示「点击检查命名确认」，形成死循环。
        if (!quiet) {
          setToast(`命名合规，但有 ${cleanup.length} 项待清理，请在弹窗中确认删除`)
          setNamingPrompt(info)
        }
        if (notify) setNamingNotice(info)
        return
      }
      if (notify) {
        // 需要用户确认的提示（整理命名 / 清理空目录），常驻右下角直到用户处理
        setNamingNotice(info)
      } else {
        setNamingPrompt(info)
      }
    } catch (e) { if (!quiet) setToast(e.message) }
  }
  // 统一的删除入口：勾选「下次不再提醒」后直接执行，否则由弹窗确认后再调用
  const deleteIds = async (ids) => {
    if (!ids?.length) return
    try {
      const res = await api.deleteTracks({ ids })
      setModal('')
      setSelectedIds([])
      startTask(res.task_id, null, '删除文件')
    } catch (e) { setToast(e.message) }
  }
  const requestDelete = () => {
    if (!selectedIds.length) return
    if (deleteConfirm.shouldSkip()) deleteIds(selectedIds)
    else setModal('delete')
  }
  const deleteVideoDuplicates = async (selections) => {
    try {
      const res = await api.deleteVideoDuplicates(selections)
      setModal('')
      setSelectedIds([])
      startTask(res.task_id, null, '删除重复条目')
    } catch (e) { setToast(e.message) }
  }
  const afterTask = async (meta = {}) => {
    // 后台任务（刮削 / 重命名 / 整理）结束后就地刷新，不等用户切换界面：
    // 列表、当前条目详情、展开中的季与分集、季/集详情面板、以及所有图片缓存。
    if (meta && typeof meta === 'object' && meta.mediaId) pendingMediaRef.current = meta.mediaId
    setRefreshTick((t) => t + 1)
  }

  // 任务中心里某条任务结束：标记完成、刷新界面、轻提示结果，数秒后自动清除。
  // 需用户确认的命名提示（namingNotice）不随任务清除，仍常驻右下角。
  const handleTaskDone = (t, task) => {
    afterTask(task)
    // 下载整理的扫描结束后才拉清单，不再靠固定延时碰运气
    if (t.meta?.refreshIngest) setIngestRefresh((n) => n + 1)
    setTasks((ts) => ts.map((x) => (x.id === t.id ? { ...x, done: true } : x)))
    // 成功完成不再弹 toast：任务中心里已经显示了同一句结果，重复提示只会遮挡界面。
    // 仅失败 / 取消时提示一次，避免用户错过异常。
    if (task?.status !== 'done') {
      setToast(task?.message || '任务已结束')
    }
    scheduleTaskClear(t.id)
    if (task?.status === 'done') {
      // 整理目录的单条刮削只写元数据：条目仍留在待办，等「执行迁移」时再移动文件。
      if (t.meta?.ingestItemId) ingestScrapeItemRef.current = null
      // 从整理目录进来的刮削已显式跳过自动整理，这里不再触发命名检查。
      if (t.meta?.mediaId && !t.meta?.ingestItemId) {
        setTimeout(() => checkNaming(t.meta.mediaId, { quiet: true, notify: true }), 3400)
      }
    }
  }

  // 整理全库无需配置弹窗：直接用默认参数启动，进度由底部任务中心展示。
  // 不传 fetch_lyrics，让后端读取设置里的「刮削时抓取歌词」全局开关。
  const autoScrape = async () => {
    try {
      const res = await api.autoScrape({ options: {} })
      setToast('已启动整理全库，正在处理全部未刮削曲目…')
      startTask(res.task_id, null, '整理全库（音乐）')
    } catch (e) { setToast(e.message) }
  }

  // 影视：整理全库（决策 3B：低分跳过；进度由任务中心展示，无弹窗）
  // organize='1' 强制按 Emby 规则整理归位；organize_existing='1' 把已刮削的
  // 存量条目也纳入（只改名/移动，不重刮）——整理全库就该连命名一起做。
  const videoAuto = async () => {
    try {
      const res = await api.videoAutoScrape({
        media_type: mediaTab,
        organize: '1',
        organize_existing: '1',
      })
      setToast('已启动整理全库：刮削 + 按 Emby 规则重命名归位，进度见页面底部任务中心')
      startTask(res.task_id, null, '整理全库')
    } catch (e) { setToast(e.message) }
  }

  // 影视：手动保存详情字段（写入 field_locks 保护）
  const saveVideoDetail = async () => {
    if (!detail) return
    const updates = {}
    editableVideoKeys(mediaTab).forEach((k) => {
      const v = form[k] ?? detail[k] ?? ''
      if (String(v) !== String(detail[k] ?? '')) updates[k] = v
    })
    if (!Object.keys(updates).length) return
    try {
      const res = await api.videoEdit(detail.id, updates)
      setToast(`已保存 ${res.updated.length} 个字段`)
      await afterTask()
    } catch (e) { setToast(e.message) }
  }

  const scan = async () => {
    try {
      const res = await api.scan(selection.source_id ? Number(selection.source_id) : null)
      startTask(res.task_id, { refreshMedia: true }, '更新目录')
    } catch (e) { setToast(e.message) }
  }

  // 刷新按钮是唯一入口：默认更新目录；影视有选中项/处于批量编辑时只更新选中条目。
  const refreshMediaSelected = async () => {
    const ids = [...new Set(selectedIds.map(Number))].filter((id) => Number.isFinite(id) && id > 0)
    if (!ids.length) return
    const label = mediaTab === 'movie' ? '电影' : '节目'
    try {
      const res = await api.mediaRefreshBatch(ids)
      startTask(res.task_id, { refreshMedia: true }, `更新${ids.length} 个${label}`)
      setToast(`已开始更新 ${ids.length} 个${label}，进度见任务中心`)
    } catch (e) { setToast(e.message) }
  }
  const handleRefresh = () => {
    if (!isMusic && (videoBatchMode || selectedIds.length)) return refreshMediaSelected()
    return scan()
  }

  // 左栏栏目后的 +：直接选择目录并挂到对应媒体库下，添加后立刻后台扫描。
  const addRailSource = async (mediaType) => {
    try {
      const picked = await api.pickFolder(`选择${MEDIA_LABELS[mediaType]}资源目录`)
      if (picked.error) { setToast(`无法打开目录选择器：${picked.error}`); return }
      if (!picked.path) return
      const res = await api.addSource({ path: picked.path, media_type: mediaType })
      setToast(`已添加「${res.name}」，正在后台扫描…`)
      startTask(res.task_id, null, `扫描${MEDIA_LABELS[mediaType]}目录`)
      await loadBase()
    } catch (e) { setToast(e.message) }
  }

  // 下载整理目录与媒体库 sources 分开存放；交互和音乐库一致：选目录 → 保存 → 立即扫描。
  const addIngestDir = async () => {
    try {
      const picked = await api.pickFolder('选择下载目录')
      if (picked.error) { setToast(`无法打开目录选择器：${picked.error}`); return }
      if (!picked.path) return
      const cfg = await api.ingestConfig()
      const dirs = cfg?.dirs || []
      if (dirs.includes(picked.path)) { setToast('该下载目录已添加'); return }
      const saved = await api.ingestSaveConfig({ dirs: [...dirs, picked.path], categories: cfg?.categories })
      setIngestDirs(saved?.dirs || [])
      const scan = await api.ingestScan()
      if (scan.task_id) startTask(scan.task_id, { refreshIngest: true }, '扫描下载目录')
      setToast(`已添加下载目录「${picked.path}」，进度见右下角任务中心`)
      // 目录树立刻刷新；清单等扫描任务完成后由 handleTaskDone 刷新。
      loadBase()
    } catch (e) { setToast(e.message) }
  }

  const saveDetail = async () => {
    if (!detail) return
    const updates = {}
    Object.keys(FIELD_LABELS).forEach((key) => {
      if ((form[key] || '') !== (detail.current_tags[key] || '')) updates[key] = form[key] || ''
    })
    if (!Object.keys(updates).length) { setToast('没有需要保存的修改'); return }
    try {
      const res = await api.updateTrack(detail.id, { updates })
      startTask(res.task_id)
    } catch (e) { setToast(e.message) }
  }

  const toggle = (id) => {
    setSelectedIds((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }
  const toggleAll = () => {
    setSelectedIds(selectedIds.length === result.items.length ? [] : result.items.map((t) => t.id))
  }

  // Shift + 点击：从上次点选的那一行到当前行，整段都选中并进入批量模式。
  const rowAnchorRef = useRef(null)
  const handleRowSelect = (e, id, onOpen) => {
    if (e.shiftKey) {
      const ids = result.items.map((x) => x.id)
      const from = ids.indexOf(rowAnchorRef.current)
      const to = ids.indexOf(id)
      if (from >= 0 && to >= 0) {
        const [lo, hi] = from <= to ? [from, to] : [to, from]
        setSelectedIds(ids.slice(lo, hi + 1))
        if (!isMusic) setVideoBatchMode(true)
        return
      }
    }
    rowAnchorRef.current = id
    // 点击整行即切换勾选，前面那列 checkbox 由 selectedIds 同步渲染。
    // 音乐列表常驻勾选框；影视列表只在批量编辑模式显示，避免误选。
    // e.detail > 1 是双击播放/展开带来的第二次点击，不再重复切换。
    if ((isMusic || videoBatchMode) && e.detail < 2) toggle(id)
    onOpen?.()
  }

  // ---- 影视条目右键菜单 ----
  const openItemMenu = (e, item) => {
    e.preventDefault()
    e.stopPropagation()
    setMenuPos(null)
    setContextMenu({ x: e.clientX, y: e.clientY, item })
  }
  // 量出菜单真实宽高后再定位：靠下/靠右时翻到光标上方/左侧，避免下半截被裁掉。
  useLayoutEffect(() => {
    if (!contextMenu) { setMenuPos(null); return }
    const el = menuRef.current
    if (!el) { setMenuPos(null); return }
    const w = el.offsetWidth
    const h = el.offsetHeight
    const pad = 8
    let left = contextMenu.x
    if (contextMenu.x + w > window.innerWidth - pad) left = contextMenu.x - w
    left = Math.max(pad, Math.min(left, window.innerWidth - w - pad))
    let top = contextMenu.y
    if (contextMenu.y + h > window.innerHeight - pad) top = contextMenu.y - h
    top = Math.max(pad, Math.min(top, window.innerHeight - h - pad))
    setMenuPos({ left, top })
  }, [contextMenu])
  useEffect(() => {
    if (!contextMenu) return
    const close = () => setContextMenu(null)
    const onKey = (e) => { if (e.key === 'Escape') close() }
    document.addEventListener('mousedown', close)
    document.addEventListener('contextmenu', close)
    window.addEventListener('resize', close)
    window.addEventListener('scroll', close, true)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('contextmenu', close)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', close, true)
      document.removeEventListener('keydown', onKey)
    }
  }, [contextMenu])

  const openMediaFolder = async (item) => {
    if (!item?.id) return
    try {
      const res = await api.mediaOpenFolder(item.id)
      setToast(`已打开目录：${res?.path || item.title}`)
    } catch (e) { setToast(e.message) }
  }

  // 只在详情「视频文件」卡点击路径时调用；路径必须来自已入库的文件记录。
  const openFilePath = async (path) => {
    if (!path) return
    try {
      const res = await api.openPath(path)
      setToast(`已打开目录：${res?.path || path}`)
    } catch (e) { setToast(e.message) }
  }

  const runMediaMenuAction = async (action) => {
    const item = contextMenu?.item
    setContextMenu(null)
    if (!item) return
    const label = mediaTab === 'movie' ? '电影' : '节目'
    try {
      if (action === 'scrape') {
        setDetail(item); setModal('videoscrape')
        return
      }
      if (action === 'openfolder') {
        await openMediaFolder(item)
        return
      }
      if (action === 'openfilefolder') {
        const res = await api.mediaOpenFileFolder(item.id)
        setToast(`已打开目录：${res?.path || item.title}`)
        return
      }
      if (action === 'embyrefresh') {
        const res = await api.embyRefreshItem(item.id)
        setToast(res.message || `已通知 Emby 刷新：${item.title}`)
        return
      }
      if (action === 'delete') {
        setMediaDeleteTarget(item)
        return
      }
      if (action === 'themes') {
        const res = await api.scrapeMediaThemes(item.id, { force: true })
        setToast(res.message || `主题曲已更新：${item.title}`)
        return
      }
      let res, taskLabel
      if (action === 'auto') {
        res = await api.videoAutoScrape({
          media_type: item.media_type || mediaTab, ids: [item.id],
          download_images: settings.video_download_images !== '0',
          generate_nfo: settings.video_generate_nfo !== '0',
        })
        taskLabel = `自动刮削${label}`
      } else if (action === 'refresh') {
        res = await api.mediaRefresh(item.id)
        taskLabel = `更新${label}`
      } else if (action === 'cast' || action === 'art') {
        res = await api.mediaArtworkFill(item.id, action)
        taskLabel = action === 'cast' ? `补齐${label}演员照片` : `补齐${label}艺术图`
      }
      if (res?.task_id) {
        setToast(`已开始${taskLabel}：${item.title}，进度见任务中心`)
        startTask(res.task_id, null, taskLabel)
      }
    } catch (e) { setToast(e.message) }
  }

  const confirmMediaDelete = async () => {
    if (!mediaDeleteTarget) return
    const target = mediaDeleteTarget
    try {
      const res = await api.mediaDeleteFiles(target.id, '删除')
      setMediaDeleteTarget(null)
      setDetail(null); setSelectedIds((ids) => ids.filter((id) => id !== target.id))
      if (res?.task_id && startTask) {
        startTask(res.task_id, { refreshMedia: true }, `删除媒体 · ${target.title}`)
        setToast('已提交删除任务，文件将移入废纸篓，进度见任务中心')
      } else {
        setToast(res.message || `已删除「${target.title}」`)
        await afterTask()
      }
    } catch (e) { setToast(e.message) }
  }

  // 影视：批量编辑模式。只在开启时显示勾选框，避免日常浏览时误勾选。
  const toggleVideoBatch = () => {
    if (videoBatchMode) {
      setVideoBatchMode(false)
      setSelectedIds([])
    } else {
      setVideoBatchMode(true)
    }
  }
  const batchScrapeSelected = async () => {
    if (!selectedIds.length) return
    try {
      const res = await api.videoAutoScrape({
        media_type: mediaTab,
        ids: selectedIds,
        download_images: settings.video_download_images !== '0',
        generate_nfo: settings.video_generate_nfo !== '0',
      })
      setToast(`已开始刮削 ${selectedIds.length} 个条目，进度见任务中心`)
      startTask(res.task_id, null, `批量刮削 (${selectedIds.length})`)
    } catch (e) { setToast(e.message) }
  }
  // 批量整理：逐个条目按 Emby 规则改名/移动（删除项不自动执行，留给人工确认）。
  const organizeSelected = async () => {
    if (!selectedIds.length || organizing) return
    setOrganizing(true)
    setToast(`正在整理 ${selectedIds.length} 个条目…`)
    let applied = 0, deferred = 0, failed = 0
    for (const id of selectedIds) {
      try {
        const res = await api.videoNamingOrganize(id)
        applied += res.applied || 0
        deferred += res.deferred_deletes || 0
        if (res.ok === false) failed += 1
      } catch (e) { failed += 1 }
    }
    setOrganizing(false)
    const bits = [`已整理 ${applied} 项`]
    if (deferred) bits.push(`另有 ${deferred} 项待确认删除`)
    if (failed) bits.push(`${failed} 条失败`)
    setToast(bits.join('，'))
    await afterTask()
  }

  const renderFilter = (key, label) => (
    <div className="filter-group" key={key}>
      <div className="filter-title">{label}</div>
      <select value={selection[key] || ''} onChange={(e) => setSelection({ ...selection, [key]: e.target.value })}>
        <option value="">全部</option>
        {(currentFilters[key] || []).map((f) => <option key={f.value} value={f.value}>{f.value} ({f.count})</option>)}
      </select>
    </div>
  )

  const isMusic = mediaTab === 'music'
  const currentFilters = isMusic ? filters : (mediaFilters[mediaTab] || {})
  const visibleSources = sources.filter((s) => (s.media_type || 'music') === mediaTab)
  // 顶部统计条：数据来自 /api/library/health（单次 SQL 聚合，缺的维度补 0），
  // 未加载到时回退到 filters / stats 的既有字段，避免出现 undefined。
  const scrapedCounts = currentFilters.scraped || []
  const scrapedDone = scrapedCounts.find((x) => String(x.value) === '1')?.count || 0
  const scrapedTodo = scrapedCounts.find((x) => String(x.value) === '0')?.count || 0
  const musicTodo = libStats ? Math.max(0, Number(libStats.tracks || 0) - Number(libStats.scraped || 0)) : scrapedTodo
  const health = libHealth || {}
  const healthTodo = libHealth ? Math.max(0, Number(libHealth.total || 0) - Number(libHealth.scraped || 0)) : null
  // 快照里有缺集的节目，若本次实时比对判定已齐全就从统计里剔除；反之补上实时发现的。
  const missingShowIds = new Set([
    ...auditMissingIds.filter((id) => liveMissingStatus[id] !== false),
    ...Object.keys(liveMissingStatus).filter((id) => liveMissingStatus[id]).map(Number),
  ])
  const missingShowCount = missingShowIds.size
  const statCards = isMusic ? [
    { label: '曲目', value: health.total ?? libStats?.tracks ?? result.total, icon: 'music', color: 'purple' },
    { label: '专辑', value: health.albums ?? libStats?.albums ?? (filters.album || []).length, icon: 'layers', color: 'cyan' },
    { label: '缺歌词', value: health.no_lyrics ?? libStats?.no_lyrics ?? 0, icon: 'list',
      color: (health.no_lyrics ?? libStats?.no_lyrics ?? 0) ? 'amber' : 'green',
      onClick: () => setSelection((s) => ({ ...s, lyrics: '0' })), hint: '点击只看缺歌词的曲目' },
    { label: '待刮削', value: healthTodo ?? musicTodo, icon: 'alert',
      color: (healthTodo ?? musicTodo) ? 'amber' : 'green' },
  ] : mediaTab === 'movie' ? [
    { label: '影片', value: health.total ?? result.total, icon: 'film', color: 'purple' },
    { label: '系列', value: health.series_count ?? 0, icon: 'layers', color: 'cyan',
      onClick: () => setMovieView('series'),
      hint: `${health.series_movie_count ?? 0} 部影片归属于系列，点击查看海报墙` },
    { label: '已刮削', value: health.scraped ?? scrapedDone, icon: 'check', color: 'green' },
    { label: '缺海报', value: health.no_poster ?? 0, icon: 'panel',
      color: (health.no_poster ?? 0) ? 'amber' : 'green', hint: '缺少 poster 的条目数' },
  ] : [
    { label: '节目', value: health.total ?? result.total, icon: 'tv', color: 'purple' },
    { label: '待刮削', value: healthTodo ?? scrapedTodo, icon: 'alert',
      color: (healthTodo ?? scrapedTodo) ? 'amber' : 'green',
      onClick: () => setSelection((s) => ({ ...s, scraped: '0' })), hint: '点击只看未刮削' },
    { label: '缺集', value: missingShowCount, icon: 'alert',
      color: missingShowCount ? 'amber' : 'green',
      onClick: () => setModal('episodeaudit'), hint: '查看缺集总览' },
    { label: '连载中', value: health.ongoing ?? 0, icon: 'activity', color: 'cyan', hint: '未完结节目不会被自动加锁' },
  ]
  // 输入框有实际变化才显示保存按钮；不再需要一个无意义的「编辑元数据」开关。
  const videoDirty = !!detail && !isMusic && editableVideoKeys(mediaTab).some(
    (k) => String(form[k] ?? detail[k] ?? '') !== String(detail[k] ?? ''),
  )
  // 详情状态合并为一个语义标签：核心字段与封面只提示一次。
  const trackGaps = detail
    ? [...trackMissingFields(detail), ...(!Number(detail.has_cover) ? ['封面'] : [])]
    : []
  const sourceTagGaps = detail
    ? [!detail.genre && '流派', !detail.track && '音轨'].filter(Boolean)
    : []
  // 任务中心只展示最近 3 条（running 优先）；其余任务仍在后台轮询并刷新界面。
  const visibleTasks = [...tasks]
    .sort((a, b) => Number(!!a.done) - Number(!!b.done) || b.id - a.id)
    .slice(0, 3)
  const detailCredits = detail?.credits || []
  const castRows = detailCredits.filter((c) => c.role_type === 'cast')
  const directorRows = detailCredits.filter((c) => c.role_type === 'director')
  const writerRows = detailCredits.filter((c) => c.role_type === 'writer')
  const producerRows = detailCredits.filter((c) => c.role_type === 'producer')

  // 任务中心抽成变量：媒体库视图贴在详情栏底部，下载整理全屏页则浮在右下角。
  // 收起后不保留空壳，固定一个恢复入口，避免任务进度看不见也点不回来。
  const runningTaskCount = tasks.filter((t) => !t.done).length
  const taskDock = tasks.length > 0 && taskCenterOpen ? (
    <div className="task-dock open">
      <button className="task-dock-head" onClick={() => setTaskCenterOpen(false)}
        title="收起任务中心" aria-label="收起任务中心">
        <span className="task-dock-title">任务中心
          {!!runningTaskCount && <span className="task-badge">{runningTaskCount}</span>}
        </span>
        <span className="muted small">收起 ▾</span>
      </button>
      <div className="task-center-list">
          {visibleTasks.map((t) => (
            <div key={t.id} className="task-center-item">
              <div className="task-center-item-head">
                <span>{t.label}</span>
                <button className="icon-btn" title="从列表移除"
                  onClick={() => setTasks((ts) => ts.filter((x) => x.id !== t.id))}>×</button>
              </div>
              <TaskPanel taskId={t.id} compact onDone={(task) => handleTaskDone(t, task)} />
            </div>
          ))}
          {tasks.length > 3 && (
            <div className="task-center-more">还有 {tasks.length - 3} 个任务在后台运行，完整记录见「任务记录」</div>
          )}
      </div>
    </div>
  ) : null
  const taskRestore = tasks.length > 0 && !taskCenterOpen ? (
    <button type="button" className="task-restore" onClick={() => setTaskCenterOpen(true)}
      title="展开任务中心查看进度" aria-label="展开任务中心查看进度">
      <Icon name="activity" size={14} />
      <span>任务中心</span>
      {!!runningTaskCount && <b className="task-badge">{runningTaskCount}</b>}
    </button>
  ) : null

  return (
    <div className={`app${railCollapsed ? ' rail-collapsed' : ''}`}>
      <aside className="rail">
        <div className="rail-brand">
          <div className="mark"><Icon name="layers" size={16} /></div>
          <div className="txt"><strong>Emby Manager</strong><small>LOCAL MEDIA</small></div>
          <button type="button" className="rail-toggle" onClick={toggleRail}
            title={railCollapsed ? '展开侧栏' : '收起为图标'} aria-label={railCollapsed ? '展开侧栏' : '收起为图标'}>
            <Icon name={railCollapsed ? 'chevron' : 'panel'} size={14} />
          </button>
        </div>

        <div className="rail-group">媒体库</div>
        {Object.entries(MEDIA_LABELS).map(([value, label]) => {
          const children = sources.filter((s) => (s.media_type || 'music') === value)
          const expanded = view === 'library' && mediaTab === value
          return (
            <div className="rail-tree" key={value}>
              <div className={`rail-item-row${expanded ? ' expanded' : ''}`}>
                <button
                  className={`rail-item${expanded ? ' active' : ''}`}
                  title={`${label}库`}
                  onClick={() => {
                    setView('library')
                    setMediaTab(value)
                    // 点栏目本身就回到「全部目录」；即使已在当前栏目也重置子目录筛选
                    setSelection((s) => (s.source_id ? { ...s, source_id: '' } : s))
                  }}>
                  <Icon name={value === 'music' ? 'music' : value === 'movie' ? 'film' : 'tv'} />
                  <span>{label}库</span>
                </button>
                <button type="button" className="rail-add" title={`添加${label}资源目录`}
                  aria-label={`添加${label}资源目录`}
                  onClick={(e) => { e.stopPropagation(); addRailSource(value) }}>+</button>
              </div>
              {expanded && (
                <div className="rail-source-tree">
                  {children.map((s) => (
                    <button type="button" key={s.id}
                      className={`rail-source-node${String(selection.source_id) === String(s.id) ? ' active' : ''}`}
                      title={s.path}
                      onClick={() => setSelection({ ...selection, source_id: String(s.id) })}>
                      <Icon name="drive" size={12} />
                      <span>{s.name}{s.is_cloud ? ' ☁' : ''}</span>
                    </button>
                  ))}
                  {children.length === 0 && <p className="rail-none muted small">点 + 添加资源目录</p>}
                </div>
              )}
            </div>
          )
        })}

        <div className="rail-group">工作流</div>
        <div className="rail-tree">
          <div className={`rail-item-row${view === 'ingest' ? ' expanded' : ''}`}>
            <button className={`rail-item${view === 'ingest' ? ' active' : ''}`} onClick={() => setView('ingest')} title="下载整理">
              <Icon name="inbox" /><span>下载整理</span>
              {!!ingestCounts?.actionable && <span className="count">{ingestCounts.actionable}</span>}
            </button>
            <button type="button" className="rail-add" title="添加下载目录" aria-label="添加下载目录"
              onClick={(e) => { e.stopPropagation(); addIngestDir() }}>+</button>
          </div>
          {view === 'ingest' && (
            <div className="rail-source-tree">
              {ingestDirs.map((dir) => (
                <button type="button" key={dir} className="rail-source-node" title={dir}
                  onClick={() => setToast(dir)}>
                  <Icon name="drive" size={12} />
                  <span>{dir.split(/[\\/]/).filter(Boolean).pop() || dir}</span>
                </button>
              ))}
              {!ingestDirs.length && <p className="rail-none muted small">点 + 添加下载目录</p>}
            </div>
          )}
        </div>

        <div className="rail-spacer" />
        <div className="rail-foot">
          <button className="rail-item icon-only" onClick={() => { setSettingsTab(''); setModal('settings') }} title="设置与任务">
            <Icon name="settings" />
          </button>
        </div>
      </aside>

      <div className="workspace">
        {view === 'ingest' ? (
          <IngestV2 startTask={startTask} onCounts={setIngestCounts} onAddDir={addIngestDir} refreshKey={ingestRefresh} settings={settings} />
        ) : (
      <div className="layout">
        <main className="center">
          <div className="stat-grid">
            {statCards.map((card) => (
              <div className={`stat-card${card.onClick ? ' clickable' : ''}`} key={card.label}
                onClick={card.onClick} title={card.hint || ''} role={card.onClick ? 'button' : undefined}>
                <div className={`ico ${card.color}`}><Icon name={card.icon} size={16} /></div>
                <div>
                  <div className="num">{card.value}</div>
                  <div className="lbl">{card.label}{card.onClick && <Icon name="chevron" size={11} />}</div>
                </div>
              </div>
            ))}
          </div>
          <div className="toolbar">
            <div className="search-wrap grow">
              <input className="search" placeholder={isMusic ? '搜索标题、艺术家、专辑或路径' : '搜索标题或简介'} value={selection.q} onChange={(e) => setSelection({ ...selection, q: e.target.value })} />
              {!!selection.q && (
                <button type="button" className="search-clear" title="清空搜索"
                  onClick={() => setSelection({ ...selection, q: '' })}>×</button>
              )}
            </div>
            {mediaTab === 'movie' && (
              <div className="view-switch" role="group" aria-label="电影库视图">
                <button type="button" className={`btn subtle${movieView === 'list' ? ' on' : ''}`}
                  aria-pressed={movieView === 'list'} onClick={() => setMovieView('list')}>列表</button>
                <button type="button" className={`btn subtle${movieView === 'series' ? ' on' : ''}`}
                  aria-pressed={movieView === 'series'} onClick={() => setMovieView('series')}>系列电影</button>
              </div>
            )}
            <div className="filter-anchor search-filter" ref={filterRef}>
              <button type="button" ref={filterBtnRef}
                className={`btn subtle icon-only${activeFilterCount ? ' filter-on' : ''}`}
                onClick={toggleFilter} title="筛选条件" aria-label="筛选条件">
                <Icon name="list" size={14} />
                {activeFilterCount > 0 && <b className="rail-badge">{activeFilterCount}</b>}
              </button>
              {filterOpen && (
                <div className="filter-popover rail-popover" style={{ top: filterPos.top, left: filterPos.left }}>
                  <div className="filter-popover-head"><strong>筛选条件</strong><button className="icon-btn" onClick={() => setFilterOpen(false)}>×</button></div>
                  <div className="filter-group dir-filter">
                    <div className="filter-title">目录</div>
                    <select value={selection.source_id || ''} onChange={(e) => setSelection({ ...selection, source_id: e.target.value })}>
                      <option value="">全部目录 ({result.total})</option>
                      {visibleSources.map((s) => (
                        <option key={s.id} value={String(s.id)}>{s.name}{s.is_cloud ? ' ☁' : ''}</option>
                      ))}
                    </select>
                  </div>
                  {isMusic && renderFilter('artist', '艺术家')}
                  {isMusic && renderFilter('album', '专辑')}
                  {isMusic && renderFilter('genre', '流派')}
                  {isMusic && renderFilter('lyrics', '歌词')}
                  {renderFilter('year', '年份')}
                  <div className="filter-group">
                    <div className="filter-title">刮削状态</div>
                    <select value={selection.scraped || ''} onChange={(e) => setSelection({ ...selection, scraped: e.target.value, status: '' })}>
                      <option value="">全部</option>
                      {(currentFilters.scraped || []).map((f) => <option key={f.value} value={f.value}>{f.value === '1' ? '已刮削完整' : '未刮削'} ({f.count})</option>)}
                    </select>
                  </div>
                  {!isMusic && (
                    <div className="filter-group">
                      <div className="filter-title">整理状态</div>
                      <select value={selection.status || ''} onChange={(e) => setSelection({ ...selection, status: e.target.value, scraped: '' })}>
                        <option value="">全部</option>
                        <option value="unscraped">未刮削</option>
                        <option value="todo">待整理（命名不合规）</option>
                        <option value="done">已整理</option>
                      </select>
                    </div>
                  )}
                  {!isMusic && (
                    <div className="filter-group">
                      <div className="filter-title">锁定状态</div>
                      <select value={selection.locked || ''} onChange={(e) => setSelection({ ...selection, locked: e.target.value })}>
                        <option value="">全部</option>
                        <option value="1">已锁定</option>
                        <option value="0">未锁定</option>
                      </select>
                    </div>
                  )}
                  <button className="btn subtle full" onClick={() => setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '', status: '', locked: '', lyrics: '' })}>清除筛选</button>
                </div>
              )}
            </div>
            <button type="button" className="btn subtle icon-only" title={(!isMusic && (videoBatchMode || selectedIds.length)) ? `更新选中的${mediaTab === 'movie' ? '电影' : '节目'}` : `更新${MEDIA_LABELS[mediaTab]}目录`}
              aria-label={(!isMusic && (videoBatchMode || selectedIds.length)) ? `更新选中的${mediaTab === 'movie' ? '电影' : '节目'}` : `更新${MEDIA_LABELS[mediaTab]}目录`}
              onClick={handleRefresh}>
              <Icon name="refresh" size={14} />
            </button>
            {isMusic ? (
              <>
                <button className="btn subtle" onClick={() => setModal('playlists')}>歌单</button>
                <button className="btn subtle" disabled={!result.items.length} onClick={() => playQueue(result.items)}>播放列表</button>
                <button className="btn subtle" disabled={!selectedIds.length} onClick={() => setModal('batch')}>批量编辑 ({selectedIds.length})</button>
                <button className="btn subtle" disabled={!detail} onClick={() => setModal('scrape')}>刮削</button>
                <button className="btn subtle" onClick={autoScrape} title="自动刮削全部未刮削曲目">整理全库</button>
                <button className="btn subtle" disabled={!selectedIds.length} onClick={() => setModal('markscraped')}>刮削标记 ({selectedIds.length})</button>
                <button className="btn subtle" disabled={!selectedIds.length && !selection.source_id} onClick={() => setModal('organize')}>整理</button>
                <button className="btn subtle" onClick={() => setModal('duplicates')}>重复检测</button>
                <button className="btn danger" disabled={!selectedIds.length} onClick={requestDelete}>删除</button>
              </>
            ) : (
              <>
                {videoBatchMode ? (
                  <>
                    <button className="btn subtle" disabled={!result.items.length}
                      onClick={() => setSelectedIds(selectedIds.length === result.items.length ? [] : result.items.map((t) => t.id))}>
                      {selectedIds.length === result.items.length && result.items.length ? '取消全选' : '全选'}
                    </button>
                    <button className="btn subtle" disabled={!selectedIds.length} onClick={() => setModal('videoBatch')}>
                      编辑字段 ({selectedIds.length})
                    </button>
                    <button className="btn subtle" disabled={!selectedIds.length} onClick={batchScrapeSelected}>
                      刮削选中 ({selectedIds.length})
                    </button>
                    <button className="btn subtle" disabled={!selectedIds.length || organizing} onClick={organizeSelected}
                      title="按 Emby 规则整理所有选中条目（只改名/移动，删除项另需确认）">
                      {organizing ? '整理中…' : `整理 (${selectedIds.length})`}
                    </button>
                  </>
                ) : (
                  <>
                    <button className="btn subtle" onClick={videoAuto} title="自动刮削全部未刮削的电影/剧集">整理全库</button>
                    <button className="btn subtle" disabled={!detail} onClick={() => setModal('videoscrape')}>刮削此片</button>
                    <button className="btn subtle" disabled={!detail} title="检查目录与文件命名是否符合 Emby 规则"
                      onClick={() => detail && checkNaming(detail.id)}>检查命名</button>
                    <button className="btn subtle" onClick={() => setModal('videoduplicates')}
                      title="检测重复电影/节目，对比清晰度与集数后选择保留项">重复检测</button>
                    {mediaTab === 'tv' && <>
                      <button className="btn subtle" onClick={() => setModal('episodeaudit')}
                        title="全库缺集总览：与 TMDB 剧集表比对，列出缺失的正片集数">缺集总览</button>
                      <button className="btn subtle" onClick={regroupTv} title="按剧集目录重新聚合季与分集">重新归类</button>
                    </>}
                  </>
                )}
                {/* 退出/进入批量编辑固定在最右侧，仅保留图标 + 悬浮提示 */}
                <button type="button" className="btn subtle icon-only batch-toggle"
                  title={videoBatchMode ? '退出批量编辑' : '批量编辑'}
                  aria-label={videoBatchMode ? '退出批量编辑' : '批量编辑'}
                  onClick={toggleVideoBatch}>
                  <Icon name={videoBatchMode ? 'check' : 'edit'} size={14} />
                </button>
              </>
            )}
          </div>
          {(() => {
            const chipDefs = [
              ['q', selection.q && `搜索：${selection.q}`],
              ['artist', selection.artist && `艺术家：${selection.artist}`],
              ['album', selection.album && `专辑：${selection.album}`],
              ['genre', selection.genre && `流派：${selection.genre}`],
              ['lyrics', selection.lyrics && (selection.lyrics === '0' ? '缺歌词' : selection.lyrics === '1' ? '有歌词' : '歌词不完整')],
              ['year', selection.year && `年份：${selection.year}`],
              ['scraped', selection.scraped && (selection.scraped === '1' ? '已刮削完整' : '未刮削')],
              ['source_id', selection.source_id && `目录：${visibleSources.find((s) => String(s.id) === String(selection.source_id))?.name || '已选'}`],
            ].filter(([, value]) => value)
            if (!chipDefs.length) return null
            return (
              <div className="filter-chips" aria-label="当前筛选条件">
                {chipDefs.map(([key, label]) => (
                  <button key={key} className="filter-chip" title="移除此条件"
                    onClick={() => setSelection((s) => ({ ...s, [key]: '' }))}>
                    {label}<span aria-hidden="true">×</span>
                  </button>
                ))}
                <button className="filter-chip clear" onClick={() => setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '', status: '', locked: '', lyrics: '' })}>
                  清除全部
                </button>
              </div>
            )
          })()}
          <div className="song-panel">
            {mediaTab === 'movie' && movieView === 'series' ? (
              <SeriesWall data={franchiseData} loading={franchiseLoading} error={franchiseError}
                onRetry={loadFranchises} onOpenMovie={(id) => openTrack(id)} />
            ) : (
              <>
            <div className="table-wrap">
              <table className={isMusic ? 'music-list' : (mediaTab === 'movie' ? 'video-list movie-list' : 'video-list tv-list')}>
                {isMusic ? (
                  <thead><tr>
                    <th className="col-check"><input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} /></th>
                    <th className="sortable col-song" onClick={() => toggleSort('title')}>标题{sortMark('title')}</th>
                    <th className="sortable col-artist" onClick={() => toggleSort('artist')}>艺术家{sortMark('artist')}</th>
                    <th className="sortable col-album" onClick={() => toggleSort('album')}>专辑{sortMark('album')}</th>
                    <th className="sortable col-year" onClick={() => toggleSort('year')}>年份{sortMark('year')}</th>
                    <th className="sortable col-fmt" onClick={() => toggleSort('format')}>格式{sortMark('format')}</th>
                    <th className="sortable col-dur" onClick={() => toggleSort('duration')}>时长{sortMark('duration')}</th>
                    <th className="sortable col-lyric" onClick={() => toggleSort('has_lyrics')}>歌词{sortMark('has_lyrics')}</th>
                  </tr></thead>
                ) : mediaTab === 'movie' ? (
                  <thead><tr>
                    {videoBatchMode && <th className="tree-cell"><input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} /></th>}
                    <th className="sortable col-title" onClick={() => toggleSort('title')}>标题{sortMark('title')}</th>
                    <th className="sortable col-year" onClick={() => toggleSort('year')}>年份{sortMark('year')}</th>
                    <th className="sortable col-rating" onClick={() => toggleSort('rating')}>评分{sortMark('rating')}</th>
                    <th className="col-res">分辨率</th><th className="col-fmt">格式</th>
                  </tr></thead>
                ) : (
                  <thead><tr>
                    <th className="tree-cell col-arrow">{videoBatchMode && <input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} />}</th>
                    <th className="sortable col-title" onClick={() => toggleSort('title')}>节目{sortMark('title')}</th>
                    <th className="sortable col-year" onClick={() => toggleSort('year')}>年份 / 播出{sortMark('year')}</th>
                    <th className="col-se">季/集</th>
                    <th className="sortable col-rating" onClick={() => toggleSort('rating')}>评分{sortMark('rating')}</th>
                  </tr></thead>
                )}
                <tbody>
                  {result.items.map((t) => {
                    if (isMusic) {
                      return (
                        <tr key={t.id} className={`row-status-${trackStatus(t)}${detail?.id === t.id ? ' active' : ''}`} onClick={(e) => handleRowSelect(e, t.id, () => openTrack(t.id))} onDoubleClick={() => playQueue(result.items, result.items.findIndex((x) => x.id === t.id))} title={`${trackStatusText(t)} · 双击播放（Shift + 点击可连续多选）`}>
                          <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => toggle(t.id)} /></td>
                          <td className="title-cell track-cell">
                            <div className="track-cell-inner">
                              {Number(t.has_cover) ? (
                                <img className="media-thumb track-thumb" src={assetUrl(`/api/tracks/${t.id}/cover`)} alt="" loading="lazy"
                                  onError={(e) => { e.currentTarget.style.display = 'none' }} />
                              ) : <span className="media-thumb track-thumb track-thumb-empty" aria-hidden="true" title="无封面" />}
                              <div className="track-cell-body">
                                <span className="track-title" title={t.title || t.rel_path}>{t.title || t.rel_path?.split('/').pop()}</span>
                                <span className="media-badges">
                                  {trackBadges(t).map(([label, kind], i) => <em key={i} className={`media-badge ${kind}`} title={label}>{label}</em>)}
                                </span>
                                <small>{t.rel_path}</small>
                              </div>
                            </div>
                          </td>
                          <td>{t.artist}</td><td>{t.album}</td><td>{t.year}</td><td>{t.format}</td><td>{duration(t.duration)}</td>
                          <td className="col-lyric">{lyricBadge(t)}</td>
                        </tr>
                      )
                    }
                    if (mediaTab === 'movie') {
                      return (
                        <tr key={t.id} className={`row-status-${rowStatus[t.id] || (t.scraped ? 'green' : 'red')}${detail?.id === t.id ? ' active' : ''}`} onClick={(e) => handleRowSelect(e, t.id, () => openTrack(t.id))} onContextMenu={(e) => openItemMenu(e, t)} title={rowStatus[t.id] === 'yellow' ? '存在命名问题或缺集（Shift + 点击可连续多选）' : '查看条目元数据（Shift + 点击可连续多选）'}>
                          {videoBatchMode && (
                            <td className="tree-cell" onClick={(e) => e.stopPropagation()}>
                              <input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => toggle(t.id)} />
                            </td>
                          )}
                          <td className="title-cell">
                            {(t.has_poster || t.poster_path) && <img className="media-thumb" src={assetUrl(`/api/media/${t.id}/poster`)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />}
                            {Number(t.locked) ? <span className="media-lock" title={t.lock_reason || '已锁定，整理/刮削/删除会跳过'}><Icon name="lock" size={12} /></span> : null}
                            {t.title}
                            {!!mediaBadges(t).length && <span className="media-badges">{mediaBadges(t).map(([label, kind], i) => <em key={i} className={`media-badge ${kind}`} title={label}>{label}</em>)}</span>}
                            {(t.sample_path || t.media_key) && (
                              <small title={t.sample_path || t.media_key}>{t.sample_path || t.media_key}</small>
                            )}
                          </td>
                          <td>{t.year || '-'}</td><td><RatingCell item={t} /></td>
                          <td className="col-res">{t.resolution || '-'}</td><td className="col-fmt">{t.format || '-'}</td>
                        </tr>
                      )
                    }
                    const tree = tvTrees[t.id] || []
                    const showOpen = !!expandedShows[t.id]
                    return (
                      <React.Fragment key={t.id}>
                        <tr className={`tree-show row-status-${rowStatus[t.id] || (t.scraped ? 'green' : 'red')}${detail?.id === t.id ? ' active' : ''}`} onClick={(e) => handleRowSelect(e, t.id, () => { setTvStack([]); openTrack(t.id) })} onContextMenu={(e) => openItemMenu(e, t)} title="点击查看节目元数据（Shift + 点击可连续多选），右键更多操作">
                          <td className="tree-cell" onClick={(e) => e.stopPropagation()}>
                            {videoBatchMode && <input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => toggle(t.id)} />}
                            <button className={`tree-toggle${showOpen ? ' open' : ''}`} onClick={(e) => { e.stopPropagation(); toggleShow(t.id) }} title={showOpen ? '收起季与分集' : '展开季与分集'}>▶</button>
                          </td>
                          <td className="title-cell tree-show-cell">
                            {(t.has_poster || t.poster_path) && <img className="media-thumb" src={assetUrl(`/api/media/${t.id}/poster`)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />}
                            {Number(t.locked) ? <span className="media-lock" title={t.lock_reason || '已锁定，整理/刮削/删除会跳过'}><Icon name="lock" size={12} /></span> : null}
                            {t.title}
                            {(t.episode_path || t.media_key) && (
                              <small title={t.episode_path || t.media_key}>{t.episode_path || t.media_key}</small>
                            )}
                          </td>
                          <td>{t.year || '-'}</td>
                          <td>{t.season_count || 0} 季 · {t.episode_count || 0} 集</td>
                          <td><RatingCell item={t} /></td>
                        </tr>
                        {showOpen && tree.map((season) => {
                          const seasonKey = `${t.id}:${season.id}`
                          const seasonOpen = !!expandedSeasons[seasonKey]
                          return (
                            <React.Fragment key={season.id ?? `missing-${season.season_number}`}>
                              <tr className={`tree-season${season.missing ? ' tree-missing' : ''}${tvStack[tvStack.length - 1]?.type === 'season' && tvStack[tvStack.length - 1]?.id === season.id ? ' active' : ''}`}
                                onClick={() => { if (!season.missing) openTvSeason(t.id, season) }} title={season.missing ? `本季缺失 ${season.missing_count || 0} 集` : '点击查看季信息'}>
                                <td className="tree-cell" />
                                <td className="title-cell tree-season-cell">
                                  <button className={`tree-toggle${season.missing || season.missing_count ? ' tree-toggle-missing' : ''}${seasonOpen ? ' open' : ''}`} onClick={(e) => { e.stopPropagation(); toggleSeason(seasonKey) }} title={season.missing ? `本季缺失 ${season.missing_count || 0} 集，点击展开缺失清单` : (season.missing_count ? `本季缺 ${season.missing_count} 集，点击展开` : (seasonOpen ? '收起本季分集' : '展开本季分集'))}>▶</button>
                                  {seasonLabel(season.season_number)}
                                </td>
                                <td>{season.air_date || '-'}</td>
                                <td>{season.episode_count || 0} 集{season.missing_count ? <span className="missing-count"> · 缺 {season.missing_count}</span> : null}</td>
                                <td />
                              </tr>
                              {seasonOpen && (season.episodes || []).map((ep) => (
                                <tr className={`tree-episode${ep.missing ? ' tree-missing' : ''}${tvStack[tvStack.length - 1]?.type === 'episode' && tvStack[tvStack.length - 1]?.id === ep.id ? ' active' : ''}`}
                                  key={ep.id ?? `missing-${season.season_number}-${ep.episode_number}`}
                                  onClick={() => { if (!ep.missing) openTvEpisode(t.id, season.id, ep.id) }}
                                  title={ep.missing ? '本地缺失此集' : '点击查看分集信息'}>
                                  <td className="tree-cell" />
                                  <td className="title-cell tree-episode-cell">
                                    {ep.title || (ep.missing ? '缺失' : (ep.episode_number ? `第 ${ep.episode_number} 集` : episodeFileName(ep.rel_path)))}
                                    {!ep.missing && !!episodeBadges(ep).length && (
                                      <span className="media-badges episode-badges">
                                        {episodeBadges(ep).map(([label, kind], i) => <em key={i} className={`media-badge ${kind}`} title={label}>{label}</em>)}
                                      </span>
                                    )}
                                    {!!ep.rel_path && <small title={ep.rel_path}>{ep.rel_path}</small>}
                                  </td>
                                  <td>{ep.air_date || '-'}</td>
                                  <td>{`S${String(ep.season_number || 0).padStart(2, '0')}E${ep.episode_number ? String(ep.episode_number).padStart(2, '0') : '??'}`}</td>
                                  {/* 分集没有 TMDB 评分：这里不再塞文件路径，也不出现评分图标 */}
                                  <td className="col-rating">{ep.missing ? <span className="missing-count">缺失</span> : null}</td>
                                </tr>
                              ))}
                            </React.Fragment>
                          )
                        })}
                      </React.Fragment>
                    )
                  })}
                  {(() => {
                    const span = isMusic ? 7 : mediaTab === 'tv' ? 5 : (videoBatchMode ? 6 : 5)
                    if (listError) return (
                      <tr><td colSpan={span} className="empty">
                        <div className="state-block error-state">
                          <span>列表加载失败：{listError}</span>
                          <button className="btn subtle small-btn" onClick={() => loadTracks().catch(() => {})}>重新加载</button>
                        </div>
                      </td></tr>
                    )
                    if (listLoading && !result.items.length) return (
                      <>{Array.from({ length: 13 }, (_, i) => (
                        <tr key={`sk-${i}`} className="skeleton-row">
                          {Array.from({ length: span }, (_, c) => <td key={c}><span className="skeleton sk-title" /></td>)}
                        </tr>
                      ))}</>
                    )
                    if (!result.items.length) {
                      const filtered = !!(selection.q || selection.year || selection.scraped || selection.artist || selection.album || selection.genre || selection.source_id)
                      return (
                        <tr><td colSpan={span} className="empty">
                          <div className="state-block empty-state">
                            <strong>{filtered ? '没有符合条件的条目' : `还没有${isMusic ? '音乐' : (mediaTab === 'movie' ? '电影' : '节目')}`}</strong>
                            <span>{filtered ? '换个关键词，或清除筛选后重试。' : '先在左侧添加目录并扫描，索引建立后这里会显示条目。'}</span>
                            {filtered
                              ? <button className="btn subtle small-btn" onClick={() => setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '', status: '', locked: '', lyrics: '' })}>清除筛选</button>
                              : <button className="btn subtle small-btn" onClick={scan}>扫描目录</button>}
                          </div>
                        </td></tr>
                      )
                    }
                    return null
                  })()}
                </tbody>
              </table>
            </div>
            <div className="pager">
              <span className="muted small">共 {result.total} {isMusic ? '首' : (mediaTab === 'movie' ? '部' : '部节目')} · 已全部展示</span>
            </div>
              </>
            )}
          </div>
          {/* 竖屏常驻操作条：选中条目后不必划回顶部找「刮削」 */}
          {!isMusic && (
            <div className="mobile-actions">
              <button className="btn subtle" disabled={!detail} onClick={() => setModal('videoscrape')}>刮削此片</button>
              <button className="btn subtle" disabled={!detail} onClick={() => detail && checkNaming(detail.id)}>检查命名</button>
              {videoBatchMode && (
                <button className="btn" disabled={!selectedIds.length} onClick={batchScrapeSelected}>刮削选中 ({selectedIds.length})</button>
              )}
            </div>
          )}
        {/* 右下角通知区：结果提示与命名提示从下往上堆叠，互不遮挡 */}
        <div className="notice-stack">
          {toasts.map((t) => (
            <div key={t.id} className="toast" role="status" onClick={() => dismissToast(t.id)}>
              <span className="toast-text">{t.text}</span>
              <button className="icon-btn" title="关闭"
                onClick={(e) => { e.stopPropagation(); dismissToast(t.id) }}>×</button>
            </div>
          ))}

          {namingNotice && (
            <NamingNotice info={namingNotice}
              onOpen={() => {
                // 通知可能来自旧快照（期间文件已被整理），点开前重新检查，避免「提示要整理、点开说不用」。
                const mediaId = namingNotice.media_id
                closeNamingNotice()
                checkNaming(mediaId)
              }}
              onClose={closeNamingNotice} />
          )}

        </div>

        </main>

        <aside className="detail" aria-label="属性抽屉">
          {detail && (
            <button className="detail-close icon-btn" title="关闭属性抽屉（Esc）" aria-label="关闭属性抽屉"
              onClick={() => { setDetail(null); setTvStack([]); setVideoDetailTab('info') }}>×</button>
          )}
          {!detail ? (
            <div className="empty-detail">从中间列表选择{isMusic ? '一首歌' : '一个条目'}查看元数据</div>
          ) : isMusic ? (
            <>
              <div className="detail-head">
                <div className="cover-box">
                  {detail.cover_path ? <img src={`/api/tracks/${detail.id}/cover`} alt="封面" /> : <div className="no-cover">无封面</div>}
                </div>
                <div><h2>{detail.title}</h2><p className="muted">{detail.artist} · {detail.album}</p></div>
              </div>
              <div className="detail-status-row">
                <span className={`status-chip ${trackGaps.length ? 'warn' : 'ok'}`}
                  title={trackGaps.length ? `待补：${trackGaps.join('、')}` : '核心字段与封面齐全'}>
                  {trackGaps.length ? `待补：${trackGaps.join('、')}` : '元数据完整'}
                </span>
              </div>
              {!!sourceTagGaps.length && (
                <p className="muted small detail-source-note">
                  源标签本身缺少{sourceTagGaps.join('、')}，属于音乐来源问题，不影响条目状态。
                </p>
              )}
              <div className="detail-scroll">
                <div className="section-head">元数据</div>
                <div className="form-grid">
                  {Object.entries(FIELD_LABELS).filter(([k]) => k !== 'lyrics').map(([key, label]) => (
                    <label key={key}><span>{label}</span><input value={form[key] || ''} onChange={(e) => setForm({ ...form, [key]: e.target.value })} /></label>
                  ))}
                </div>
                <div className="section-head">歌词</div>
                <textarea value={form.lyrics || ''} onChange={(e) => setForm({ ...form, lyrics: e.target.value })} placeholder="内嵌歌词" />
                <div className="section-head">文件信息</div>
                <div className="file-info">
                  <div><span>路径</span><b>{detail.path}</b></div>
                  <div><span>大小</span><b>{(detail.size / 1024 / 1024).toFixed(2)} MB</b></div>
                  <div><span>格式</span><b>{detail.file_info?.format || detail.format}</b></div>
                  <div><span>码率</span><b>{detail.file_info?.bitrate || '-'} kbps</b></div>
                  <div><span>采样率</span><b>{detail.file_info?.sample_rate || '-'} Hz</b></div>
                  <div><span>标签类型</span><b>{detail.file_info?.tag_type || '-'}</b></div>
                </div>
              </div>
              <div className="detail-actions">
                <button className="btn" onClick={saveDetail}>保存修改</button>
                <button className="btn subtle" onClick={() => setModal('scrape')}>刮削此曲</button>
              </div>
            </>
          ) : tvStack.length ? (
            <TvNodeDetail
              node={tvStack[tvStack.length - 1]}
              refreshKey={tvNodeVersion}
              onBack={backTvNode}
              onOpenShow={() => openShowFromNode(tvStack[tvStack.length - 1]?.showId || detail.id)}
              onOpenEpisode={(episodeId) => {
                const top = tvStack[tvStack.length - 1]
                openTvEpisode(top.showId, top.type === 'season' ? top.id : top.seasonId, episodeId)
              }}
            />
          ) : (
            <>
              <div className="detail-head">
                <div className="cover-box">
                  {(detail.poster_path || detail.has_poster)
                    ? <img src={assetUrl(`/api/media/${detail.id}/poster`)} alt="海报" onError={(e) => { e.currentTarget.style.display = 'none' }} />
                    : <div className="no-cover">无海报</div>}
                </div>
                <div className="detail-title-block">
                  <h2>{detail.title}</h2>
                  <p className="muted">{detail.year || '年份未知'} · {mediaTab === 'movie' ? '电影' : '节目'}{detail.certification ? ` · ${detail.certification}` : ''}</p>
                  {(Number(detail.locked) || detail.lock_reason || lockError) && (
                    <p className={`lock-state${lockError ? ' error' : ''}`}>
                      {lockError
                        ? `未锁定 · ${lockError}`
                        : Number(detail.locked)
                          ? `已锁定 · ${detail.lock_reason || '刮削完整'}`
                          : `未锁定 · ${detail.lock_reason}`}
                    </p>
                  )}
                  <div className="detail-score">
                    {Number(detail.imdb_rating) > 0 && (
                      <a className="score-item" target="_blank" rel="noreferrer" title="IMDb 评分"
                        href={`https://www.imdb.com/title/${detail.imdb_id || ''}/`}>
                        <BrandIcon name="imdb" alt="IMDb" className="score-logo"
                          fallback={<span className="score-source score-imdb">IMDb</span>} />
                        <strong>{formatRating(detail.imdb_rating, '—')}</strong>
                        {!!detail.imdb_votes && <small>{Number(detail.imdb_votes).toLocaleString()}</small>}
                      </a>
                    )}
                    {Number(detail.rotten_tomatoes) > 0 && (
                      <span className="score-item" title="烂番茄新鲜度">
                        <BrandIcon name="rt" alt="Rotten Tomatoes" className="score-logo"
                          fallback={<span className="score-source score-rt">RT</span>} />
                        <strong>{detail.rotten_tomatoes}%</strong>
                      </span>
                    )}
                    {Number(detail.metacritic) > 0 && (
                      <span className="score-item" title="Metacritic 媒体评分">
                        <span className="score-source score-mc">MC</span>
                        <strong>{detail.metacritic}</strong>
                      </span>
                    )}
                    {Number(detail.rating) > 0 && (
                      <a className="score-item" target="_blank" rel="noreferrer" title="The Movie Database 评分"
                        href={`https://www.themoviedb.org/${mediaTab === 'movie' ? 'movie' : 'tv'}/${detail.tmdb_id || ''}`}>
                        <BrandIcon name="tmdb" alt="TMDB" className="score-logo"
                          fallback={<span className="score-source score-tmdb">TMDB</span>} />
                        <strong>{formatRating(detail.rating, '—')}</strong>
                        {!!detail.votes && <small>{Number(detail.votes).toLocaleString()}</small>}
                      </a>
                    )}
                  </div>
                </div>
                <button type="button"
                  className={`lock-chip${Number(detail.locked) ? ' locked' : ''}`}
                  title={Number(detail.locked) ? '点击解锁' : '点击锁定（需满足完整性条件）'}
                  onClick={toggleLock}>
                  <Icon name={Number(detail.locked) ? 'lock' : 'unlock'} size={14} />
                  {Number(detail.locked) ? '已锁定' : '未锁定'}
                </button>
              </div>
              <div className="video-tabs">
                {[['info', '影片信息'], ['cast', '演员'], ['themes', '主题曲'], ['files', '视频文件'], ['art', '艺术图']].map(([k, label]) => (
                  <button key={k} className={`video-tab${videoDetailTab === k ? ' active' : ''}`}
                    onClick={() => setVideoDetailTab(k)}>{label}</button>
                ))}
              </div>
              <div className="detail-scroll">
                {videoDetailTab === 'info' && (
                  <>
                    <div className="section-head">简介</div>
                    {overviewEditing ? (
                      <textarea className="detail-overview" rows="4" autoFocus
                        value={form.overview || ''}
                        onChange={(e) => setForm({ ...form, overview: e.target.value })}
                        onBlur={() => setOverviewEditing(false)} />
                    ) : (
                      <div className="detail-overview detail-overview-text" title="点击编辑简介"
                        onClick={() => setOverviewEditing(true)}>{detail.overview || '暂无简介'}</div>
                    )}
                    <div className="section-head">元数据（仅列出可编辑字段，保存后自动锁定）</div>
                    <div className="form-grid">
                      {editableVideoKeys(mediaTab).map((k) => (
                        <label key={k}><span>{VIDEO_EDIT_LABELS[k] || k}</span>
                          <input value={form[k] ?? detail[k] ?? ''}
                            onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
                        </label>
                      ))}
                    </div>
                    {mediaTab === 'tv' && (
                      <div className="info-links">
                        {detail.imdb_id && <a target="_blank" rel="noreferrer" href={`https://www.imdb.com/title/${detail.imdb_id}/`}>IMDb ↗</a>}
                        {detail.tmdb_id && <a target="_blank" rel="noreferrer" href={`https://www.themoviedb.org/tv/${detail.tmdb_id}`}>TMDB ↗</a>}
                      </div>
                    )}
                  </>
                )}

                {videoDetailTab === 'cast' && (
                  <>
                    <CreditTable groups={[
                      { title: '导演', rows: directorRows },
                      { title: '编剧', rows: writerRows },
                      { title: '制片', rows: producerRows },
                      { title: '演员', rows: castRows },
                    ]} />
                    {!detailCredits.length && <p className="muted small">暂无演职员信息，刮削后可显示</p>}
                  </>
                )}

                {videoDetailTab === 'themes' && (
                  <div className="theme-list">
                    <div className="theme-list-head">
                      <span className="muted small">
                        {themesLoading ? '加载中…'
                          : themes?.source === 'bangumi' ? '来源 Bangumi'
                          : themes?.source === 'jikan' ? '来源 MAL'
                          : '暂无数据'}
                      </span>
                      <div className="theme-head-actions">
                        <button className="btn subtle small-btn" disabled={themesAudioBusy} onClick={downloadThemesAudio}>
                          {themesAudioBusy ? '下载中…' : '下载主题曲（Emby 可播放）'}
                        </button>
                        <button className="btn subtle small-btn" disabled={themesScraping} onClick={scrapeThemes}>
                          {themesScraping ? '刮削中…' : ((themes?.items || []).length ? '重新刮削' : '刮削主题曲')}
                        </button>
                      </div>
                    </div>
                    <p className="muted small theme-audio-hint">
                      首首保存到节目根目录 <code>theme.mp3</code>，Emby 浏览时自动播放；多首保存到 <code>theme-music/</code>。
                    </p>
                    {(() => {
                      const items = themes?.items || []
                      if (!items.length) {
                        return <p className="muted small">暂无主题曲。动漫类节目可点「刮削主题曲」获取；真人剧暂无公开数据源。</p>
                      }
                      const meta = { op: ['片头曲', 'OP'], ed: ['片尾曲', 'ED'], in: ['插入曲', 'IN'], theme: ['主题歌', 'TM'] }
                      const groups = []
                      for (const it of items) {
                        const m = meta[it.kind] || [it.kind || '主题歌', 'TM']
                        const last = groups[groups.length - 1]
                        if (!last || last.kind !== it.kind) groups.push({ kind: it.kind, label: m[0], prefix: m[1], items: [] })
                        groups[groups.length - 1].items.push(it)
                      }
                      return groups.map((g) => (
                        <div key={g.kind} className="theme-group">
                          <div className="theme-group-title">{g.label}</div>
                          {g.items.map((it) => (
                            <div key={it.id} className="theme-item">
                              <span className={`theme-tag theme-tag-${it.kind || 'theme'}`}>{g.prefix}{it.order_no || 1}</span>
                              <div className="theme-item-text">
                                <div className="theme-song">{it.song || '（未知曲名）'}</div>
                                {it.artist ? <div className="theme-artist">{it.artist}</div> : null}
                              </div>
                              <div className="theme-audio">
                                {it.local_path ? (
                                  <audio controls preload="none" src={api.themeAudioUrl(detail.id, it.id)} />
                                ) : (
                                  <span className="muted small">未下载</span>
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                      ))
                    })()}
                  </div>
                )}

                {videoDetailTab === 'files' && (
                  <>
                    <div className="section-head">{mediaTab === 'movie' ? '视频文件' : '季与单集'}</div>
                    <div className="detail-file-list">
                      {(detail.files || []).map((f) => <FileDetailCard key={`f${f.id}`} f={f} onOpenPath={openFilePath} />)}
                      {(detail.episodes || []).slice(0, 500).map((e) => (
                        <FileDetailCard key={`e${e.id}`} f={e}
                          episodeLabel={`S${String(e.season_number || 0).padStart(2, '0')}E${String(e.episode_number || 0).padStart(2, '0')} · ${e.title || episodeFileName(e.rel_path)}`}
                          onOpenPath={openFilePath} />
                      ))}
                      {!(detail.files || []).length && !(detail.episodes || []).length && <p className="muted small">暂无文件</p>}
                    </div>
                  </>
                )}

                {videoDetailTab === 'art' && (
                  <div className="detail-art-grid">
                    {detail.poster_path && <figure><img src={assetUrl(`/api/media/${detail.id}/poster`)} alt="海报" /><figcaption>海报</figcaption></figure>}
                    {(detail.images || []).map((im) => (
                      <figure key={im.id}>
                        <img src={assetUrl(`/api/media/${detail.id}/image/${im.id}`)} loading="lazy"
                          alt={im.image_type || '图片'} />
                        <figcaption>{{ poster: '海报', fanart: '背景图', banner: '横幅', thumb: '分集剧照', other: '图片' }[im.image_type] || im.image_type || '图片'}</figcaption>
                      </figure>
                    ))}
                    {!detail.poster_path && !(detail.images || []).length && <p className="muted small">暂无图片，刮削后可显示</p>}
                  </div>
                )}

              </div>
              <div className="detail-actions">
                {videoDirty ? <>
                  <button className="btn" onClick={saveVideoDetail}>保存修改</button>
                  <button className="btn subtle" onClick={() => setForm({ ...detail })}>撤销修改</button>
                </> : null}
              </div>
            </>
          )}
          {/* 任务中心：跟在详情侧，最多 3 条；完整历史在「设置 → 任务记录」。 */}
          {taskDock}
        </aside>
      </div>
        )}
      </div>

      {/* 下载整理是全屏页，没有详情栏承载任务中心，这里补一个右下角浮层。 */}
      {view === 'ingest' && taskDock && (
        <div className="ingest-task-dock">{taskDock}</div>
      )}

      {modal === 'batch' && <BatchModal ids={selectedIds} settings={settings} onClose={() => setModal('')} onStarted={startTask} />}
      {modal === 'scrape' && <ScrapeModal track={detail} ids={selectedIds} onClose={() => setModal('')} onStarted={startTask} onDone={afterTask} />}
      {modal === 'organize' && <OrganizeModal ids={selectedIds} sourceId={selection.source_id ? Number(selection.source_id) : null} settings={settings} sources={sources} onClose={() => setModal('')} onStarted={startTask} onDone={afterTask} />}
      {modal === 'settings' && <SettingsModal settings={settings} initialTab={settingsTab}
        onClose={() => { setModal(''); setSettingsTab('') }}
        onSaved={(s) => { setSettings(s); loadBase() }} onThemeChange={changeTheme} onChanged={afterTask}
        sources={sources} onSourcesChanged={loadBase} onTask={startTask} />}
      {modal === 'markscraped' && <MarkScrapedModal ids={selectedIds} onClose={() => setModal('')} onDone={afterTask} />}
      {modal === 'delete' && <DeleteModal tracks={result.items.filter((t) => selectedIds.includes(t.id))} onClose={() => setModal('')} onConfirm={deleteIds} />}
      {modal === 'duplicates' && <DuplicateModal onClose={() => setModal('')} onConfirm={deleteIds} />}
      {modal === 'playlists' && <PlaylistModal selectedIds={selectedIds} allTracks={result.items} onClose={() => setModal('')} onPlay={playQueue} onStarted={startTask} />}
      {modal === 'videoBatch' && <VideoBatchModal ids={selectedIds} onClose={() => setModal('')} onDone={afterTask} />}
      {modal === 'videoduplicates' && <VideoDuplicateModal mediaType={mediaTab}
        onClose={() => setModal('')} onConfirm={deleteVideoDuplicates} />}
      {modal === 'episodeaudit' && <EpisodeAuditModal
        onClose={() => setModal('')} onStarted={startTask} />}
      {modal === 'ingest' && <IngestModal
        onClose={() => { setReturnToIngest(false); ingestScrollRef.current = null; setModal('') }}
        startTask={startTask} onScrape={openIngestScrape}
        scrollStateRef={ingestScrollRef} refreshTick={refreshTick} />}
      {modal === 'videoscrape' && detail && <VideoScrapeModal key={detail.id} media={detail}
        settings={settings} onStarted={(id) => {
          const linked = ingestScrapeItemRef.current
          startTask(id, { mediaId: detail.id, ingestItemId: linked?.itemId || null })
          setToast('已开始刮削，进度见右下角')
        }}
        onPrefsSaved={(s) => setSettings(s)}
        onClose={() => {
          const back = returnToIngest
          setReturnToIngest(false)
          if (!back) ingestScrapeItemRef.current = null
          setModal('')
          if (back) setView('ingest')
        }} onDone={afterTask}
        deferOrganize={!!returnToIngest}
        onScraped={(payload) => {
          const linked = ingestScrapeItemRef.current
          if (!linked?.itemId) return
          api.ingestUpdateItem(linked.itemId, payload)
            .then(() => afterTask())
            .catch((e) => setToast(`比对结果回填失败：${e.message}`))
        }}
        onCompare={(externalId, prefetched) => setTvCompare({ externalId: externalId || '', prefetched })} />}
      {tvCompare && detail && <TvCompareModal media={detail} initialExternalId={tvCompare.externalId}
        initialData={tvCompare.prefetched}
        onClose={() => setTvCompare(null)} onDone={afterTask} />}
      {namingPrompt && <VideoNamingModal info={namingPrompt}
        onClose={() => setNamingPrompt(null)}
        onDone={(res) => { afterTask(); setToast(res?.message || '已按规则整理') }} />}
      {contextMenu && (
        <div className="context-menu" role="menu" ref={menuRef}
          style={menuPos
            ? { left: menuPos.left, top: menuPos.top }
            : { visibility: 'hidden', left: 0, top: 0 }}
          onMouseDown={(e) => e.stopPropagation()}>
          <div className="context-menu-title" title={contextMenu.item.title}>{contextMenu.item.title}</div>
          <button role="menuitem" onClick={() => runMediaMenuAction('scrape')}>刮削此{mediaTab === 'movie' ? '电影' : '节目'}</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('auto')}>自动刮削此{mediaTab === 'movie' ? '电影' : '节目'}</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('refresh')}>更新选定{mediaTab === 'movie' ? '电影' : '节目'}</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('embyrefresh')}>在 Emby 中刷新此{mediaTab === 'movie' ? '电影' : '节目'}</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('openfolder')}>打开{mediaTab === 'movie' ? '电影' : '节目'}媒体根目录</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('openfilefolder')}>打开视频文件所在目录</button>
          <div className="context-menu-sep" />
          <button role="menuitem" onClick={() => runMediaMenuAction('cast')}>补齐{mediaTab === 'movie' ? '电影' : '节目'}演员照片</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('art')}>补齐{mediaTab === 'movie' ? '电影' : '节目'}艺术图</button>
          <button role="menuitem" onClick={() => runMediaMenuAction('themes')}>刮削主题曲</button>
          <div className="context-menu-sep" />
          <button role="menuitem" className="danger" onClick={() => runMediaMenuAction('delete')}>删除选定{mediaTab === 'movie' ? '电影' : '节目'}</button>
        </div>
      )}
      {mediaDeleteTarget && (
        <Modal title={`删除选定${mediaTab === 'movie' ? '电影' : '节目'}`} onClose={() => setMediaDeleteTarget(null)}>
          <div className="danger-banner">
            <strong>确定删除「{mediaDeleteTarget.title}」？</strong>
            <span>对应目录（或索引文件）会移入系统废纸篓，数据库条目同步删除；废纸篓中可恢复。</span>
          </div>
          <div className="modal-actions">
            <button className="btn danger" autoFocus onClick={confirmMediaDelete}>确认删除</button>
            <button className="btn subtle" onClick={() => setMediaDeleteTarget(null)}>取消</button>
          </div>
        </Modal>
      )}
      {taskRestore}
      {queue.length > 0 && <Player queue={queue} index={queueIndex} onIndexChange={setQueueIndex} onQueueChange={(nq, ni) => { setQueue(nq); setQueueIndex(Math.max(0, ni)) }} />}
    </div>
  )
}

export default App
