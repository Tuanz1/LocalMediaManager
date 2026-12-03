import React, { useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api'
import Icon from './icons'
import { assetUrl } from './mediaAssets'

// TMDB 图片走后端中转：直连 image.tmdb.org 在部分网络下会被墙，图片会是空框。
function posterUrl(url) {
  if (!url) return ''
  if (url.includes('image.tmdb.org')) return `/api/image-proxy?url=${encodeURIComponent(url)}`
  return assetUrl(url)
}

const KIND_META = {
  music: { label: '音乐', color: 'green', icon: 'music' },
  movie: { label: '电影', color: 'purple', icon: 'film' },
  tv: { label: '节目', color: 'cyan', icon: 'tv' },
  unknown: { label: '待确认', color: 'amber', icon: 'alert' },
}

function fmtSize(bytes) {
  const n = Number(bytes || 0)
  if (!n) return '-'
  if (n >= 1024 ** 4) return `${(n / 1024 ** 4).toFixed(2)} TB`
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(0)} MB`
  return `${(n / 1024).toFixed(0)} KB`
}

function fmtBitrate(bps) {
  const n = Number(bps || 0)
  if (!n) return '-'
  return n >= 1e6 ? `${(n / 1e6).toFixed(1)} Mbps` : `${Math.round(n / 1000)} kbps`
}

function fmtEp(ep) {
  return `E${String(ep || 0).padStart(2, '0')}`
}

// 一个季组里，按选中来源汇总「每集可选文件」。
function groupEpisodes(group, selectedSources) {
  const selected = new Set(selectedSources || [])
  const map = new Map()
  group.sources.filter((s) => selected.has(s.key)).forEach((source) => {
    source.files.forEach((file) => {
      if (!file.episode) return
      const bucket = map.get(file.episode) || []
      bucket.push({ ...file, sourceKey: source.key, sourceLabel: source.label })
      map.set(file.episode, bucket)
    })
  })
  return [...map.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([episode, files]) => ({
      episode,
      files: files.sort((a, b) => b.score - a.score),
      best: files.slice().sort((a, b) => b.score - a.score)[0],
    }))
}

function defaultSources(group) {
  // 默认只选覆盖率最高的来源；覆盖率相同再比质量。
  const best = group.sources[0]
  return best ? [best.key] : []
}

function buildPicks(groups, sources, mapping) {
  const picks = {}
  groups.forEach((group) => {
    groupEpisodes(group, sources[group.key] || defaultSources(group)).forEach((row) => {
      picks[`${group.key}#${row.episode}`] = row.best.path
    })
  })
  return picks
}

function initTvState(detail) {
  const groups = detail.groups || []
  const mapping = {}
  const sources = {}
  groups.forEach((group, index) => {
    mapping[group.key] = group.season_hint || index + 1
    sources[group.key] = defaultSources(group)
  })
  return {
    title: (detail.hint && detail.hint.title) || detail.name || '',
    year: (detail.hint && detail.hint.year) || '',
    tmdb_id: (detail.hint && detail.hint.tmdb_id) || '',
    poster: (detail.hint && detail.hint.poster) || '',
    overview: (detail.hint && detail.hint.overview) || '',
    seasonTotal: Math.max(groups.length, 1),
    mapping,
    sources,
    picks: buildPicks(groups, sources, mapping),
    // 多来源节目默认删除未采用来源：选完源后直接执行，无需人工切换/确认。
    unselected: anyMultiSource(groups) ? 'delete' : 'ignore',
  }
}

function anyMultiSource(groups) {
  return (groups || []).some((g) => (g.sources || []).length > 1)
}

