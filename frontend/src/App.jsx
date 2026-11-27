import React, { useEffect, useRef, useState } from 'react'
import { api, deleteConfirm } from './api'
import {
  FIELD_LABELS, Modal, TaskPanel, BatchModal, ScrapeModal, OrganizeModal,
  SettingsModal, DeleteModal, DuplicateModal, MarkScrapedModal, VideoScrapeModal,
  TvCompareModal, applyTheme,
} from './components'
import { Player, PlaylistModal } from './player'

const DEFAULT_PAGE_SIZE = 50
const PAGE_OPTIONS = [25, 50, 100, 200, 500, 0]

function duration(seconds) {
  if (!seconds) return '-'
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

const MEDIA_LABELS = { music: '音乐', movie: '电影', tv: '电视' }

function App() {
  const [sources, setSources] = useState([])
  const [filters, setFilters] = useState({})
  const [mediaFilters, setMediaFilters] = useState({})
  const [mediaTab, setMediaTab] = useState('music')
  const [settings, setSettings] = useState({})
  const [selection, setSelection] = useState({ source_id: '', artist: '', album: '', genre: '', q: '' })
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE)
  const [sort, setSort] = useState('title')
  const [order, setOrder] = useState('asc')
  const [result, setResult] = useState({ items: [], total: 0 })
  const [selectedIds, setSelectedIds] = useState([])
  const [detail, setDetail] = useState(null)
  const [form, setForm] = useState({})
  const [modal, setModal] = useState('')
  const [tvCompare, setTvCompare] = useState(null)  // { externalId } — 剧集比较窗口
  const [taskId, setTaskId] = useState(null)
  const [toast, setToast] = useState('')
  const [queue, setQueue] = useState([])
  const [queueIndex, setQueueIndex] = useState(0)
  const [expandedShows, setExpandedShows] = useState({})
  const [expandedSeasons, setExpandedSeasons] = useState({})
  const [tvTrees, setTvTrees] = useState({})
  const [videoEditMode, setVideoEditMode] = useState(false)
  const [videoDetailTab, setVideoDetailTab] = useState('info')  // info|cast|files|art|trailer
  const [trailers, setTrailers] = useState([])

  const playQueue = (tracks, start = 0) => {
    if (!tracks?.length) return
    setQueue(tracks); setQueueIndex(start)
  }

  const loadBase = async () => {
    const [s, f, cfg, mFilterMovie, mFilterTv] = await Promise.all([
      api.sources(), api.filters(), api.settings(),
      api.mediaFilters('movie').catch(() => ({})), api.mediaFilters('tv').catch(() => ({})),
    ])
    setSources(s); setFilters(f); setSettings(cfg)
    setMediaFilters({ movie: mFilterMovie, tv: mFilterTv })
  }
  const loadTracks = async (nextPage = page) => {
    const params = Object.fromEntries(Object.entries(selection).filter(([, v]) => v))
    const data = mediaTab === 'music'
      ? await api.tracks({ ...params, page: nextPage, size: pageSize, sort, order })
      : await api.mediaList(mediaTab, { ...params, page: nextPage, size: pageSize, sort, order })
    setResult(data); setPage(nextPage)
  }

  const toggleSort = (key) => {
    if (sort === key) {
      setOrder((prev) => prev === 'asc' ? 'desc' : 'asc')
    } else {
      setSort(key); setOrder('asc')
    }
  }
  const sortMark = (key) => sort === key ? (order === 'asc' ? ' ↑' : ' ↓') : ''

  // 电视：剧集 → 季 → 分集三级展开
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
      startTask(res.task_id)
    } catch (e) { setToast(e.message) }
  }

  // 左侧筛选收拢为顶部单一按钮：点击展开浮层，选项变化时自动关闭
  const [filterOpen, setFilterOpen] = useState(false)
  const filterRef = useRef(null)
  const FILTER_KEYS = mediaTab === 'music'
    ? ['artist', 'album', 'genre', 'year', 'scraped']
    : ['year', 'scraped']
  const activeFilterCount = FILTER_KEYS.filter((k) => selection[k]).length
  useEffect(() => {
    if (!filterOpen) return
    const onDown = (e) => { if (filterRef.current && !filterRef.current.contains(e.target)) setFilterOpen(false) }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [filterOpen])

  useEffect(() => { loadBase().catch((e) => setToast(e.message)) }, [])
  useEffect(() => {
    setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '' })
    setSelectedIds([]); setDetail(null); setForm({})
    setExpandedShows({}); setExpandedSeasons({}); setTvTrees({})
    setVideoEditMode(false); setVideoDetailTab('info')
  }, [mediaTab])
  useEffect(() => { loadTracks(1).catch((e) => setToast(e.message)) }, [selection, pageSize, sort, order, mediaTab])

  // 主题：light / dark / system（随系统媒体查询变化实时切换）
  useEffect(() => {
    const mode = settings.theme || 'system'
    applyTheme(mode)
    if (mode !== 'system') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => applyTheme(mode)
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [settings.theme])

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
  const openTrack = async (id) => {
    const reqId = ++detailReqRef.current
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
        setVideoEditMode(false)
        setTrailers([])
        api.mediaTrailers(id).then((r) => {
          if (reqId === detailReqRef.current) setTrailers(r.trailers || [])
        }).catch(() => {})
      }
    } catch (e) { if (reqId === detailReqRef.current) setToast(e.message) }
  }

  const startTask = (id) => {
    setTaskId(id)
  }
  // 统一的删除入口：勾选「下次不再提醒」后直接执行，否则由弹窗确认后再调用
  const deleteIds = async (ids) => {
    if (!ids?.length) return
    try {
      const res = await api.deleteTracks({ ids })
      setModal('')
      setSelectedIds([])
      startTask(res.task_id)
    } catch (e) { setToast(e.message) }
  }
  const requestDelete = () => {
    if (!selectedIds.length) return
    if (deleteConfirm.shouldSkip()) deleteIds(selectedIds)
    else setModal('delete')
  }
  const afterTask = async () => {
    await loadBase()
    await loadTracks(page)
    if (detail) await openTrack(detail.id)
  }

  // 自动刮削无需配置弹窗：直接用默认参数启动，进度由右下角任务浮层展示。
  // 不传 fetch_lyrics，让后端读取设置里的「刮削时抓取歌词」全局开关。
  const autoScrape = async () => {
    try {
      const res = await api.autoScrape({ options: {} })
      setToast('已启动自动刮削，正在处理全部未刮削曲目…')
      startTask(res.task_id)
    } catch (e) { setToast(e.message) }
  }

  // 影视：自动刮削（决策 3B：低分跳过；进度由任务浮层展示，无弹窗）
  const videoAuto = async () => {
    try {
      const res = await api.videoAutoScrape({ media_type: mediaTab })
      setToast('已启动影视自动刮削，正在处理未刮削条目…')
      startTask(res.task_id)
    } catch (e) { setToast(e.message) }
  }

  // 影视：手动保存详情字段（写入 field_locks 保护）
  const saveVideoDetail = async () => {
    if (!detail) return
    const keys = ['title', 'original_title', 'year', 'overview', 'tagline', 'rating',
      'genres', 'countries', 'languages', 'studios', 'networks', 'status', 'runtime']
    const updates = {}
    keys.forEach((k) => {
      const v = form[k] ?? detail[k] ?? ''
      if (String(v) !== String(detail[k] ?? '')) updates[k] = v
    })
    if (!Object.keys(updates).length) { setVideoEditMode(false); return }
    try {
      const res = await api.videoEdit(detail.id, updates)
      setToast(`已保存 ${res.updated.length} 个字段`)
      setVideoEditMode(false)
      await afterTask()
    } catch (e) { setToast(e.message) }
  }

  const addSource = async () => {
    let path = ''
    const label = MEDIA_LABELS[mediaTab]
    setToast(`请在系统弹出的窗口中选择${label}目录…`)
    try {
      const picked = await api.pickFolder(`选择${label}目录`)
      if (picked.path) {
        path = picked.path
        setToast('')
      } else if (picked.error) {
        setToast(`无法打开系统目录选择器：${picked.error}。请手动输入路径。`)
        path = window.prompt(`输入本地${label}目录的完整路径：`) || ''
      } else {
        setToast('')
        return
      }
    } catch (e) {
      setToast('')
      path = window.prompt(`输入本地${label}目录的完整路径：`) || ''
    }
    if (!path) return
    try {
      const res = await api.addSource({ path, media_type: mediaTab })
      startTask(res.task_id)
      await loadBase()
    } catch (e) { setToast(e.message) }
  }

  const scan = async () => {
    try {
      const res = await api.scan(selection.source_id ? Number(selection.source_id) : null)
      startTask(res.task_id)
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

  return (
    <div className="app">
      <header>
        <div className="brand"><span className="logo">EM</span><div><strong>Emby Media Manager</strong><small>本地媒体库 · 元数据工作台</small></div></div>
        <div className="media-tabs">
          {Object.entries(MEDIA_LABELS).map(([value, label]) => (
            <button key={value} className={`media-tab${mediaTab === value ? ' active' : ''}`} onClick={() => setMediaTab(value)}>{label}</button>
          ))}
        </div>
        <div className="header-actions">
          <div className="filter-anchor" ref={filterRef}>
            <button className={`btn subtle${activeFilterCount ? ' filter-active' : ''}`} onClick={() => setFilterOpen((v) => !v)}>
              筛选{activeFilterCount ? ` (${activeFilterCount})` : ''}
            </button>
            {filterOpen && (
              <div className="filter-popover">
                <div className="filter-popover-head"><strong>筛选条件</strong><button className="icon-btn" onClick={() => setFilterOpen(false)}>×</button></div>
                {isMusic && renderFilter('artist', '艺术家')}
                {isMusic && renderFilter('album', '专辑')}
                {isMusic && renderFilter('genre', '流派')}
                {renderFilter('year', '年份')}
                <div className="filter-group">
                  <div className="filter-title">刮削状态</div>
                  <select value={selection.scraped || ''} onChange={(e) => setSelection({ ...selection, scraped: e.target.value })}>
                    <option value="">全部</option>
                    {(currentFilters.scraped || []).map((f) => <option key={f.value} value={f.value}>{f.value === '1' ? '已刮削完整' : '未刮削'} ({f.count})</option>)}
                  </select>
                </div>
                <button className="btn subtle full" onClick={() => setSelection({ source_id: '', artist: '', album: '', genre: '', q: '', year: '', scraped: '' })}>清除筛选</button>
              </div>
            )}
          </div>
          <button className="btn" onClick={addSource}>+ 添加目录</button>
          <button className="btn subtle" onClick={scan}>扫描</button>
          <button className="btn subtle icon-only" title="设置" onClick={() => setModal('settings')}>⚙</button>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <div className="side-section">
            <div className="section-head">数据源</div>
            {visibleSources.length === 0 && <p className="muted small">还没有添加{MEDIA_LABELS[mediaTab]}目录</p>}
            {visibleSources.map((s) => (
              <div key={s.id} className={`source ${String(selection.source_id) === String(s.id) ? 'active' : ''}`}>
                <button onClick={() => setSelection({ ...selection, source_id: String(s.id) })}>
                  <span>{s.name}</span>
                  <small>
                    {(s.media_type || 'music') === 'music' ? `${s.track_count || 0} 首`
                      : (s.media_type === 'movie' ? `${s.movie_count || 0} 部` : `${s.episode_count || 0} 集`)}
                  </small>
                </button>
                <button className="icon-btn" title="移除数据源" onClick={() => {
                  if (window.confirm(`移除数据源「${s.name}」？不会删除磁盘文件。`)) api.deleteSource(s.id).then(loadBase)
                }}>×</button>
              </div>
            ))}
          </div>
          <div className="side-section muted small">
            索引 {result.total} {isMusic ? '首' : (mediaTab === 'movie' ? '部' : '部剧集')} · 本地处理，媒体文件不会上传
          </div>
        </aside>

        <main className="center">
          <div className="toolbar">
            <input className="search grow" placeholder={isMusic ? '搜索标题、艺术家、专辑或路径' : '搜索标题或简介'} value={selection.q} onChange={(e) => setSelection({ ...selection, q: e.target.value })} />
            {isMusic ? (
              <>
                <button className="btn subtle" onClick={() => setModal('playlists')}>歌单</button>
                <button className="btn subtle" disabled={!result.items.length} onClick={() => playQueue(result.items)}>播放列表</button>
                <button className="btn subtle" disabled={!selectedIds.length} onClick={() => setModal('batch')}>批量编辑 ({selectedIds.length})</button>
                <button className="btn subtle" disabled={!detail} onClick={() => setModal('scrape')}>刮削</button>
                <button className="btn" onClick={autoScrape}>自动刮削</button>
                <button className="btn subtle" disabled={!selectedIds.length} onClick={() => setModal('markscraped')}>刮削标记 ({selectedIds.length})</button>
                <button className="btn subtle" disabled={!selectedIds.length && !selection.source_id} onClick={() => setModal('organize')}>整理</button>
                <button className="btn subtle" onClick={() => setModal('duplicates')}>重复检测</button>
                <button className="btn danger" disabled={!selectedIds.length} onClick={requestDelete}>删除</button>
              </>
            ) : (
              <>
                <button className="btn subtle" onClick={() => loadTracks(1)}>刷新列表</button>
                <button className="btn" onClick={videoAuto}>自动刮削</button>
                <button className="btn subtle" disabled={!detail} onClick={() => setModal('videoscrape')}>刮削此片</button>
                {mediaTab === 'tv' && <>
                  <button className="btn subtle" onClick={regroupTv} title="按剧集目录重新聚合季与分集">重新归类</button>
                  <button className="btn subtle" onClick={expandAllTv}>展开全部</button>
                  <button className="btn subtle" onClick={collapseAllTv}>收起全部</button>
                </>}
                <span className="muted small">{mediaTab === 'tv' ? '点击剧集左侧箭头展开季与分集' : '选择影片后可搜索并写入元数据'}</span>
              </>
            )}
          </div>
          <div className="song-panel">
            <div className="table-wrap">
              <table>
                {isMusic ? (
                  <thead><tr>
                    <th><input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} /></th>
                    <th className="sortable" onClick={() => toggleSort('title')}>标题{sortMark('title')}</th>
                    <th className="sortable" onClick={() => toggleSort('artist')}>艺术家{sortMark('artist')}</th>
                    <th className="sortable" onClick={() => toggleSort('album')}>专辑{sortMark('album')}</th>
                    <th className="sortable" onClick={() => toggleSort('year')}>年份{sortMark('year')}</th>
                    <th className="sortable" onClick={() => toggleSort('format')}>格式{sortMark('format')}</th>
                    <th className="sortable" onClick={() => toggleSort('duration')}>时长{sortMark('duration')}</th>
                  </tr></thead>
                ) : mediaTab === 'movie' ? (
                  <thead><tr>
                    <th><input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} /></th>
                    <th className="sortable" onClick={() => toggleSort('title')}>标题{sortMark('title')}</th>
                    <th className="sortable" onClick={() => toggleSort('year')}>年份{sortMark('year')}</th>
                    <th className="sortable" onClick={() => toggleSort('rating')}>评分{sortMark('rating')}</th>
                    <th>分辨率</th><th>格式</th><th>文件</th>
                  </tr></thead>
                ) : (
                  <thead><tr>
                    <th><input type="checkbox" checked={!!result.items.length && selectedIds.length === result.items.length} onChange={toggleAll} /></th>
                    <th className="sortable" onClick={() => toggleSort('title')}>剧集{sortMark('title')}</th>
                    <th className="sortable" onClick={() => toggleSort('year')}>年份{sortMark('year')}</th>
                    <th>季/集</th>
                    <th className="sortable" onClick={() => toggleSort('rating')}>评分{sortMark('rating')}</th>
                    <th>分辨率</th><th>文件</th>
                  </tr></thead>
                )}
                <tbody>
                  {result.items.map((t) => {
                    if (isMusic) {
                      return (
                        <tr key={t.id} className={detail?.id === t.id ? 'active' : ''} onClick={() => openTrack(t.id)} onDoubleClick={() => playQueue(result.items, result.items.findIndex((x) => x.id === t.id))} title="双击播放">
                          <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => toggle(t.id)} /></td>
                          <td className="title-cell">{t.title}{!!t.scraped && <span className="scraped-badge" title="元数据已刮削完整，自动刮削会跳过">已刮削</span>}<small>{t.rel_path}</small></td>
                          <td>{t.artist}</td><td>{t.album}</td><td>{t.year}</td><td>{t.format}</td><td>{duration(t.duration)}</td>
                        </tr>
                      )
                    }
                    if (mediaTab === 'movie') {
                      return (
                        <tr key={t.id} className={detail?.id === t.id ? 'active' : ''} onClick={() => openTrack(t.id)} title="点击查看元数据">
                          <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => { toggle(t.id); openTrack(t.id) }} /></td>
                          <td className="title-cell">{!!t.poster_path && <img className="media-thumb" src={`/api/media/${t.id}/poster`} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />}{t.title}{!!t.scraped && <span className="scraped-badge" title="已刮削完整">已刮削</span>}<small>{t.sample_path || t.media_key}</small></td>
                          <td>{t.year || '-'}</td><td>{t.rating || '-'}</td><td>{t.resolution || '-'}</td><td>{t.format || '-'}</td><td>{t.movie_file_count || 0}</td>
                        </tr>
                      )
                    }
                    const tree = tvTrees[t.id] || []
                    const showOpen = !!expandedShows[t.id]
                    return (
                      <React.Fragment key={t.id}>
                        <tr className={`tree-show${detail?.id === t.id ? ' active' : ''}`} onClick={() => openTrack(t.id)} title="点击查看剧集元数据">
                          <td onClick={(e) => e.stopPropagation()}><input type="checkbox" checked={selectedIds.includes(t.id)} onChange={() => { toggle(t.id); openTrack(t.id) }} /></td>
                          <td className="title-cell tree-show-cell">
                            <button className={`tree-toggle${showOpen ? ' open' : ''}`} onClick={(e) => { e.stopPropagation(); toggleShow(t.id) }} title={showOpen ? '收起季与分集' : '展开季与分集'}>▶</button>
                            {!!t.poster_path && <img className="media-thumb" src={`/api/media/${t.id}/poster`} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />}
                            {t.title}{!!t.scraped && <span className="scraped-badge" title="已刮削完整">已刮削</span>}
                            <small>{t.episode_path || t.media_key}</small>
                          </td>
                          <td>{t.year || '-'}</td>
                          <td>{t.season_count || 0} 季 · {t.episode_count || 0} 集</td>
                          <td>{t.rating || '-'}</td>
                          <td>{t.resolution || '-'}</td>
                          <td>{t.episode_count || 0}</td>
                        </tr>
                        {showOpen && tree.map((season) => {
                          const seasonKey = `${t.id}:${season.id}`
                          const seasonOpen = !!expandedSeasons[seasonKey]
                          return (
                            <React.Fragment key={season.id}>
                              <tr className="tree-season" onClick={() => toggleSeason(seasonKey)} title="点击展开或收起本季分集">
                                <td />
                                <td className="title-cell tree-season-cell">
                                  <button className={`tree-toggle${seasonOpen ? ' open' : ''}`} onClick={(e) => { e.stopPropagation(); toggleSeason(seasonKey) }}>▶</button>
                                  第 {season.season_number} 季
                                </td>
                                <td>{String(season.air_date || '').slice(0, 4) || '-'}</td>
                                <td>{season.episode_count || 0} 集</td>
                                <td colSpan="3" />
                              </tr>
                              {seasonOpen && (season.episodes || []).map((ep) => (
                                <tr className="tree-episode" key={ep.id} onClick={() => openTrack(t.id)} title="点击查看所属剧集">
                                  <td />
                                  <td className="title-cell tree-episode-cell">
                                    <span className="episode-badge">E{String(ep.episode_number || 0).padStart(2, '0')}</span>
                                    {ep.title || ep.rel_path}
                                  </td>
                                  <td>-</td>
                                  <td>S{ep.season_number || 0}E{ep.episode_number || 0}</td>
                                  <td>{ep.resolution || '-'}</td>
                                  <td>{ep.format || '-'}</td>
                                  <td className="episode-path">{ep.rel_path}</td>
                                </tr>
                              ))}
                            </React.Fragment>
                          )
                        })}
                      </React.Fragment>
                    )
                  })}
                  {!result.items.length && <tr><td colSpan="7" className="empty">没有匹配的条目。先添加对应目录并扫描。</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="pager">
              <label className="page-size">
                每页
                <select value={pageSize} onChange={(e) => setPageSize(Number(e.target.value))}>
                  {PAGE_OPTIONS.map((n) => <option key={n} value={n}>{n === 0 ? '全部' : n}</option>)}
                </select>
              </label>
              <button className="btn subtle small-btn" disabled={pageSize === 0 || page <= 1} onClick={() => loadTracks(page - 1)}>上一页</button>
              <span className="muted small">{pageSize === 0 ? `显示全部 ${result.total} ${isMusic ? '首' : (mediaTab === 'movie' ? '部' : '部剧集')}` : `第 ${page} 页 · 共 ${result.total} ${isMusic ? '首' : (mediaTab === 'movie' ? '部' : '部剧集')}`}</span>
              <button className="btn subtle small-btn" disabled={pageSize === 0 || page * pageSize >= result.total} onClick={() => loadTracks(page + 1)}>下一页</button>
            </div>
          </div>
        </main>

        <aside className="detail">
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
          ) : (
            <>
              <div className="detail-head">
                <div className="cover-box">
                  {detail.poster_path
                    ? <img src={`/api/media/${detail.id}/poster`} alt="海报" onError={(e) => { e.currentTarget.style.display = 'none' }} />
                    : <div className="no-cover">无海报</div>}
                </div>
                <div>
                  <h2>{detail.title}</h2>
                  <p className="muted">{detail.year || '年份未知'} · {mediaTab === 'movie' ? '电影' : '电视节目'}</p>
                </div>
              </div>
              <div className="video-tabs">
                {[['info', '影片信息'], ['cast', '演员'], ['files', '视频文件'], ['art', '艺术图'], ['trailer', '预告片']].map(([k, label]) => (
                  <button key={k} className={`video-tab${videoDetailTab === k ? ' active' : ''}`}
                    onClick={() => { setVideoDetailTab(k); setVideoEditMode(false) }}>{label}</button>
                ))}
              </div>
              <div className="detail-scroll">
                {videoDetailTab === 'info' && (
                  <>
                    {videoEditMode ? (
                      <label className="stacked"><span>简介</span>
                        <textarea rows="4" value={form.overview || ''} onChange={(e) => setForm({ ...form, overview: e.target.value })} />
                      </label>
                    ) : (
                      <><div className="section-head">简介</div><p className="muted small">{detail.overview || '暂无简介'}</p></>
                    )}
                    <div className="section-head">元数据{videoEditMode ? '（可编辑字段保存后受保护，自动刮削不会覆盖）' : ''}</div>
                    <div className="form-grid">
                      {[
                        ['title', '标题'], ['original_title', '原题目'], ['year', '年份'],
                        ['rating', '评分'], ['genres', '类型'], ['countries', '国家/地区'],
                        ['languages', '语言'], ['studios', '工作室'], ['networks', '电视网'],
                        ['status', '状态'], ['release_date', '首播日期'], ['tagline', '副标题'],
                      ].map(([k, label]) => (
                        <label key={k}><span>{label}</span>
                          <input readOnly={!videoEditMode}
                            value={form[k] ?? detail[k] ?? ''}
                            onChange={videoEditMode ? (e) => setForm({ ...form, [k]: e.target.value }) : undefined} />
                        </label>
                      ))}
                      <label><span>系列</span><input readOnly value={detail.franchise_id ? `#${detail.franchise_id}` : ''} /></label>
                      <label><span>系列顺序</span><input readOnly value={detail.franchise_order || ''} /></label>
                      <label><span>TMDB ID</span><input readOnly value={detail.tmdb_id || ''} /></label>
                      <label><span>IMDb ID</span><input readOnly value={detail.imdb_id || ''} /></label>
                      <label><span>TVDB ID</span><input readOnly value={detail.tvdb_id || ''} /></label>
                      <label><span>剧集组</span><input readOnly value={detail.release_group || detail.networks || ''} /></label>
                      <label><span>分级</span><input readOnly value={detail.certification || ''} /></label>
                      <label><span>片长(分)</span><input readOnly value={detail.runtime || ''} /></label>
                    </div>
                    {mediaTab === 'tv' && (
                      <div className="info-links">
                        {detail.imdb_id && <a target="_blank" rel="noreferrer" href={`https://www.imdb.com/title/${detail.imdb_id}/`}>IMDb ↗</a>}
                        {detail.tmdb_id && <a target="_blank" rel="noreferrer" href={`https://www.themoviedb.org/tv/${detail.tmdb_id}`}>TMDB ↗</a>}
                        {detail.original_title && <span className="muted small">原名：{detail.original_title}</span>}
                      </div>
                    )}
                    {detail.overview && mediaTab === 'tv' && (
                      <><div className="section-head">幕后花絮</div><p className="muted small">{detail.overview}</p></>
                    )}
                  </>
                )}

                {videoDetailTab === 'cast' && (
                  <table className="tmm-table detail-cast-table">
                    <thead><tr><th>名称</th><th>角色</th></tr></thead>
                    <tbody>
                      {(detail.credits || []).map((c, i) => (
                        <tr key={i}><td>{c.person_name || c.name}</td><td>{c.character_name || c.character || c.role_type || '演员'}</td></tr>
                      ))}
                      {!(detail.credits || []).length && <tr><td colSpan="2" className="muted">暂无演员信息，刮削后可显示</td></tr>}
                    </tbody>
                  </table>
                )}

                {videoDetailTab === 'files' && (
                  <>
                    <div className="section-head">{mediaTab === 'movie' ? '文件' : '季与单集'}</div>
                    <div className="file-info">
                      {(detail.files || []).map((f) => (
                        <div key={f.id}><span>{f.resolution || f.format || '视频'}</span><b>{f.rel_path}</b></div>
                      ))}
                      {(detail.episodes || []).slice(0, 500).map((e) => (
                        <div key={e.id}><span>S{e.season_number}E{e.episode_number} · {e.title || ''}</span><b>{e.rel_path}</b></div>
                      ))}
                      {!(detail.files || []).length && !(detail.episodes || []).length && <p className="muted small">暂无文件</p>}
                    </div>
                  </>
                )}

                {videoDetailTab === 'art' && (
                  <div className="detail-art-grid">
                    {detail.poster_path && <figure><img src={`/api/media/${detail.id}/poster`} alt="海报" /><figcaption>海报</figcaption></figure>}
                    {(detail.images || []).map((im) => (
                      <figure key={im.id}>
                        <img src={`/api/media/${detail.id}/image/${im.id}`} loading="lazy"
                          alt={im.image_type || '图片'} />
                        <figcaption>{{ poster: '海报', fanart: '背景图', banner: '横幅', thumb: '分集剧照', other: '图片' }[im.image_type] || im.image_type || '图片'}</figcaption>
                      </figure>
                    ))}
                    {!detail.poster_path && !(detail.images || []).length && <p className="muted small">暂无图片，刮削后可显示</p>}
                  </div>
                )}

                {videoDetailTab === 'trailer' && (
                  <div className="detail-trailer-grid">
                    {trailers.map((t, i) => (
                      <a key={i} className="trailer-card" href={t.url} target="_blank" rel="noreferrer">
                        {t.thumb
                          ? <img src={t.thumb} alt="" loading="lazy"
                              onError={(e) => { e.currentTarget.style.display = 'none' }} />
                          : <div className="no-thumb">▶</div>}
                        <span>{t.name || t.type}</span>
                        <small>{t.type}</small>
                      </a>
                    ))}
                    {!trailers.length && <p className="muted small">暂无预告片（需要配置 TMDB 数据源）</p>}
                  </div>
                )}
              </div>
              <div className="detail-actions">
                {videoEditMode ? <>
                  <button className="btn" onClick={saveVideoDetail}>保存修改</button>
                  <button className="btn subtle" onClick={() => { setVideoEditMode(false); setForm({ ...detail }) }}>取消</button>
                </> : <>
                  <button className="btn subtle" onClick={() => { setForm({ ...detail }); setVideoEditMode(true) }}>编辑元数据</button>
                  <button className="btn subtle" onClick={() => setModal('videoscrape')}>刮削此片</button>
                  <button className="btn subtle" onClick={() => setDetail(null)}>关闭</button>
                </>}
              </div>
            </>
          )}
        </aside>
      </div>

      {taskId && (
        <div className="task-float">
          <div className="task-float-head"><strong>任务进度</strong><button className="icon-btn" onClick={() => setTaskId(null)}>×</button></div>
          <TaskPanel taskId={taskId} onDone={afterTask} />
        </div>
      )}

      {toast && <div className="toast" onClick={() => setToast('')}>{toast}</div>}

      {modal === 'batch' && <BatchModal ids={selectedIds} settings={settings} onClose={() => setModal('')} onStarted={startTask} />}
      {modal === 'scrape' && <ScrapeModal track={detail} ids={selectedIds} onClose={() => setModal('')} onStarted={startTask} onDone={afterTask} />}
      {modal === 'organize' && <OrganizeModal ids={selectedIds} sourceId={selection.source_id ? Number(selection.source_id) : null} settings={settings} sources={sources} onClose={() => setModal('')} onStarted={startTask} onDone={afterTask} />}
      {modal === 'settings' && <SettingsModal settings={settings} onClose={() => setModal('')} onSaved={(s) => { setSettings(s); loadBase() }} onThemeChange={changeTheme} onChanged={afterTask} />}
      {modal === 'markscraped' && <MarkScrapedModal ids={selectedIds} onClose={() => setModal('')} onDone={afterTask} />}
      {modal === 'delete' && <DeleteModal tracks={result.items.filter((t) => selectedIds.includes(t.id))} onClose={() => setModal('')} onConfirm={deleteIds} />}
      {modal === 'duplicates' && <DuplicateModal onClose={() => setModal('')} onConfirm={deleteIds} />}
      {modal === 'playlists' && <PlaylistModal selectedIds={selectedIds} allTracks={result.items} onClose={() => setModal('')} onPlay={playQueue} onStarted={startTask} />}
      {modal === 'videoscrape' && detail && <VideoScrapeModal key={detail.id} media={detail}
        onClose={() => setModal('')} onDone={afterTask}
        onCompare={(externalId) => setTvCompare({ externalId: externalId || '' })} />}
      {tvCompare && detail && <TvCompareModal media={detail} initialExternalId={tvCompare.externalId}
        onClose={() => setTvCompare(null)} onDone={afterTask} />}
      {queue.length > 0 && <Player queue={queue} index={queueIndex} onIndexChange={setQueueIndex} onQueueChange={(nq, ni) => { setQueue(nq); setQueueIndex(Math.max(0, ni)) }} />}
    </div>
  )
}

export default App