export default function IngestV2({ startTask, onCounts, onAddDir, refreshKey }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('todo')
  const [selectedId, setSelectedId] = useState(null)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [step, setStep] = useState(0)
  const [movieState, setMovieState] = useState({ mode: 'single', primary: '', others: 'ignore' })
  const [tvState, setTvState] = useState(null)
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const [deleteConfirm, setDeleteConfirm] = useState('')
  const [searchState, setSearchState] = useState({ query: '', results: null, loading: false })
  const [selectedSeason, setSelectedSeason] = useState(null)
  // 系列合集：拆出来的 10 部电影逐条改名 + 刮削 + 迁移，全部在同一屏里完成
  const [collection, setCollection] = useState(null)
  const [collectionBusy, setCollectionBusy] = useState('')

  const flash = (text) => { setToast(text); window.clearTimeout(flash._t); flash._t = window.setTimeout(() => setToast(''), 4200) }

  const load = async (keepSelection = true) => {
    setLoading(true)
    try {
      const res = await api.ingestItems()
      setData(res)
      const actionable = (res.items || []).filter((i) => !['moved', 'skipped'].includes(i.status)).length
      onCounts?.({ actionable, total: res.counts?.total || 0 })
      if (!keepSelection || !selectedId) return res
      const still = (res.items || []).find((i) => i.id === selectedId)
      if (!still) { setSelectedId(null); setDetail(null) }
      return res
    } catch (e) {
      flash(e.message || '清单加载失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load(false) }, [])
  // 添加下载目录后由父级递增，重新拉清单让新目录里的条目直接出现。
  useEffect(() => { if (refreshKey) load(false) }, [refreshKey])
  useEffect(() => () => window.clearTimeout(flash._t), [])

  const items = data?.items || []

  const filtered = useMemo(() => {
    const kw = query.trim().toLowerCase()
    return items.filter((item) => {
      if (filter === 'todo' && ['moved', 'skipped'].includes(item.status)) return false
      if (filter === 'done' && !['moved', 'skipped'].includes(item.status)) return false
      if (filter === 'movie' && item.kind !== 'movie') return false
      if (filter === 'tv' && item.kind !== 'tv') return false
      if (filter === 'music' && item.kind !== 'music') return false
      if (!kw) return true
      return `${item.name} ${item.title_guess || ''}`.toLowerCase().includes(kw)
    })
  }, [items, filter, query])

  const counts = data?.counts || {}
  const todoCount = items.filter((i) => !['moved', 'skipped'].includes(i.status)).length

  const openItem = async (item, opts = {}) => {
    // 系列合集里的单片：点清单里的任意一部，直接打开整份合集清单（10 部一行一部），
    // 而不是只看到这一部、其它 9 部还要回清单里逐个找。
    if (!opts.direct && item?.parent_id && item.kind === 'movie') {
      await openCollection(item.parent_id)
      return
    }
    setSelectedId(item.id)
    setDetail(null)
    setPreview(null)
    setStep(0)
    setDeleteConfirm('')
    setSelectedSeason(null)
    setDetailLoading(true)
    setSearchState({ query: item.clean_title || item.title_guess || item.name, results: null, loading: false })
    try {
      const res = await api.ingestV2Inspect(item.id)
      // 目录名看不出类型、但文件名全是 S01E02 这种：直接按节目打开。
      // 否则用户会被送进电影工作台，而那里根本没有「按节目整理」的入口。
      let data = res
      if (res.suggest_kind === 'tv' && item.kind === 'unknown') {
        try {
          await api.ingestUpdateItem(item.id, { kind: 'tv' })
          data = await api.ingestV2Inspect(item.id)
          flash(res.suggest_reason ? `已按节目打开：${res.suggest_reason}` : '已按节目打开')
          await load(false)
        } catch (_) { /* 切换失败就保持电影分支，下面会给出提示条 */ }
      }
      setDetail(data)
      // 后端清洗过的搜索词比库里的 clean_title 更干净（去掉了「全三季」「T-」这类噪声）
      if (data.hint && data.hint.title) {
        setSearchState((prev) => ({ ...prev, query: data.hint.title }))
      }
      if (data.kind === 'movie') {
        const best = (data.videos || [])[0]
        setMovieState({
          // 用户已经存过计划时，计划里的 mode 才是准的（分段文件 / 多版本 / 合集）
          mode: data.plan?.mode || data.mode || (data.videos.length > 1 ? 'versions' : 'single'),
          primary: (data.plan && data.plan.primary) || (best ? best.path : ''),
          others: (data.plan && data.plan.others) || 'ignore',
          // 片名/年份是可编辑的：拆分出来的「俯瞰风景」这种条目，先得能自己改
          title: data.plan?.title || data.hint?.title || item.clean_title || item.title_guess || item.name || '',
          year: String(data.plan?.year || data.hint?.year || item.year || ''),
        })
        // 从合集里点「确认并迁移」进来：单文件/分段文件直接跳到预览，不再多点一次「下一步」
        if (opts.jumpToPreview
          && ((data.videos || []).length <= 1 || data.plan?.mode === 'multipart')) setStep(1)
      } else if (data.kind === 'tv') {
        setTvState(initTvState(data))
        setSelectedSeason(data.groups?.[0]?.key || null)
      }
    } catch (e) {
      flash(e.message || '探测失败')
    } finally {
      setDetailLoading(false)
    }
  }

  const currentItem = items.find((i) => i.id === selectedId) || null

  // ---------------------------------------------------------------- 计划载荷
  const buildPayload = (chosenOverride, movieOverride) => {
    if (!detail) return null
    if (detail.kind === 'movie') {
      const chosen = chosenOverride || searchState.chosen
      const movie = movieOverride || movieState
      return {
        kind: 'movie',
        title: chosen?.title || movie.title || detail.hint?.title || detail.name,
        year: chosen?.year || movie.year || detail.hint?.year || '',
        tmdb_id: chosen?.id || detail.hint?.tmdb_id || '',
        poster: chosen?.poster || detail.hint?.poster || '',
        overview: chosen?.overview || detail.hint?.overview || '',
        mode: movie.mode,
        primary: movie.primary,
        others: movie.others,
        // 分段文件：全部一起迁，命名 part1/part2
        parts: movie.mode === 'multipart' ? (detail.videos || []).map((v) => v.path) : [],
        videos: (detail.videos || []).map((v) => ({
          path: v.path, score: v.score, resolution: v.resolution, size: v.size,
        })),
      }
    }
    const groups = detail.groups || []
    // 连续编号的单个季组按季切分：优先按 TMDB 每季官方集数（可能不等长，
    // 如 Fate/Zero 13 + 12），没有官方数据才退化成每季 per 集。
    if (tvState.autoSplit && groups.length === 1) {
      const group = groups[0]
      const counts = tvState.autoSplit.counts || {}
      const per = Math.max(1, Number(tvState.autoSplit.per) || 1)
      const rows = groupEpisodes(group, tvState.sources[group.key] || [])
      const targets = Object.keys(counts).length
        ? Object.keys(counts).sort((a, b) => Number(a) - Number(b))
        : Array.from({ length: Math.max(1, Number(tvState.autoSplit.total) || 1) }, (_, i) => String(i + 1))
      const seasons = []
      let start = 0
      targets.forEach((s) => {
        const target = Number(s)
        const count = counts[s] ? Number(counts[s]) : per
        const slice = rows.slice(start, start + count)
        seasons.push({
          local_key: `${group.key}-S${target}`,
          local_label: `${group.label} 第 ${target} 季`,
          target,
          sources: tvState.sources[group.key] || [],
          episodes: slice.map((row, index) => {
            const path = tvState.picks[`${group.key}~S${target}#${row.episode}`]
              || tvState.picks[`${group.key}#${row.episode}`] || row.best.path
            const file = row.files.find((f) => f.path === path) || row.best
            // 目标名必须是季内集号：本地 14-25 对应 S02E01-E12，不能写成 S02E14。
            return { path, episode: index + 1, score: file.score, title: file.episode_title || '' }
          }),
        })
        start += count
      })
      return {
        kind: 'tv', title: tvState.title, year: tvState.year, tmdb_id: tvState.tmdb_id,
        poster: tvState.poster, overview: tvState.overview, seasons,
        unselected: tvState.unselected,
      }
    }
    const seasons = groups
      .filter((group) => Number(tvState.mapping[group.key]) !== -1)
      .map((group) => {
      const selected = tvState.sources[group.key] || []
      const episodes = groupEpisodes(group, selected).map((row) => {
        const path = tvState.picks[`${group.key}#${row.episode}`] || row.best.path
        const file = row.files.find((f) => f.path === path) || row.best
        return {
          path, episode: row.episode, score: file.score,
          title: file.episode_title || '',
        }
      })
      return {
        local_key: group.key,
        local_label: group.label,
        // 0 是「特别篇」，不能被 || 吃掉，所以不用默认值兜底
        target: Number.isFinite(Number(tvState.mapping[group.key])) ? Number(tvState.mapping[group.key]) : 1,
        sources: selected,
        episodes,
      }
    })
    return {
      kind: 'tv',
      title: tvState.title,
      year: tvState.year,
      tmdb_id: tvState.tmdb_id,
      poster: tvState.poster,
      overview: tvState.overview,
      seasons,
      unselected: tvState.unselected,
    }
  }

  const runPreview = async () => {
    if (!detail) return null
    setBusy('preview')
    try {
      const payload = buildPayload()
      const res = await api.ingestV2Preview(detail.item_id, payload)
      setPreview(res)
      return res
    } catch (e) {
      flash(e.message || '预览失败')
      return null
    } finally {
      setBusy('')
    }
  }

  // ---------------------------------------------------------------- 系列合集
  const openCollection = async (parentId) => {
    setSelectedId(null); setDetail(null); setPreview(null); setStep(0)
    setCollection({ loading: true, item_id: parentId, name: '', children: [], count: 0, done: 0 })
    try {
      const res = await api.ingestV2Collection(parentId)
      setCollection({ ...res, loading: false })
      await load(false)
    } catch (e) {
      setCollection(null)
      flash(e.message || '读取合集失败')
    }
  }

  const refreshCollection = async () => {
    if (!collection?.item_id) return null
    try {
      const res = await api.ingestV2Collection(collection.item_id)
      setCollection({ ...res, loading: false })
      await load(false)
      return res
    } catch (e) {
      flash(e.message || '刷新合集失败')
      return null
    }
  }

  const patchCollectionRow = (id, patch) => {
    setCollection((prev) => (prev ? {
      ...prev,
      children: prev.children.map((c) => (c.id === id ? { ...c, ...patch } : c)),
    } : prev))
  }

  const searchCollectionRow = async (row, force = false) => {
    const query = String((force ? row.query : (row.query || row.title)) || '').trim()
    if (!query) { flash('先填片名再搜'); return }
    patchCollectionRow(row.id, { open: true, loading: true })
    try {
      const res = await api.ingestV2Search({ query, kind: 'movie' })
      patchCollectionRow(row.id, { loading: false, results: res.candidates || [] })
    } catch (e) {
      patchCollectionRow(row.id, { loading: false })
      flash(e.message || '搜索失败')
    }
  }

  const pickCollectionRow = (rowId, cand) => {
    // 选中候选就把片名换成 TMDB 的官方名，迁移后的文件夹名才干净
    patchCollectionRow(rowId, {
      chosen: cand, title: cand.title || '', year: cand.year || '', open: false,
    })
  }

  const collectionPayload = (row) => {
    const videos = row.videos || []
    return {
      id: row.id,
      kind: 'movie',
      title: row.title || row.name,
      year: row.chosen?.year || row.year || '',
      tmdb_id: row.chosen?.id || row.hint?.tmdb_id || '',
      poster: row.chosen?.poster || row.hint?.poster || '',
      overview: row.chosen?.overview || row.hint?.overview || '',
      // 同一文件夹里的 01/02 是分段文件，一起迁；只有一个才是单版本
      mode: videos.length > 1 ? 'multipart' : 'single',
      primary: videos[0].path,
      parts: videos.length > 1 ? videos.map((v) => v.path) : [],
      others: 'ignore',
      videos: videos.map((v) => ({ path: v.path, score: v.score, resolution: v.resolution, size: v.size })),
    }
  }

  // 合集只保留一个「确认迁移」：选中的 TMDB 条目一起入库。
  const applyCollectionBatch = async () => {
    const pending = (collection?.children || []).filter(
      (r) => r.status !== 'moved' && r.status !== 'skipped')
    const ready = pending.filter((r) => r.chosen && (r.videos || []).length)
    if (!ready.length) { flash('先点「搜 TMDB」并选中条目'); return }
    setCollectionBusy('batch')
    try {
      const res = await api.ingestV2CollectionApplyTask(
        collection.item_id, { items: ready.map(collectionPayload) })
      if (res?.task_id && startTask) {
        startTask(res.task_id, { refreshIngest: true }, `整理合集 · ${collection.name || ''}`)
        flash('已开始后台整理合集，进度见任务中心')
      } else {
        flash(res?.message || '已开始整理')
        await refreshCollection()
      }
    } catch (e) {
      flash(e.message || '执行失败')
    } finally {
      setCollectionBusy('')
    }
  }

  const backToCollection = () => {
    setSelectedId(null); setDetail(null); setPreview(null); setStep(0)
  }

  // 点选 TMDB 候选即视为「确认片名」：单版本电影直接生成预览跳到下一步。
  const confirmMoviePick = async (cand) => {
    if (!detail || detail.kind !== 'movie') return
    const nextState = {
      ...movieState,
      title: cand.title || movieState.title,
      year: cand.year || movieState.year,
    }
    setMovieState(nextState)
    // 多版本还要先判断结构、选主版本，不抢跑；分段文件直接算确认完成
    if ((detail.videos || []).length > 1 && nextState.mode !== 'multipart') return
    if (step > 0) return
    setBusy('preview')
    try {
      const res = await api.ingestV2Preview(detail.item_id, buildPayload(cand, nextState))
      if (res) { setPreview(res); setStep(1) }
    } catch (e) {
      flash(e.message || '预览失败')
    } finally {
      setBusy('')
    }
  }

  // 多来源节目：选源后未采用的来源自动删除，无需手输「删除」，后台任务执行、
  // 收起工作台，进度交给右下角任务中心。
  const isMultiSourceTv = detail?.kind === 'tv' && !!detail.multi_source
  const autoDeleteApply = async () => {
    const itemId = detail.item_id
    const payload = buildPayload() || {}
    // 强制按「删除未采用来源」执行，跳过确认框。
    setBusy('apply')
    try {
      const res = await api.ingestV2ApplyTask(itemId, { ...payload, auto_delete: true })
      // 收起详情工作台，回到清单列表，让任务中心浮层完整显示进度。
      setSelectedId(null); setDetail(null); setPreview(null); setStep(0); setDeleteConfirm('')
      if (res?.task_id && startTask) {
        startTask(res.task_id, { refreshIngest: true }, `整理节目 · ${detail.name}`)
        flash('已开始后台整理，未采用来源将移到废纸篓，进度见任务中心')
      } else {
        flash(res?.message || '已开始整理')
        await load(false)
      }
    } catch (e) {
      flash(e.message || '执行失败')
    } finally {
      setBusy('')
    }
  }

  const apply = async () => {
    if (!detail) return
    if (isMultiSourceTv) return autoDeleteApply()
    if (preview?.summary?.deletes && deleteConfirm !== '删除') {
      flash('请先在删除确认框里输入「删除」')
      return
    }
    const itemId = detail.item_id
    setBusy('apply')
    try {
      // 所有整理都走后台任务：迁移与废纸篓删除都不会阻塞界面，进度由任务中心统一展示。
      const res = await api.ingestV2ApplyTask(itemId, buildPayload())
      setSelectedId(null); setDetail(null); setPreview(null); setStep(0); setDeleteConfirm('')
      if (res?.task_id && startTask) {
        startTask(res.task_id, { refreshIngest: true }, `整理 · ${detail.name || detail.title || ''}`)
        flash('已开始后台整理，未采用来源将移到废纸篓，进度见任务中心')
      } else {
        flash(res?.message || '已开始整理')
        await load(false)
      }
    } catch (e) {
      flash(e.message || '执行失败')
    } finally {
      setBusy('')
    }
  }

  const skipItem = async (item) => {
    try {
      await api.ingestSkip([item.id])
      flash('已跳过，保留在下载目录')
      if (selectedId === item.id) { setSelectedId(null); setDetail(null) }
      await load(false)
      if (collection?.children?.some((c) => c.id === item.id)) await refreshCollection()
    } catch (e) { flash(e.message) }
  }

  const removeItem = async (item) => {
    if (!window.confirm(`从清单移除「${item.name}」？只删记录，不动磁盘文件。`)) return
    try {
      await api.ingestDeleteItem(item.id)
      if (selectedId === item.id) { setSelectedId(null); setDetail(null) }
      await load(false)
      if (collection?.children?.some((c) => c.id === item.id)) await refreshCollection()
    } catch (e) { flash(e.message) }
  }

  const rescan = async () => {
    setBusy('scan')
    try {
      const res = await api.ingestScan()
      if (res.task_id && startTask) {
        // 进度与结果由右下角任务中心展示，完成后再刷新清单。
        startTask(res.task_id, { refreshIngest: true }, '扫描下载目录')
      } else {
        flash(res?.message || '扫描完成')
        await load(false)
      }
    } catch (e) { flash(e.message) } finally { setBusy('') }
  }

  return (
    <div className="ig-page">
      <div className="ig-stats">
        <div className="stat-card">
          <div className="ico purple"><Icon name="inbox" size={16} /></div>
          <div><div className="num">{todoCount}</div><div className="lbl">待整理</div></div>
        </div>
        <div className="stat-card">
          <div className="ico cyan"><Icon name="film" size={16} /></div>
          <div><div className="num">{items.filter((i) => i.kind === 'movie' && !['moved', 'skipped'].includes(i.status)).length}</div><div className="lbl">电影条目</div></div>
        </div>
        <div className="stat-card">
          <div className="ico pink"><Icon name="tv" size={16} /></div>
          <div><div className="num">{items.filter((i) => i.kind === 'tv' && !['moved', 'skipped'].includes(i.status)).length}</div><div className="lbl">节目条目</div></div>
        </div>
        <div className="stat-card">
          <div className="ico green"><Icon name="check" size={16} /></div>
          <div><div className="num">{counts.moved || 0}</div><div className="lbl">已完成</div></div>
        </div>
      </div>

      <div className="ig-body">
        <aside className="ig-list">
          <div className="ig-list-head">
            <div className="ig-search">
              <Icon name="search" size={14} className="s-ico" />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索条目" />
            </div>
            <button type="button" className="btn subtle small-btn" onClick={onAddDir} title="添加下载目录">
              <Icon name="plus" size={13} />目录
            </button>
            <button className="btn subtle small-btn" onClick={rescan} disabled={busy === 'scan'} title="重新扫描下载目录">
              <Icon name="refresh" size={13} />{busy === 'scan' ? '扫描中' : '扫描'}
            </button>
          </div>
          <div className="ig-filters">
            {[['todo', '待整理'], ['movie', '电影'], ['tv', '节目'], ['music', '音乐'], ['done', '已完成']].map(([key, label]) => (
              <button key={key} className={`ig-chip${filter === key ? ' on' : ''}`} onClick={() => setFilter(key)}>{label}</button>
            ))}
          </div>
          <div className="ig-list-scroll">
            {loading && <div className="ig-empty">正在读取清单…</div>}
            {!loading && !filtered.length && (
              <div className="ig-empty">
                <Icon name="inbox" size={22} />
                <strong>没有待整理的条目</strong>
                <span>把下载好的目录放进下载根目录，然后点「扫描」。</span>
              </div>
            )}
            {filtered.map((item) => {
              const meta = KIND_META[item.kind] || KIND_META.unknown
              const finished = ['moved', 'skipped'].includes(item.status)
              return (
                <button key={item.id} className={`ig-item${selectedId === item.id ? ' active' : ''}`} onClick={() => openItem(item)}>
                  <div className={`ig-item-mark ${meta.color}`}><Icon name={meta.icon} size={14} /></div>
                  <div className="ig-item-body">
                    <div className="ig-item-name" title={item.name}>{item.name}</div>
                    <div className="ig-item-meta">
                      <span className={`pill ${meta.color}`}>{meta.label}</span>
                      {!!item.video_count && <span>{item.video_count} 视频</span>}
                      {!!item.audio_count && <span>{item.audio_count} 音频</span>}
                      <span>{fmtSize(item.size)}</span>
                      {finished && <span className="pill green">{item.status === 'moved' ? '已入库' : '已跳过'}</span>}
                    </div>
                  </div>
                  <Icon name="chevron" size={14} className="ig-item-arrow" />
                </button>
              )
            })}
          </div>
          <div className="ig-list-foot">
            共 {items.length} 个条目 · 索引在本地完成
          </div>
        </aside>

        <section className="ig-work">
          {!selectedId && collection && (
            <CollectionWorkbench
              data={collection}
              busyRow={collectionBusy}
              onPatch={patchCollectionRow}
              onSearch={searchCollectionRow}
              onPick={pickCollectionRow}
              onBatch={applyCollectionBatch}
              onClose={() => setCollection(null)}
            />
          )}
          {!selectedId && !collection && (
            <div className="ig-empty big">
              <div className="ig-empty-art"><Icon name="inbox" size={26} /></div>
              <strong>选择左侧条目开始整理</strong>
              <span>电影会先判断是「同一部多版本」还是「系列合集」；节目按 认剧 → 对季 → 选源 → 对集 逐步确认。</span>
            </div>
          )}
          {selectedId && detailLoading && <div className="ig-empty big">正在探测文件（ffprobe）…</div>}
          {selectedId && !detailLoading && detail && detail.kind === 'movie' && (
            <MovieWorkbench
              item={currentItem} detail={detail} step={step} setStep={setStep}
              state={movieState} setState={setMovieState}
              preview={preview} runPreview={runPreview} apply={apply} busy={busy}
              deleteConfirm={deleteConfirm} setDeleteConfirm={setDeleteConfirm}
              searchState={searchState} setSearchState={setSearchState}
              onSkip={() => skipItem(currentItem)} onRemove={() => removeItem(currentItem)}
              onSplit={openCollection} onBackToCollection={collection ? backToCollection : null}
              onConfirmPick={confirmMoviePick}
              flash={flash} reload={() => load(true)}
            />
          )}
          {selectedId && !detailLoading && detail && detail.kind === 'tv' && tvState && (
            <TvWorkbench
              item={currentItem} detail={detail} step={step} setStep={setStep}
              state={tvState} setState={setTvState}
              preview={preview} runPreview={runPreview} apply={apply} busy={busy}
              deleteConfirm={deleteConfirm} setDeleteConfirm={setDeleteConfirm}
              searchState={searchState} setSearchState={setSearchState}
              selectedSeason={selectedSeason} setSelectedSeason={setSelectedSeason}
              onSkip={() => skipItem(currentItem)} onRemove={() => removeItem(currentItem)}
              onSplit={openCollection} onBackToCollection={collection ? backToCollection : null}
              flash={flash} reload={() => load(true)}
            />
          )}
          {selectedId && !detailLoading && detail && !['movie', 'tv'].includes(detail.kind) && (
            <SimpleWorkbench item={currentItem} flash={flash} reload={() => load(true)}
              startTask={startTask}
              onSkip={() => skipItem(currentItem)} onRemove={() => removeItem(currentItem)}
              onSplit={openCollection} onBackToCollection={collection ? backToCollection : null} />
          )}
        </section>
      </div>

      {!!toast && <div className="ig-toast">{toast}</div>}
    </div>
  )
}

/* ------------------------------------------------------------------ 通用块 */

function WorkHead({ item, detail, children }) {
  const meta = KIND_META[item?.kind] || KIND_META.unknown
  return (
    <div className="ig-work-head">
      <div className="ig-head-main">
        <div className="ig-head-title">
          <h2>{item?.name || detail.name}</h2>
          <span className={`pill ${meta.color}`}>{meta.label}</span>
          {detail.kind === 'movie' && <span className="pill">{detail.videos?.length || 0} 个视频</span>}
          {detail.kind === 'tv' && <span className="pill">{detail.groups?.length || 0} 个本地季组</span>}
          <span className="ig-head-size">{fmtSize(item?.size || detail.size)}</span>
        </div>
        <div className="ig-head-path" title={detail.path}>{detail.path}</div>
      </div>
      <div className="ig-head-actions">{children}</div>
    </div>
  )
}

function Steps({ steps, step, onJump }) {
  return (
    <div className="ig-steps">
      {steps.map((label, index) => (
        <React.Fragment key={label}>
          {index > 0 && <div className={`ig-step-line${index <= step ? ' done' : ''}`} />}
          <button className={`ig-step${index === step ? ' on' : ''}${index < step ? ' done' : ''}`}
            onClick={() => index <= step && onJump(index)} type="button">
            <span className="n">{index < step ? <Icon name="check" size={11} /> : index + 1}</span>
            {label}
          </button>
        </React.Fragment>
      ))}
    </div>
  )
}

function Foot({ left, right }) {
  return <div className="ig-foot"><div>{left}</div><div className="ig-foot-right">{right}</div></div>
}

function PreviewPanel({ preview, deleteConfirm, setDeleteConfirm, autoDelete }) {
  if (!preview) return <div className="ig-empty">正在生成迁移预览…</div>
  const { ops, deletes, skipped, summary } = preview
  return (
    <div className="ig-preview">
      <div className="ig-preview-summary">
        <span className="pill purple">{summary.moves} 个文件迁移</span>
        {!!summary.sidecars && <span className="pill">{summary.sidecars} 个字幕/图片随片迁移</span>}
        {!!summary.deletes && <span className="pill red">{summary.deletes} 个文件删除（{fmtSize(summary.delete_bytes)}）</span>}
        {!!summary.skipped && <span className="pill">{summary.skipped} 个文件保留原处</span>}
        <span className="ig-dest">→ {preview.target_root}</span>
      </div>

      <div className="ig-preview-group">
        <div className="ig-preview-title"><Icon name="layers" size={13} />迁移</div>
        <div className="ig-op-list">
          {ops.slice(0, 200).map((op, index) => (
            <React.Fragment key={index}>
              <div className="ig-op">
                <span className="ig-op-src" title={op.src}>{op.src.split('/').pop()}</span>
                <Icon name="chevron" size={12} />
                <span className="ig-op-dst" title={op.dst}>{op.dst.replace(preview.target_root + '/', '')}</span>
                {!!op.sidecars?.length && <span className="ig-op-reason">{op.sidecars.length} 字幕</span>}
              </div>
              {(op.sidecars || []).map((side, sideIndex) => (
                <div className="ig-op ig-op-side" key={`${index}-s${sideIndex}`}>
                  <span className="ig-op-src" title={side.src}>{side.src.split('/').pop()}</span>
                  <Icon name="chevron" size={10} />
                  <span className="ig-op-dst" title={side.dst}>{side.dst.split('/').pop()}</span>
                  <span className="ig-op-reason">随片迁移</span>
                </div>
              ))}
            </React.Fragment>
          ))}
          {!ops.length && <div className="ig-op muted">没有要迁移的文件</div>}
        </div>
      </div>

      {!!deletes.length && (
        <div className="ig-preview-group danger">
          <div className="ig-preview-title"><Icon name="trash" size={13} />将移到废纸篓 · 可撤销</div>
          <div className="ig-op-list">
            {deletes.map((d, index) => (
              <div className="ig-op" key={index}>
                <span className="ig-op-src" title={d.path}>{d.path.split('/').pop()}</span>
                <span className="ig-op-reason">{d.reason}</span>
                <span className="ig-op-size">{fmtSize(d.size)}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {!!summary.deletes && (
        <div className="ig-danger-bar">
          <Icon name="alert" size={14} />
          {autoDelete ? (
            <span>将自动把 {summary.deletes} 个未采用来源移到废纸篓（{fmtSize(summary.delete_bytes)}），无需确认，进度见任务中心。</span>
          ) : (
            <>
              <span>
                将把 {summary.deletes} 个文件移到废纸篓（{fmtSize(summary.delete_bytes)}），可撤销。输入「删除」确认：
              </span>
              <input value={deleteConfirm} onChange={(e) => setDeleteConfirm(e.target.value)} placeholder="删除" />
            </>
          )}
        </div>
      )}

      {!!skipped.length && (
        <div className="ig-preview-group">
          <div className="ig-preview-title"><Icon name="folder" size={13} />保留在下载目录（{skipped.length}）</div>
          <div className="ig-op-list compact">
            {skipped.slice(0, 30).map((s, index) => (
              <div className="ig-op" key={index}>
                <span className="ig-op-src" title={s.path}>{s.path.split('/').pop()}</span>
                <span className="ig-op-reason">{s.reason}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function SearchBox({ kind, searchState, setSearchState, onPick, flash }) {
  // TMDB 偶尔要几十秒才回，超过 8 秒给个「还在等」的提示，别让人以为按钮卡死了
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    if (!searchState.loading) { setSlow(false); return undefined }
    const timer = window.setTimeout(() => setSlow(true), 8000)
    return () => window.clearTimeout(timer)
  }, [searchState.loading])
  const run = async () => {
    const query = (searchState.query || '').trim()
    if (!query) return
    setSearchState({ ...searchState, loading: true })
    try {
      const res = await api.ingestV2Search({ query, kind })
      setSearchState((prev) => ({ ...prev, loading: false, results: res.candidates || [] }))
    } catch (e) {
      flash(e.message || '搜索失败')
      setSearchState((prev) => ({ ...prev, loading: false, results: [] }))
    }
  }
  return (
    <div className="ig-search-block">
      <div className="ig-search-row">
        <div className="ig-search big">
          <Icon name="search" size={14} className="s-ico" />
          <input value={searchState.query || ''} placeholder={kind === 'tv' ? '剧名 / 原名' : '片名 / 原名'}
            onChange={(e) => setSearchState({ ...searchState, query: e.target.value })}
            onKeyDown={(e) => { if (e.key === 'Enter') run() }} />
        </div>
        <button className="btn" onClick={run} disabled={searchState.loading}>
          {searchState.loading ? (slow ? 'TMDB 响应较慢，请稍候…' : '搜索中…') : '在 TMDB 搜索'}
        </button>
      </div>
      {searchState.results && !searchState.results.length && (
        <div className="ig-empty small">没有搜到候选，换个关键词试试（去掉季/集标记和发布组）。</div>
      )}
      {!!searchState.results?.length && (
        <div className="ig-candidates">
          {searchState.results.map((cand) => (
            <button key={cand.id} className={`ig-cand${searchState.chosen?.id === cand.id ? ' active' : ''}`}
              onClick={() => { setSearchState({ ...searchState, chosen: cand }); onPick?.(cand) }}>
              {cand.poster
                ? <img src={posterUrl(cand.poster)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />
                : <div className="ig-cand-empty"><Icon name="film" size={18} /></div>}
              <div className="ig-cand-body">
                <strong>{cand.title}</strong>
                <span>{cand.year || '—'}{cand.seasons ? ` · ${cand.seasons} 季` : ''}</span>
                <small>匹配度 {Math.round(Number(cand.score) || 0)}</small>
              </div>
              {searchState.chosen?.id === cand.id && <span className="ig-cand-check"><Icon name="check" size={12} /></span>}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ 电影 */

function MovieWorkbench({ item, detail, step, setStep, state, setState, preview, runPreview, apply, busy,
  deleteConfirm, setDeleteConfirm, searchState, setSearchState, onSkip, onRemove, onSplit,
  onBackToCollection, onConfirmPick, flash, reload }) {
  const videos = detail.videos || []
  const multi = videos.length > 1
  // 01/02 两段是一个电影的分段文件，不需要再判断「多版本还是合集」
  const partsMode = state.mode === 'multipart'
  const structured = multi && !partsMode
  const steps = structured ? ['判断结构', '确认影片', '预览执行'] : ['确认影片', '预览执行']
  const confirmStep = structured ? 1 : 0
  const previewStep = structured ? 2 : 1
  const deleteBlocked = !!preview?.summary?.deletes && deleteConfirm !== '删除'
  const previewReqRef = useRef('')

  // 从合集「确认并迁移」直接落到预览步骤时，预览还没生成——这里补一次，
  // 让用户看到完整的「源 → 目标」再决定执行。
  useEffect(() => {
    if (step !== previewStep || preview || busy) return
    const key = `${detail.item_id}:${previewStep}`
    if (previewReqRef.current === key) return
    previewReqRef.current = key
    runPreview()
  }, [step, previewStep, preview, busy, detail.item_id])

  const goNext = async () => {
    if (step === previewStep - 1) {
      const res = await runPreview()
      if (!res) return
    }
    setStep(Math.min(step + 1, previewStep))
  }

  const splitCollection = async () => {
    if (!window.confirm('把这批视频拆成多部影片，每部单独走一次整理。继续？')) return
    try {
      const res = await api.ingestUpdateItem(detail.item_id, { kind: 'movie' })
      const count = res.split?.created?.length || 0
      flash(count ? `已拆出 ${count} 部影片，逐部确认片名即可` : '已完成拆分')
      if (onSplit) await onSplit(detail.item_id)
      else reload()
    } catch (e) { flash(e.message) }
  }

  // 反过来：一整季被当成电影时，送回节目分支（认剧 → 对季 → 选源 → 对集）
  const switchToTv = async () => {
    if (!window.confirm('把这一条改成节目，按「认剧 → 对季 → 选源 → 对集」重新整理？')) return
    try {
      await api.ingestUpdateItem(detail.item_id, { kind: 'tv' })
      flash('已改为节目条目')
      await reload()
    } catch (e) { flash(e.message || '切换失败') }
  }

  return (
    <>
      <WorkHead item={item} detail={detail}>
        {onBackToCollection && (
          <button className="btn ghost small-btn" onClick={onBackToCollection}>
            <Icon name="chevron" size={12} />返回合集
          </button>
        )}
        <button className="btn ghost small-btn" onClick={onSkip}>跳过</button>
        <button className="btn ghost small-btn" onClick={onRemove}><Icon name="trash" size={13} />移除</button>
      </WorkHead>
      <Steps steps={steps} step={step} onJump={setStep} />

      <div className="ig-work-body">
        {detail.suggest_kind === 'tv' && (
          <div className="ig-note warn">
            <Icon name="tv" size={15} />
            <div>
              <strong>这更像一个剧集，不是电影</strong>
              <p>{detail.suggest_reason || '文件名里有明显的季/集标记'}。</p>
            </div>
            <button className="btn" onClick={switchToTv}>按节目整理 →</button>
          </div>
        )}
        {step === 0 && structured && (
          <>
            <div className="ig-section-title">这是什么？</div>
            <div className="ig-choice-grid">
              <button className={`ig-choice${state.mode === 'versions' ? ' on' : ''}`} onClick={() => setState({ ...state, mode: 'versions' })}>
                <div className="ig-choice-head"><Icon name="layers" size={17} /><strong>同一部电影的不同版本</strong>
                  {detail.mode === 'versions' && <span className="pill purple">推荐</span>}
                </div>
                <p>多个分辨率 / 码率 / 音轨的同一部片，只保留一个主版本。</p>
              </button>
              <button className={`ig-choice${state.mode === 'collection' ? ' on' : ''}`} onClick={() => setState({ ...state, mode: 'collection' })}>
                <div className="ig-choice-head"><Icon name="grid" size={17} /><strong>一个系列的多部电影</strong>
                  {detail.mode === 'collection' && <span className="pill amber">推荐</span>}
                </div>
                <p>每部片各占一个文件夹，分别刮削入库。</p>
              </button>
              <button className={`ig-choice${state.mode === 'multipart' ? ' on' : ''}`} onClick={() => setState({ ...state, mode: 'multipart' })}>
                <div className="ig-choice-head"><Icon name="film" size={17} /><strong>同一部电影的分段文件</strong></div>
                <p>01/02 两段合起来才是一部片，一起迁移并命名为 part1 / part2。</p>
              </button>
            </div>

            <div className="ig-evidence">
              {detail.evidence.map((line, index) => <div key={index}><Icon name="check" size={12} />{line}</div>)}
            </div>

            {state.mode === 'collection' ? (
              <div className="ig-note">
                <Icon name="scissors" size={15} />
                <div>
                  <strong>下一步会把 {videos.length} 个视频拆成 {videos.length} 个独立条目</strong>
                  <p>拆分后每部影片单独确认片名与版本，整理结果更干净。</p>
                </div>
                <button className="btn" onClick={splitCollection}>拆成 {videos.length} 部 →</button>
              </div>
            ) : (
              <>
                <div className="ig-section-title">选择主版本</div>
                <div className="ig-version-list">
                  {videos.map((video) => (
                    <button key={video.path} className={`ig-version${state.primary === video.path ? ' on' : ''}`}
                      onClick={() => setState({ ...state, primary: video.path })}>
                      <span className="ig-radio" />
                      <div className="ig-version-main">
                        <strong>{video.file}</strong>
                        <div className="ig-version-tags">
                          {!!video.resolution && <span className="pill purple">{video.resolution}</span>}
                          {!!video.hdr && <span className="pill cyan">{video.hdr}</span>}
                          {!!video.codec && <span className="pill">{video.codec}</span>}
                          {!!video.bit_depth && <span className="pill">{video.bit_depth}bit</span>}
                          <span className="pill">{fmtBitrate(video.bitrate)}</span>
                          <span className="pill">{fmtSize(video.size)}</span>
                        </div>
                      </div>
                      <div className="ig-score" title="质量分（分辨率 40 + HDR 15 + 码率 20 + 音轨 13 + 位深 6 + 字幕 6）">
                        <b>{video.score}</b><small>质量分</small>
                      </div>
                    </button>
                  ))}
                </div>

                <div className="ig-section-title">其余版本如何处理</div>
                <div className="ig-radio-row">
                  {[['ignore', '保留在下载目录', '不动，之后自己决定'],
                    ['versions', '并入「其他版本 /」', '跟着主版本一起入库'],
                    ['delete', '执行后删除', '只留主版本，节省空间']].map(([value, label, hint]) => (
                    <button key={value} className={`ig-radio-card${state.others === value ? ' on' : ''}${value === 'delete' ? ' danger' : ''}`}
                      onClick={() => setState({ ...state, others: value })}>
                      <span className="ig-radio" />
                      <div><strong>{label}</strong><small>{hint}</small></div>
                    </button>
                  ))}
                </div>
                {state.others === 'delete' && (
                  <div className="ig-warn"><Icon name="alert" size={14} />删除不可恢复，撤销只能恢复记录，找不回文件。</div>
                )}
              </>
            )}
          </>
        )}

        {step === confirmStep && (
          <>
            <div className="ig-section-title">
              确认影片
              <span className="ig-inline-note">改片名 → 搜 TMDB → 点选候选即确认</span>
            </div>
            <div className="ig-picked">
              {searchState.chosen?.poster || detail.hint?.poster
                ? <img src={posterUrl(searchState.chosen?.poster || detail.hint?.poster)} alt="" onError={(e) => { e.currentTarget.style.display = 'none' }} />
                : <div className="ig-cand-empty"><Icon name="film" size={20} /></div>}
              <div>
                <strong>{state.title || searchState.chosen?.title || detail.hint?.title || item?.title_guess || detail.name}</strong>
                <span>{state.year || searchState.chosen?.year || detail.hint?.year || '—'}</span>
                <small>目标文件夹：{`${(searchState.chosen?.title || state.title || detail.hint?.title || item?.title_guess || '').trim()}${(searchState.chosen?.year || state.year || detail.hint?.year) ? ` (${searchState.chosen?.year || state.year || detail.hint?.year})` : ''}`}</small>
              </div>
            </div>
            <div className="ig-meta-edit">
              <label><span>片名</span>
                <input value={state.title ?? ''} placeholder="片名"
                  onChange={(e) => setState({ ...state, title: e.target.value })}
                  onKeyDown={(e) => { if (e.key === 'Enter') setSearchState({ ...searchState, query: e.target.value }) }} />
              </label>
              <label className="ig-meta-year"><span>年份</span>
                <input value={state.year ?? ''} placeholder="如 2007"
                  onChange={(e) => setState({ ...state, year: e.target.value })} />
              </label>
              <button className="btn subtle small-btn"
                onClick={() => setSearchState({ ...searchState, query: state.title || '' })}
                title="把片名填进搜索框">用这个片名搜索</button>
            </div>
            <SearchBox kind="movie" searchState={searchState} setSearchState={setSearchState} flash={flash}
              onPick={onConfirmPick} />
            {partsMode && (
              <div className="ig-note">
                <Icon name="film" size={15} />
                <div>
                  <strong>分段文件 · {videos.length} 段</strong>
                  <p>这些文件合起来才是一部片，会一起迁移并命名为「{state.title || '片名'} - part1 / part2」。</p>
                </div>
              </div>
            )}
            {!multi && (
              <div className="ig-note">
                <Icon name="film" size={15} />
                <div><strong>单个视频</strong><p>点选候选后直接进入迁移预览，核对「源 → 目标」就能执行。</p></div>
              </div>
            )}
            <div className="ig-aside-line">
              <Icon name="tv" size={13} />
              <span>这一条其实是一整季剧集？</span>
              <button className="btn ghost small-btn" onClick={switchToTv}>按节目整理 →</button>
            </div>
          </>
        )}

        {step === previewStep && (
          <PreviewPanel preview={preview} deleteConfirm={deleteConfirm} setDeleteConfirm={setDeleteConfirm} />
        )}
      </div>

      <Foot
        left={<button className="btn subtle" disabled={step === 0} onClick={() => setStep(step - 1)}>上一步</button>}
        right={step === previewStep
          ? <>
              <button className="btn subtle" onClick={runPreview} disabled={busy === 'preview'}>重新预览</button>
              <button className="btn" onClick={apply} disabled={busy === 'apply' || deleteBlocked}
                title={deleteBlocked ? '请先在下方输入「删除」确认' : ''}>
                {busy === 'apply' ? '执行中…' : (deleteBlocked ? '需确认删除' : '执行迁移')}
              </button>
            </>
          : <button className="btn" onClick={goNext} disabled={busy === 'preview' || (state.mode === 'collection' && multi)}>
              {busy === 'preview' ? '生成预览…' : '下一步'}
            </button>}
      />
    </>
  )
}

/* ------------------------------------------------------------------ 节目 */

function TvWorkbench({ item, detail, step, setStep, state, setState, preview, runPreview, apply, busy,
  deleteConfirm, setDeleteConfirm, searchState, setSearchState, selectedSeason, setSelectedSeason,
  onSkip, onRemove, onSplit, onBackToCollection, flash, reload }) {
  const groups = detail.groups || []
  const [switching, setSwitching] = useState(false)
  // TMDB 每季的官方集数：单源季唯一要比的就是「缺不缺集」
  const [expected, setExpected] = useState(null)
  const [seasonEditing, setSeasonEditing] = useState({})
  const mappingTouchedRef = useRef({})
  const autoMappedRef = useRef('')
  const autoSplitRef = useRef('')
  useEffect(() => {
    setSeasonEditing({})
    mappingTouchedRef.current = {}
    autoMappedRef.current = ''
    autoSplitRef.current = ''
    if (state.autoSplit) setState((prev) => ({ ...prev, autoSplit: null }))
  }, [item.id, state.tmdb_id])
  // 多来源节目：未采用来源自动删除，不需要手输「删除」确认。
  const autoDelete = !!detail?.multi_source
  const deleteBlocked = !!preview?.summary?.deletes && deleteConfirm !== '删除' && !autoDelete
  // 映射为 -1 的季组表示「忽略」：文件原样留在下载目录，不进迁移计划
  const ignoredGroups = groups.filter((g) => Number(state.mapping[g.key]) === -1)
  const activeGroups = groups.filter((g) => Number(state.mapping[g.key]) !== -1)
  const activeGroup = activeGroups.find((g) => g.key === selectedSeason) || activeGroups[0]
  // 每个季都只有一个来源时：「选源 / 对集」没有可比较的对象，直接退化成核对集数。
  const liteMode = activeGroups.length > 0 && activeGroups.every((g) => (g.sources || []).length <= 1)
  const steps = liteMode
    ? ['认剧', '对季', '核对集数', '预览执行']
    : ['认剧', '对季', '选源', '对集', '预览执行']
  const sourceStep = liteMode ? -1 : 2
  const episodeStep = liteMode ? 2 : 3
  const previewStep = steps.length - 1
  const activeRows = activeGroup ? groupEpisodes(activeGroup, state.sources[activeGroup.key] || []) : []

  useEffect(() => {
    const tmdbId = state.tmdb_id
    if (!tmdbId) { setExpected(null); return }
    let alive = true
    api.ingestV2SeasonEpisodes(tmdbId)
      .then((res) => { if (alive) setExpected(res.seasons || {}) })
      .catch(() => { if (alive) setExpected(null) })
    return () => { alive = false }
  }, [state.tmdb_id])

  // 匹配到 TMDB 后同步对季：目录名已经写了季号就信目录；
  // 否则拿本地文件名的数量去找集数相同的官方季，只有唯一命中才自动改。
  useEffect(() => {
    if (!expected || !state.tmdb_id) return
    const token = `${item.id}:${state.tmdb_id}:${groups.map((g) => g.key).join('|')}`
    if (autoMappedRef.current === token) return
    autoMappedRef.current = token
    setState((prev) => {
      const mapping = { ...prev.mapping }
      let changed = false
      groups.forEach((group) => {
        if (mappingTouchedRef.current[group.key]) return
        const folderSeason = group.season_from_folder ? Number(group.season_hint) || 0 : 0
        if (folderSeason > 0 && expected[folderSeason]) return
        const count = (group.episode_numbers || []).length
        const hits = Object.entries(expected)
          .filter(([n, info]) => Number(n) > 0 && Number(info.episodes) === count)
        if (hits.length === 1) { mapping[group.key] = Number(hits[0][0]); changed = true }
      })
      return changed ? { ...prev, mapping } : prev
    })
  }, [expected, state.tmdb_id])

  // TMDB 是两季、本地却是一整段 1..25 连号：按官方每季集数直接切开，
  // 不让人自己数到第几集换季（Fate/Zero = 第1季 13 集 + 第2季 12 集）。
  useEffect(() => {
    if (!expected || !state.tmdb_id || groups.length !== 1) return
    const group = groups[0]
    const eps = group.episode_numbers || []
    if (eps.length < 5 || !eps.every((n, i) => n === i + 1)) return
    const entries = Object.entries(expected)
      .filter(([n, info]) => Number(n) > 0 && Number(info.episodes) > 0)
      .sort((a, b) => Number(a[0]) - Number(b[0]))
    if (entries.length < 2) return
    const total = entries.reduce((n, [, info]) => n + Number(info.episodes), 0)
    if (total !== eps.length) return
    const token = `${item.id}:${state.tmdb_id}:${eps.join(',')}`
    if (autoSplitRef.current === token) return
    autoSplitRef.current = token
    const counts = {}
    entries.forEach(([n, info]) => { counts[n] = Number(info.episodes) })
    setState((prev) => {
      const sources = { ...prev.sources }
      const picks = { ...prev.picks }
      const mapping = { ...prev.mapping }
      const baseSources = sources[group.key] || []
      let cursor = 0
      entries.forEach(([n, info]) => {
        const target = Number(n)
        const count = Number(info.episodes)
        const key = `${group.key}~S${target}`
        sources[key] = baseSources
        mapping[key] = target
        groupEpisodes(group, baseSources).slice(cursor, cursor + count).forEach((row) => {
          picks[`${key}#${row.episode}`] = row.best.path
        })
        cursor += count
      })
      return {
        ...prev, sources, picks, mapping,
        autoSplit: { total: entries.length, counts, per: Math.ceil(eps.length / entries.length) },
        seasonTotal: Number(entries[entries.length - 1][0]),
      }
    })
    flash(`本地 ${eps.length} 集按 TMDB 官方集数切成 ${entries.length} 季：${entries.map(([n, i]) => `第${n}季 ${i.episodes}集`).join('、')}`)
  }, [expected, state.tmdb_id])

  // 切分后一季对应一段连续集号，核对时按段内的相对集号比。
  const splitAudit = useMemo(() => {
    const split = state.autoSplit
    if (!split || !groups.length) return null
    const group = groups[0]
    const eps = group.episode_numbers || []
    const counts = split.counts || {}
    const targets = Object.keys(counts).sort((a, b) => Number(a) - Number(b))
    if (!targets.length) return null
    let offset = 0
    return targets.map((s) => {
      const want = Number(counts[s])
      const slice = eps.slice(offset, offset + want).map((n) => n - offset)
      offset += want
      return {
        group, target: Number(s), want, have: slice.length,
        missing: Array.from({ length: want }, (_, i) => i + 1).filter((n) => !slice.includes(n)),
        extra: slice.filter((n) => n > want),
      }
    })
  }, [state.autoSplit, groups])

  // 本地这一季 vs TMDB 官方集数
  const audit = splitAudit || activeGroups.map((group) => {
    const target = Number(state.mapping[group.key]) || 1
    const want = Number(expected?.[target]?.episodes) || 0
    const have = group.episode_numbers || []
    const missing = want ? Array.from({ length: want }, (_, i) => i + 1).filter((n) => !have.includes(n)) : []
    const extra = want ? have.filter((n) => n > want) : []
    return { group, target, want, have: have.length, missing, extra }
  })
  // expected 还没回来时 want 全是 0，不能当成「完整」——必须每一季都拿到了官方集数
  const auditing = !!state.tmdb_id && expected === null
  const resolved = audit.length > 0 && audit.every((a) => a.want > 0)
  const complete = resolved && audit.every((a) => !a.missing.length && !a.extra.length)
  const missingEps = activeGroup
    ? (activeGroup.episode_numbers || []).filter((ep) => !activeRows.some((row) => row.episode === ep))
    : []

  const patchGroupSources = (groupKey, sourceKey, on) => {
    const next = { ...state.sources }
    const current = new Set(next[groupKey] || [])
    if (on) current.add(sourceKey); else current.delete(sourceKey)
    if (!current.size) return
    next[groupKey] = [...current]
    const picks = { ...state.picks }
    const group = groups.find((g) => g.key === groupKey)
    groupEpisodes(group, next[groupKey]).forEach((row) => {
      const key = `${groupKey}#${row.episode}`
      const stillValid = row.files.some((f) => f.path === picks[key])
      if (!stillValid) picks[key] = row.best.path
    })
    setState({ ...state, sources: next, picks })
  }

  const pickEpisode = (groupKey, episode, path) => {
    setState({ ...state, picks: { ...state.picks, [`${groupKey}#${episode}`]: path } })
  }

  const applyRecommended = (groupKey) => {
    const group = groups.find((g) => g.key === groupKey)
    const picks = { ...state.picks }
    groupEpisodes(group, state.sources[groupKey] || []).forEach((row) => { picks[`${groupKey}#${row.episode}`] = row.best.path })
    setState({ ...state, picks })
  }

  // 连续编号的整季：优先按 TMDB 每季官方集数切，没有官方数据才均分。
  const autoSplitSeasons = () => {
    const group = groups[0]
    if (!group) return
    const eps = group.episode_numbers || []
    const total = Math.max(1, Number(state.seasonTotal) || 1)
    const official = expected
      ? Object.entries(expected).filter(([n, info]) => Number(n) > 0 && Number(info.episodes) > 0)
        .sort((a, b) => Number(a[0]) - Number(b[0]))
      : []
    if (!official.length && eps.length < total) { flash('集数少于季数，无法平分'); return }
    const counts = {}
    if (official.length) official.forEach(([n, info]) => { counts[n] = Number(info.episodes) })
    else for (let s = 1; s <= total; s += 1) counts[s] = Math.ceil(eps.length / total)
    const sum = Object.values(counts).reduce((a, b) => a + b, 0)
    if (sum !== eps.length) {
      flash(`本地 ${eps.length} 集与 TMDB 各季合计 ${sum} 集不一致，请手动核对`)
      return
    }
    const picks = {}
    const sources = {}
    const mapping = { ...state.mapping }
    let cursor = 0
    Object.keys(counts).sort((a, b) => Number(a) - Number(b)).forEach((s) => {
      const target = Number(s)
      const key = `${group.key}~S${target}`
      sources[key] = state.sources[group.key] || defaultSources(group)
      mapping[key] = target
      eps.slice(cursor, cursor + Number(counts[s])).forEach((ep) => {
        const file = groupEpisodes(group, sources[key]).find((r) => r.episode === ep)?.best
        if (file) picks[`${key}#${ep}`] = file.path
      })
      cursor += Number(counts[s])
    })
    if (!cursor) return
    setState({
      ...state, sources, picks, mapping,
      autoSplit: { total: Object.keys(counts).length, counts, per: Math.ceil(eps.length / total) },
      seasonTotal: Math.max(...Object.keys(counts).map(Number)),
    })
    flash(`已按${official.length ? ' TMDB 官方集数' : '每季均分'}切成 ${Object.keys(counts).length} 季`)
  }

  // 「空之境界 1-10 影版」这类被误判成剧集的条目，从这里回到电影分支
  const switchToMovie = async () => {
    if (!window.confirm('把这一条改成电影条目？像「空之境界 1-10 影版」这种一部一个子文件夹的合集，会按文件夹拆成多条，片名取文件夹名。')) return
    setSwitching(true)
    try {
      const res = await api.ingestUpdateItem(item.id, { kind: 'movie' })
      const count = res.split?.created?.length || 0
      flash(count ? `已拆成 ${count} 部影片，逐条确认片名即可` : '已改为电影条目')
      // 拆分后直接打开合集清单：10 部影片一行一部，边改名边刮削
      if (onSplit) await onSplit(item.id)
      else await reload()
    } catch (e) {
      flash(e.message || '切换失败')
    } finally {
      setSwitching(false)
    }
  }

  const goNext = async () => {
    if (!activeGroups.length) { flash('至少保留一个季组才能继续'); return }
    if (step === previewStep) return
    // 单源季 + 每季集数与 TMDB 完全一致：不用再让人看一遍核对表，
    // 直接生成「源 → 目标」预览（仍然必须人工点执行）。
    if (liteMode && complete && step === episodeStep - 1) {
      const res = await runPreview()
      if (!res) return
      setStep(previewStep)
      flash('集数与 TMDB 完全一致，已跳过核对步骤')
      return
    }
    if (step === previewStep - 1) {
      const res = await runPreview()
      if (!res) return
    }
    setStep(Math.min(step + 1, previewStep))
  }

  return (
    <>
      <WorkHead item={item} detail={detail}>
        {onBackToCollection && (
          <button className="btn ghost small-btn" onClick={onBackToCollection}>
            <Icon name="chevron" size={12} />返回合集
          </button>
        )}
        <button className="btn ghost small-btn" onClick={onSkip}>跳过</button>
        <button className="btn ghost small-btn" onClick={onRemove}><Icon name="trash" size={13} />移除</button>
      </WorkHead>
      <Steps steps={steps} step={step} onJump={setStep} />

      <div className="ig-work-body">
        {step === 0 && (
          <>
            <div className="ig-section-title">确认剧集</div>
            <div className="ig-picked">
              {state.poster ? <img src={posterUrl(state.poster)} alt="" onError={(e) => { e.currentTarget.style.display = 'none' }} /> : <div className="ig-cand-empty"><Icon name="tv" size={20} /></div>}
              <div>
                <strong>{state.title || '未选择'}</strong>
                <span>{state.year || '—'} · {groups.length} 个本地季组 · {groups.reduce((n, g) => n + g.count, 0)} 个文件</span>
                <small>{state.tmdb_id ? `TMDB #${state.tmdb_id}` : '尚未绑定 TMDB，刮削前需要选一部'}</small>
              </div>
            </div>
            <SearchBox kind="tv" searchState={searchState} setSearchState={setSearchState} flash={flash}
              onPick={(cand) => setState({
                ...state, title: cand.title, year: cand.year, tmdb_id: cand.id,
                poster: cand.poster, overview: cand.overview,
                seasonTotal: Number(cand.seasons) || state.seasonTotal,
              })} />
            <div className="ig-aside-line">
              <Icon name="film" size={13} />
              <span>这一条其实是多部电影（剧场版 / 影版合集）？</span>
              <button className="btn ghost small-btn" onClick={switchToMovie} disabled={switching}>
                按电影整理 →
              </button>
            </div>
          </>
        )}

        {step === 1 && (
          <>
            <div className="ig-section-title">
              本地季组 → TMDB 季
              <span className="ig-inline-note">连续编号的季度在这里按季切分</span>
            </div>
            <div className="ig-season-map">
              {groups.map((group) => (
                <div className="ig-season-row" key={group.key}>
                  <div className="ig-season-dir">
                    <Icon name="folder" size={14} />
                    <div>
                      <strong>{group.label}</strong>
                      <small>{group.count} 个文件 · {group.sources.length} 个来源 · {group.episode_numbers.length} 集</small>
                    </div>
                  </div>
                  <div className="ig-season-arrow">→</div>
                  {(() => {
                    // 目录名已经写明季号（或只有一组）时直接锁定，不再摆出 1-11 的下拉。
                    const pinned = (groups.length === 1 || !!group.season_from_folder) && !seasonEditing[group.key]
                    const target = Number(state.mapping[group.key]) || 0
                    if (pinned) return (
                      <div className="ig-season-target ig-season-pinned">
                        <strong>{state.autoSplit && target > 0
                          ? (state.autoSplit.total === 1 ? '第 1 季' : `第 1–${state.autoSplit.total} 季`)
                          : (target === -1 ? '忽略这一组' : (target === 0 ? '特别篇' : `第 ${target} 季`))}</strong>
                        <button className="btn ghost small-btn" onClick={() => setSeasonEditing({ ...seasonEditing, [group.key]: true })}>改</button>
                      </div>
                    )
                    // 下拉只列 TMDB 真实存在的季，不再摆 1-11 让人猜。
                    const official = expected ? Object.keys(expected).map(Number).filter((n) => Number.isInteger(n) && n >= 0) : []
                    const choices = official.length
                      ? official.slice().sort((a, b) => a - b)
                      : Array.from({ length: Math.max(1, Number(state.seasonTotal) || 1) }, (_, i) => i)
                    const current = Number(state.mapping[group.key])
                    if (current > 0 && !choices.includes(current)) choices.push(current)
                    return (
                      <label className="ig-season-target">
                        <select className={Number(state.mapping[group.key]) < 0 ? 'off' : ''}
                          value={state.mapping[group.key] ?? 1}
                          onChange={(e) => {
                            mappingTouchedRef.current[group.key] = true
                            setState({ ...state, mapping: { ...state.mapping, [group.key]: Number(e.target.value) } })
                          }}>
                          <option value={-1}>忽略这一组</option>
                          {choices.sort((a, b) => a - b).map((n) => (
                            <option key={n} value={n}>{n === 0 ? `特别篇${expected?.[0]?.episodes ? ` (${expected[0].episodes} 集)` : ''}` : `第 ${n} 季${expected?.[n]?.episodes ? ` (${expected[n].episodes} 集)` : ''}`}</option>
                          ))}
                        </select>
                      </label>
                    )
                  })()}
                </div>
              ))}
            </div>
            <div className="ig-total-line">
              <Icon name="check" size={13} />
              {activeGroups.length} 个本地季组 → {state.autoSplit ? state.autoSplit.total : Math.max(1, ...activeGroups.map((g) => Number(state.mapping[g.key]) || 1))} 季 ·
              {' '}{activeGroups.reduce((n, g) => n + g.episode_numbers.length, 0)} 集
              {ignoredGroups.length > 0 && (
                <span className="ig-total-muted">（{ignoredGroups.length} 组忽略，文件留在原处）</span>
              )}
            </div>
            {liteMode && complete && (
              <div className="ig-note">
                <Icon name="check" size={15} />
                <div>
                  <strong>集数与 TMDB 完全一致</strong>
                  <p>下一步直接生成「源 → 目标」清单，跳过逐集核对；执行仍需你确认。</p>
                </div>
              </div>
            )}
            {groups.length === 1 && (groups[0].episode_numbers.length > 12) && (
              state.autoSplit ? (
                <div className="ig-note">
                  <Icon name="scissors" size={15} />
                  <div>
                    <strong>已按 TMDB 官方集数切成 {state.autoSplit.total} 季</strong>
                    <p>{(splitAudit || []).map((a) => `第 ${a.target} 季：${a.want} 集`).join(' · ')}；预览会按这个分段生成目标路径。</p>
                  </div>
                  <button className="btn ghost small-btn" onClick={() => setState({ ...state, autoSplit: null })}>取消切分</button>
                </div>
              ) : (
                <div className="ig-note">
                  <Icon name="scissors" size={15} />
                  <div>
                    <strong>这一组是连续编号（{groups[0].episode_numbers[0]}–{groups[0].episode_numbers.slice(-1)[0]}）</strong>
                    <p>如果它其实是多季连号，可以按 TMDB 季数自动切分。</p>
                  </div>
                  <div className="ig-inline-form">
                    <input type="number" min="1" max="12" value={state.seasonTotal}
                      onChange={(e) => setState({ ...state, seasonTotal: Number(e.target.value) || 1 })} />
                    <span>季</span>
                    <button className="btn subtle small-btn" onClick={autoSplitSeasons}>切分</button>
                  </div>
                </div>
              )
            )}
          </>
        )}

        {step === sourceStep && (
          <>
            <div className="ig-season-tabs">
              {activeGroups.map((group) => (
                <button key={group.key} className={`ig-season-tab${activeGroup?.key === group.key ? ' on' : ''}`}
                  onClick={() => setSelectedSeason(group.key)}>
                  {group.label}
                  <small>{(state.sources[group.key] || []).length} 源</small>
                </button>
              ))}
            </div>
            {activeGroup && (
              <div className="ig-source-list">
                {activeGroup.sources.map((source) => {
                  const on = (state.sources[activeGroup.key] || []).includes(source.key)
                  const covered = source.episodes.length
                  const total = activeGroup.episode_numbers.length || covered
                  return (
                    <button key={source.key} className={`ig-source${on ? ' on' : ''}`}
                      onClick={() => patchGroupSources(activeGroup.key, source.key, !on)}>
                      <span className="ig-checkbox">{on && <Icon name="check" size={11} />}</span>
                      <div className="ig-source-body">
                        <strong>{source.label}</strong>
                        <small title={source.dir}>{source.dir || '根目录'}</small>
                        <div className="ig-source-tags">
                          <span className={`pill ${covered >= total ? 'green' : 'amber'}`}>{covered}/{total} 集</span>
                          {/* 单源季不跑 ffprobe，码率/质量分是 0，别显示成「0 kbps」 */}
                          {source.bitrate > 0 && <span className="pill">{fmtBitrate(source.bitrate)}</span>}
                          <span className="pill">{fmtSize(source.size)}</span>
                          {source.max_score > 0 && <span className="pill purple">最高 {source.max_score}</span>}
                        </div>
                      </div>
                    </button>
                  )
                })}
                {activeGroup.sources.length === 1 && (
                  <div className="ig-hint">单一来源，已自动采用；这一季的选源无需人工判断。</div>
                )}
              </div>
            )}
          </>
        )}

        {step === episodeStep && (
          <>
            {liteMode ? (
              <>
                <div className="ig-section-title">
                  核对集数
                  <span className="ig-inline-note">每季只有一个来源，不需要挑画质</span>
                </div>
                <div className="ig-summary-card">
                  <div className={`ig-summary-head${complete ? ' ok' : ''}`}>
                    <Icon name={auditing ? 'clock' : (complete ? 'check' : 'alert')} size={15} />
                    {auditing
                      ? '正在读取 TMDB 集数…'
                      : complete
                        ? '每季集数与 TMDB 一致，确认后即可执行'
                        : (!state.tmdb_id
                          ? '本地集数已列出，绑定 TMDB 后可自动比对'
                          : '有季度缺集或多出集号，请核对后再执行')}
                  </div>
                  {audit.map(({ group: row, target, want, have, missing, extra }) => {
                    const eps = groupEpisodes(row, state.sources[row.key] || [])
                    const bad = want > 0 && (missing.length > 0 || extra.length > 0)
                    return (
                      <div className="ig-summary-row" key={row.key}>
                        <strong>{target === 0 ? '特别篇' : `第 ${target} 季`}</strong>
                        <span className={bad ? 'ig-bad' : ''}>
                          {have} 集{want ? ` / 官方 ${want} 集` : ''}
                          {' · '}{fmtSize(eps.reduce((n, r) => n + (r.best?.size || 0), 0))}
                        </span>
                        <small>
                          {want > 0
                            ? (missing.length ? `缺 ${missing.slice(0, 6).map(fmtEp).join('、')}${missing.length > 6 ? ' 等' : ''}`
                              : extra.length ? `多出 ${extra.slice(0, 6).map(fmtEp).join('、')}`
                                : '完整')
                            : (auditing ? '读取中…' : '未绑定 TMDB，无法自动比对')}
                        </small>
                      </div>
                    )
                  })}
                </div>
                {!state.tmdb_id && (
                  <div className="ig-hint">回到「认剧」选一部 TMDB 条目，就能自动比对官方集数。</div>
                )}
                {complete && (
                  <div className="ig-note">
                    <Icon name="check" size={15} />
                    <div>
                      <strong>集数完整</strong>
                      <p>下一步只生成「源 → 目标」的文件名清单，不会删任何文件。</p>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <>
                <div className="ig-season-tabs">
                  {activeGroups.map((group) => (
                    <button key={group.key} className={`ig-season-tab${activeGroup?.key === group.key ? ' on' : ''}`}
                      onClick={() => setSelectedSeason(group.key)}>{group.label}</button>
                  ))}
                </div>
                {activeGroup && (
                  <>
                    <div className="ig-matrix-head">
                      <div className="ig-matrix-title">{activeGroup.label} · 每集选用哪个来源</div>
                      <button className="btn subtle small-btn" onClick={() => applyRecommended(activeGroup.key)}>全部用最佳</button>
                    </div>
                    {missingEps.length > 0 && (
                      <div className="ig-warn">
                        <Icon name="alert" size={14} />
                        <span>
                          有 {missingEps.length} 集在当前来源里找不到（{missingEps.slice(0, 8).map(fmtEp).join('、')}
                          {missingEps.length > 8 ? ' 等' : ''}），这些集会留在下载目录不动。
                        </span>
                      </div>
                    )}
                    <div className="ig-matrix-wrap">
                      <table className="ig-matrix">
                        <thead>
                          <tr>
                            <th>集</th>
                            {(state.sources[activeGroup.key] || []).map((key) => {
                              const source = activeGroup.sources.find((s) => s.key === key)
                              return <th key={key}>{source?.label || key}</th>
                            })}
                          </tr>
                        </thead>
                        <tbody>
                          {groupEpisodes(activeGroup, state.sources[activeGroup.key] || []).map((row) => {
                            const picked = state.picks[`${activeGroup.key}#${row.episode}`]
                            return (
                              <tr key={row.episode}>
                                <td className="ig-matrix-ep">{fmtEp(row.episode)}</td>
                                {(state.sources[activeGroup.key] || []).map((key) => {
                                  const file = row.files.find((f) => f.sourceKey === key)
                                  if (!file) return <td key={key} className="ig-matrix-missing">缺失</td>
                                  const on = picked === file.path
                                  return (
                                    <td key={key}>
                                      <button className={`ig-cell${on ? ' on' : ''}`} onClick={() => pickEpisode(activeGroup.key, row.episode, file.path)}
                                        title={file.file}>
                                        <span>{file.resolution || '—'} · {fmtBitrate(file.bitrate)}</span>
                                        <small>{fmtSize(file.size)}</small>
                                        {on && <b className="ig-cell-badge">推荐</b>}
                                      </button>
                                    </td>
                                  )
                                })}
                              </tr>
                            )
                          })}
                        </tbody>
                      </table>
                    </div>
                    <div className="ig-hint">点格子切换；默认每集取质量最高的文件。</div>
                  </>
                )}
              </>
            )}
            {!liteMode && (
              <>
                <div className="ig-section-title">未采用的来源</div>
                <div className="ig-radio-row">
                  {[['ignore', '保留在下载目录'], ['delete', '执行后删除']].map(([value, label]) => (
                    <button key={value} className={`ig-radio-card${state.unselected === value ? ' on' : ''}${value === 'delete' ? ' danger' : ''}`}
                      onClick={() => setState({ ...state, unselected: value })}>
                      <span className="ig-radio" /><div><strong>{label}</strong></div>
                    </button>
                  ))}
                </div>
              </>
            )}
          </>
        )}

        {step === previewStep && (
          <PreviewPanel preview={preview} deleteConfirm={deleteConfirm} setDeleteConfirm={setDeleteConfirm}
            autoDelete={autoDelete} />
        )}
      </div>

      <Foot
        left={<button className="btn subtle" disabled={step === 0} onClick={() => setStep(step - 1)}>上一步</button>}
        right={step === previewStep
          ? <>
              <button className="btn subtle" onClick={runPreview} disabled={busy === 'preview'}>重新预览</button>
              <button className="btn" onClick={apply} disabled={busy === 'apply' || deleteBlocked}
                title={deleteBlocked ? '请先在下方输入「删除」确认' : ''}>
                {busy === 'apply' ? '执行中…'
                  : deleteBlocked ? '需确认删除'
                  : autoDelete ? '执行并删除未采用来源' : '执行迁移'}
              </button>
            </>
          : <button className="btn" onClick={goNext} disabled={busy === 'preview'}>
              {busy === 'preview'
                ? '生成预览…'
                : (liteMode && complete && step === episodeStep - 1 ? '跳过核对，直接预览' : '下一步')}
            </button>}
      />
    </>
  )
}

/* ------------------------------------------------------------------ 系列合集 */

function CollectionWorkbench({ data, busyRow, onPatch, onSearch, onPick, onBatch, onClose }) {
  const rows = data?.children || []
  const total = data?.count || rows.length
  const done = rows.filter((r) => r.status === 'moved').length
  const pendingRows = rows.filter((r) => r.status !== 'moved' && r.status !== 'skipped')
  const readyRows = pendingRows.filter((r) => r.chosen && (r.videos || []).length)
  const batchTarget = (row) => {
    const folder = `${(row.chosen?.title || row.title || '').trim()} (${row.chosen?.year || row.year || ''})`
    const videos = row.videos || []
    if (videos.length === 1) {
      const ext = (videos[0].path || '').split('.').pop().toLowerCase() || 'mkv'
      return `电影/${folder}/${folder}${videos[0].resolution ? ` - ${videos[0].resolution}` : ''}.${ext}`
    }
    return `电影/${folder}/${folder} - part1..part${videos.length}`
  }
  return (
    <>
      <div className="ig-work-head">
        <div className="ig-head-main">
          <div className="ig-head-title">
            <h2>{data.name || '系列合集'}</h2>
            <span className="pill purple">系列电影</span>
            <span className="pill">{total} 部</span>
            {done > 0 && <span className="pill green">已入库 {done}</span>}
          </div>
          <div className="ig-head-path" title={data.path}>{data.path}</div>
        </div>
        <div className="ig-head-actions">
          <button className="btn ghost small-btn" onClick={onClose}>关闭合集</button>
        </div>
      </div>

      <div className="ig-work-body">
        <div className="ig-section-title">
          逐部确认片名与 TMDB 条目
          <span className="ig-inline-note">选中候选即加入本次迁移 · 核对下方清单后一次确认</span>
        </div>
        {data.loading && <div className="ig-empty">正在读取合集…</div>}
        <div className="ig-coll-list">
          {rows.map((row, index) => {
            const moved = row.status === 'moved'
            const skipped = row.status === 'skipped'
            return (
              <div className={`ig-coll-row${row.open ? ' open' : ''}${moved ? ' done' : ''}`} key={row.id}>
                <div className="ig-coll-main">
                  <span className="ig-coll-no">{index + 1}</span>
                  <div className="ig-coll-file">
                    <strong title={row.path}>{row.name}</strong>
                    <small>
                      {row.video_count ? `${row.video_count} 个视频` : '未找到视频'}
                      {skipped ? ' · 已跳过' : moved ? ' · 已入库' : ''}
                    </small>
                  </div>
                  <input className="ig-coll-title" value={row.title ?? ''} placeholder="片名"
                    onChange={(e) => onPatch(row.id, { title: e.target.value, query: e.target.value })}
                    onKeyDown={(e) => { if (e.key === 'Enter') onSearch(row) }}
                    disabled={moved} />
                  <div className="ig-coll-src">
                    {row.chosen
                      ? <span className="ig-coll-picked" title={row.chosen.title}>✓ {row.chosen.title}{row.chosen.year ? ` (${row.chosen.year})` : ''}</span>
                      : <span className="muted small">
                        {moved ? '已入库' : skipped ? '已跳过'
                          : row.hint?.tmdb_id ? `TMDB #${row.hint.tmdb_id}` : '未匹配 TMDB'}
                      </span>}
                  </div>
                  <div className="ig-coll-actions">
                    <button className="btn subtle small-btn" disabled={moved || row.loading}
                      onClick={() => onSearch(row)}>
                      {row.loading ? '搜索中…' : '搜 TMDB'}
                    </button>
                    {row.chosen && !moved && (
                      <button className="btn ghost small-btn" title="取消选中"
                        onClick={() => onPatch(row.id, { chosen: null, open: false })}>取消</button>
                    )}
                  </div>
                </div>

                {row.open && !moved && (
                  <div className="ig-coll-search">
                    <div className="ig-coll-searchbar">
                      <input value={row.query ?? row.title ?? ''}
                        onChange={(e) => onPatch(row.id, { query: e.target.value })}
                        onKeyDown={(e) => { if (e.key === 'Enter') onSearch(row, true) }}
                        placeholder="换个关键词再搜" />
                      <button className="btn subtle small-btn" onClick={() => onSearch(row, true)} disabled={row.loading}>
                        {row.loading ? '搜索中…' : '搜索'}
                      </button>
                    </div>
                    {!!row.results?.length && (
                      <div className="ig-coll-cands">
                        {row.results.map((cand) => (
                          <button key={cand.id} className={`ig-coll-cand${row.chosen?.id === cand.id ? ' on' : ''}`}
                            onClick={() => onPick(row.id, cand)}>
                            {cand.poster
                              ? <img src={posterUrl(cand.poster)} alt="" loading="lazy" onError={(e) => { e.currentTarget.style.display = 'none' }} />
                              : <span className="ig-coll-cand-empty"><Icon name="film" size={13} /></span>}
                            <strong>{cand.title}</strong>
                            <span className="muted small">{cand.year || '—'}</span>
                            <span className="ig-coll-score">{Math.round(Number(cand.score) || 0)}</span>
                          </button>
                        ))}
                      </div>
                    )}
                    {row.results && !row.results.length && !row.loading && (
                      <div className="ig-hint">没搜到候选，改个片名再试。</div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>

        {!!readyRows.length && (
          <div className="ig-batch">
            <div className="ig-batch-head">
              <strong>本次迁移 · {readyRows.length} 部</strong>
              <span>核对「源 → 目标」后一次确认</span>
            </div>
            <div className="ig-batch-list">
              {readyRows.map((row) => (
                <div className="ig-batch-row" key={row.id}>
                  <span className="ig-batch-src" title={(row.videos[0]?.path) || ''}>
                    {(row.videos[0]?.path || row.name).split('/').pop()}
                  </span>
                  <Icon name="chevron" size={12} />
                  <span className="ig-batch-dst">{batchTarget(row)}</span>
                </div>
              ))}
            </div>
            {pendingRows.length > readyRows.length && (
              <div className="ig-note warn">还有 {pendingRows.length - readyRows.length} 部没选中 TMDB，不会参与本次迁移。</div>
            )}
          </div>
        )}
        {!!total && done === total && (
          <div className="ig-note">
            <Icon name="check" size={15} />
            <div><strong>合集已全部入库</strong><p>关闭合集，继续整理清单里的下一条。</p></div>
          </div>
        )}
      </div>
      <Foot left={null} right={<>
        <span className="ig-hint">共 {total} 部 · 已入库 {done} 部</span>
        <button className="btn" disabled={!readyRows.length || busyRow === 'batch'} onClick={onBatch}>
          {busyRow === 'batch' ? '迁移中…' : `确认迁移（${readyRows.length} 部）`}
        </button>
      </>} />
    </>
  )
}

/* ------------------------------------------------------------------ 音乐/待确认 */

function SimpleWorkbench({ item, flash, reload, startTask, onSkip, onRemove, onSplit, onBackToCollection }) {
  const [busy, setBusy] = useState('')
  if (!item) return null
  const setKind = async (kind) => {
    setBusy(kind)
    try {
      const res = await api.ingestUpdateItem(item.id, { kind })
      const count = res.split?.created?.length || 0
      flash(kind === 'movie' && count ? `已拆出 ${count} 部影片` : '类型已更新')
      if (kind === 'movie' && count && onSplit) await onSplit(item.id)
      else await reload()
    } catch (e) { flash(e.message) } finally { setBusy('') }
  }
  const identify = async () => {
    setBusy('identify')
    try {
      await api.ingestIdentify([item.id])
      flash('已完成识别，可再点一次查看候选')
      await reload()
    } catch (e) { flash(e.message) } finally { setBusy('') }
  }
  // 音乐：按文件名/标签归到「音乐/歌手/专辑」，歌词随迁，迁移完成自动刮削。
  const applyMusic = async () => {
    setBusy('music')
    try {
      const res = await api.ingestApply([item.id])
      if (res.task_id && startTask) startTask(res.task_id, null, '整理音乐并刮削')
      flash('已开始整理音乐，完成后自动刮削')
      await reload()
    } catch (e) { flash(e.message) } finally { setBusy('') }
  }
  return (
    <>
      <WorkHead item={item} detail={{ ...item, kind: item.kind, path: item.path, size: item.size }}>
        {onBackToCollection && (
          <button className="btn ghost small-btn" onClick={onBackToCollection}>返回合集</button>
        )}
        <button className="btn ghost small-btn" onClick={onSkip}>跳过</button>
        <button className="btn ghost small-btn" onClick={onRemove}><Icon name="trash" size={13} />移除</button>
      </WorkHead>
      <div className="ig-work-body">
        <div className="ig-section-title">先确定这是什么</div>
        <div className="ig-choice-grid three">
          {[['music', '音乐', 'music'], ['movie', '电影', 'film'], ['tv', '节目', 'tv']].map(([kind, label, icon]) => (
            <button key={kind} className={`ig-choice${item.kind === kind ? ' on' : ''}`} onClick={() => setKind(kind)} disabled={!!busy}>
              <div className="ig-choice-head"><Icon name={icon} size={17} /><strong>{label}</strong></div>
              <p>{kind === 'music' ? '音频文件，走后台匹配' : kind === 'movie' ? '单个或多个影片文件' : '带季/集结构的剧集'}</p>
            </button>
          ))}
        </div>
        {item.kind === 'music' && (
          <div className="ig-note">
            <Icon name="music" size={15} />
            <div><strong>整理到音乐库</strong><p>按「音乐 / 歌手 / 专辑」生成文件，同名 .lrc 歌词随迁，完成后自动刮削。</p></div>
            <button className="btn" onClick={applyMusic} disabled={!!busy}>
              {busy === 'music' ? '整理中…' : '整理并刮削'}
            </button>
          </div>
        )}
        {!!item.reason && <div className="ig-hint">判定依据：{item.reason}</div>}
      </div>
      <Foot left={null} right={<span className="ig-hint">选择类型后可继续整理</span>} />
    </>
  )
}
