import React, { useEffect, useRef, useState } from 'react'
import { api, deleteConfirm, videoDupConfirm } from './api'
import { notify } from './notify'
import { assetUrl, tmdbProxy } from './mediaAssets'
import { BrandIcon, SourceSelect } from './brandIcons'

export const FIELD_LABELS = {
  title: '标题', artist: '艺术家', album_artist: '专辑艺术家', album: '专辑',
  genre: '流派', year: '年份', track: '曲目号', disc: '碟号', composer: '作曲',
  comment: '注释', lyrics: '歌词', language: '语言', bpm: 'BPM', copyright: '版权',
}

// 评分统一显示一位小数；0 / 空值视为未评分。
export function formatRating(value, fallback = '-') {
  if (value === null || value === undefined || value === '') return fallback
  const n = Number(value)
  if (!Number.isFinite(n) || n <= 0) return fallback
  return n.toFixed(1)
}

// 影视刮削可配置项（电影/节目共用），顺序与后端 field_map / 图片类型一致。
export const VIDEO_SCRAPE_FIELDS = [
  ['title', '标题'], ['original_title', '原题目'], ['year', '年份'], ['release_date', '发行日期'],
  ['overview', '简介'], ['tagline', '副标题'], ['rating', '评分'], ['runtime', '片长'],
  ['genres', '类型'], ['countries', '国家/地区'], ['languages', '语言'], ['studios', '工作室'],
  ['networks', '播出网络'], ['status', '状态'], ['certification', '分级'],
]
export const VIDEO_SCRAPE_IMAGES = [
  ['poster', '海报'], ['fanart', '背景图'], ['banner', '横幅 / Logo'],
  ['season', '季海报'], ['thumb', '分集剧照'],
]
export const VIDEO_SCRAPE_KEYS = [
  ...VIDEO_SCRAPE_FIELDS.map(([k]) => k), ...VIDEO_SCRAPE_IMAGES.map(([k]) => k),
]
// 默认全部勾选：所有字段 + 所有图片类型，打开刮削即可直接确定。
export const DEFAULT_VIDEO_SCRAPE_CONTENT = VIDEO_SCRAPE_KEYS.join(',')

export function parseScrapePrefs(value) {
  // 显式保存的空串表示"什么都不刮"，不能回退到默认，否则清空选择无效。
  const raw = (value === undefined || value === null)
    ? DEFAULT_VIDEO_SCRAPE_CONTENT : String(value)
  return new Set(raw.split(',').map((x) => x.trim()).filter(Boolean))
}

export function serializeScrapePrefs(fields, images) {
  return VIDEO_SCRAPE_KEYS.filter((k) => fields[k] || images[k]).join(',')
}

// 统一主题应用入口：light / dark / system
export function applyTheme(mode) {
  const media = window.matchMedia?.('(prefers-color-scheme: dark)')
  const dark = mode === 'dark' || (mode === 'system' && !!media?.matches)
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
}

// Dialog 栈：同时打开多个弹窗时，只有最上层响应 Esc，关闭后焦点回到触发元素。
const dialogStack = []
export function Modal({ title, onClose, children, wide = false, className = '' }) {
  const boxRef = useRef(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useEffect(() => {
    const token = Symbol('dialog')
    const previous = document.activeElement
    dialogStack.push(token)
    const oldOverflow = document.body.style.overflow
    if (dialogStack.length === 1) document.body.style.overflow = 'hidden'
    const onKey = (e) => {
      if (e.key === 'Escape' && dialogStack[dialogStack.length - 1] === token) {
        e.stopPropagation()
        closeRef.current?.()
      }
    }
    document.addEventListener('keydown', onKey)
    const first = boxRef.current?.querySelector('input:not([type="hidden"]), select, textarea, button')
    first?.focus({ preventScroll: true })
    return () => {
      document.removeEventListener('keydown', onKey)
      const at = dialogStack.indexOf(token)
      if (at >= 0) dialogStack.splice(at, 1)
      if (!dialogStack.length) document.body.style.overflow = oldOverflow
      if (previous?.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div ref={boxRef} role="dialog" aria-modal="true" aria-label={typeof title === 'string' ? title : undefined}
        className={`modal ${wide ? 'wide' : ''} ${className}`} onMouseDown={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">×</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  )
}

export function TaskPanel({ taskId, onDone, compact = false }) {
  const [task, setTask] = useState(null)
  const [notified, setNotified] = useState(false)
  useEffect(() => {
    let alive = true
    const poll = async () => {
      try {
        const data = await api.task(taskId)
        if (!alive) return
        setTask(data)
        if (['done', 'failed', 'cancelled'].includes(data.status) && !notified) {
          setNotified(true)
          onDone?.(data)
        }
        if (!['done', 'failed', 'cancelled'].includes(data.status)) {
          setTimeout(poll, 500)
        }
      } catch (_) {}
    }
    poll()
    return () => { alive = false }
  }, [taskId])
  return (
    <div className={`task-panel${compact ? ' compact' : ''}`}>
      <div className="task-line">
        <span className={`status ${task?.status || 'running'}`}>{task?.status || '启动中'}</span>
        <span className="task-message">{task?.message || '正在处理…'}</span>
        {compact && !!task?.errors?.length && (
          <span className="task-error-count">失败 {task.errors.length}</span>
        )}
      </div>
      <div className={`progress${task?.total ? '' : ' indeterminate'}`}>
        <div style={task?.total ? { width: `${Math.min(100, ((task.done || 0) / task.total) * 100)}%` } : undefined} />
      </div>
      {!compact && (
        <>
          <div className="muted small">
            {task?.total ? `${task.done || 0} / ${task.total}` : (task?.status === 'done' ? '已完成' : '正在计算进度…')}
            {!!task?.errors?.length && <span className="task-error-count"> · 失败 {task.errors.length}</span>}
          </div>
          {!!task?.errors?.length && (
            <ul className="error-list">{task.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
          )}
          {task && !['done', 'failed', 'cancelled'].includes(task.status) && (
            <button className="btn subtle" onClick={() => api.cancelTask(taskId)}>取消任务</button>
          )}
        </>
      )}
    </div>
  )
}

export function BatchModal({ ids, settings, onClose, onStarted }) {
  const [values, setValues] = useState({})
  const [enabled, setEnabled] = useState({})
  const [rules, setRules] = useState({ find: '', replace: '', regex: false, convert: '', filename: '' })
  const [useRule, setUseRule] = useState(false)
  const [taskId, setTaskId] = useState(null)

  const submit = async () => {
    const updates = {}
    Object.keys(enabled).forEach((key) => { if (enabled[key]) updates[key] = values[key] || '' })
    const built = []
    if (rules.find) built.push({ type: 'replace', field: 'title', find: rules.find, replace: rules.replace, regex: rules.regex })
    if (rules.convert) built.push({ type: 'convert', field: 'title', mode: rules.convert })
    if (rules.filename) built.push({ type: 'filename', pattern: rules.filename })
    try {
      const res = await api.batchUpdate({
        ids, updates, options: { rules: useRule ? built : [] },
      })
      setTaskId(res.task_id)
      onStarted?.(res.task_id)
    } catch (e) { alert(e.message) }
  }

  return (
    <Modal title={`批量编辑 · 已选 ${ids.length} 首`} onClose={onClose} wide>
      {taskId ? <TaskPanel taskId={taskId} onDone={onClose} /> : (
        <>
          <p className="muted">只在勾选的字段上写入新值，留空会清空该字段。所有写入都会自动备份。</p>
          <div className="grid three">
            {Object.entries(FIELD_LABELS).filter(([k]) => k !== 'lyrics').map(([key, label]) => (
              <label className="check-field" key={key}>
                <input type="checkbox" checked={!!enabled[key]} onChange={(e) => setEnabled({ ...enabled, [key]: e.target.checked })} />
                <span className="field-label">{label}</span>
                <input value={values[key] || ''} disabled={!enabled[key]} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />
              </label>
            ))}
          </div>
          <hr />
          <label className="check-field">
            <input type="checkbox" checked={useRule} onChange={(e) => setUseRule(e.target.checked)} />
            <strong>使用文本规则（对每首歌的现有值计算）</strong>
          </label>
          {useRule && (
            <div className="rule-box">
              <div className="row">
                <input placeholder="查找" value={rules.find} onChange={(e) => setRules({ ...rules, find: e.target.value })} />
                <input placeholder="替换为" value={rules.replace} onChange={(e) => setRules({ ...rules, replace: e.target.value })} />
                <label className="inline"><input type="checkbox" checked={rules.regex} onChange={(e) => setRules({ ...rules, regex: e.target.checked })} />正则</label>
              </div>
              <div className="row">
                <select value={rules.convert} onChange={(e) => setRules({ ...rules, convert: e.target.value })}>
                  <option value="">简繁转换</option>
                  <option value="zh-cn">转为简体</option>
                  <option value="zh-tw">转为繁体</option>
                </select>
                <input placeholder="文件名解析正则，例如 (?P&lt;artist&gt;.*) - (?P&lt;title&gt;.*)" value={rules.filename} onChange={(e) => setRules({ ...rules, filename: e.target.value })} />
              </div>
            </div>
          )}
          <div className="modal-actions">
            <button className="btn" onClick={submit} disabled={!ids.length}>开始写入</button>
            <button className="btn subtle" onClick={onClose}>取消</button>
          </div>
        </>
      )}
    </Modal>
  )
}

const BATCH_FIELDS = [
  ['title', '标题'], ['artist', '艺术家'], ['album', '专辑'],
  ['album_artist', '专辑艺术家'], ['year', '年份'], ['track', '曲目号'], ['disc', '碟号'],
]

export function BatchScrapeModal({ ids, settings, onClose, onStarted, onDone }) {
  const [provider, setProvider] = useState(settings?.scraper_provider || 'netease')
  const [providers, setProviders] = useState([])
  const [kind, setKind] = useState('song')
  const [minScore, setMinScore] = useState(60)
  const [onlyEmpty, setOnlyEmpty] = useState(true)
  const [fetchLyrics, setFetchLyrics] = useState(true)
  const [artistArtwork, setArtistArtwork] = useState(true)
  const [skipScraped, setSkipScraped] = useState(true)
  const [fields, setFields] = useState(BATCH_FIELDS.map(([k]) => k))
  const [taskId, setTaskId] = useState(null)
  const [task, setTask] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => { api.scrapers().then(setProviders).catch(() => {}) }, [])

  useEffect(() => {
    if (!taskId) return
    let alive = true
    let notified = false
    const poll = async () => {
      try {
        const data = await api.task(taskId)
        if (!alive) return
        setTask(data)
        if (['done', 'failed', 'cancelled'].includes(data.status)) {
          if (!notified) { notified = true; onDone?.() }
        } else {
          setTimeout(poll, 500)
        }
      } catch (_) {}
    }
    poll()
    return () => { alive = false }
  }, [taskId])

  const toggleField = (key) => setFields((prev) =>
    prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]
  )

  const submit = async () => {
    if (!fields.length) { setError('请至少选择一个要写入的字段'); return }
    try {
      const res = await api.batchScrape({
        ids,
        options: {
          provider, kind, min_score: Number(minScore) / 100,
          only_empty: onlyEmpty ? '1' : '0',
          fetch_lyrics: fetchLyrics, fields,
          artist_artwork: artistArtwork ? '1' : '0',
          skip_scraped: skipScraped ? '1' : '0',
        },
      })
      setError(''); setTaskId(res.task_id); onStarted?.(res.task_id)
    } catch (e) { setError(e.message) }
  }

  const running = taskId && !['done', 'failed', 'cancelled'].includes(task?.status || 'running')
  const results = task?.result || []
  const counts = {
    ok: results.filter((r) => r.status === 'ok').length,
    skipped: results.filter((r) => r.status === 'skipped').length,
    failed: results.filter((r) => r.status === 'failed').length,
  }
  const artworkSummary = results.find((r) => r._kind === 'artwork_summary')

  return (
    <Modal title={`批量刮削 · 已选 ${ids.length} 首`} onClose={onClose} wide>
      {!taskId ? (
        <>
          <p className="muted">对每首曲目自动搜索、挑选最匹配的候选并写入元数据。低分匹配会跳过，不会误写。刮削仅修改标签、不改动音频流，因此不生成整文件备份（可在操作记录中查看字段变更）；手动编辑仍会备份。</p>
          <div className="grid two">
            <label className="stacked"><span>数据源</span>
              <SourceSelect value={provider} onChange={(e) => setProvider(e.target.value)}>
                {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </SourceSelect>
            </label>
            <label className="stacked"><span>搜索方式</span>
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option value="song">按歌曲名 + 艺术家（推荐）</option>
                <option value="album">按专辑名</option>
              </select>
            </label>
          </div>
          <label className="stacked"><span>最低匹配分：{minScore}%（低于此值跳过）</span>
            <input type="range" min="0" max="100" step="5" value={minScore} onChange={(e) => setMinScore(Number(e.target.value))} />
          </label>
          <div className="settings-section">
            <strong>写入字段</strong>
            <div className="grid three">
              {BATCH_FIELDS.map(([key, label]) => (
                <label className="check-field" key={key}>
                  <input type="checkbox" checked={fields.includes(key)} onChange={() => toggleField(key)} />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          </div>
          <label className="check-field"><input type="checkbox" checked={onlyEmpty} onChange={(e) => setOnlyEmpty(e.target.checked)} /><span>仅填充空白字段（保护已有元数据）</span></label>
          <label className="check-field"><input type="checkbox" checked={fetchLyrics} onChange={(e) => setFetchLyrics(e.target.checked)} /><span>同时抓取歌词</span></label>
          <label className="check-field"><input type="checkbox" checked={artistArtwork} onChange={(e) => setArtistArtwork(e.target.checked)} /><span>同时补全艺人头像（存为艺人文件夹内的 folder.jpg，Emby 会读取）</span></label>
          <label className="check-field"><input type="checkbox" checked={skipScraped} onChange={(e) => setSkipScraped(e.target.checked)} /><span>跳过已刮削完整的曲目（关闭则强制重新刮削全部）</span></label>
          {error && <p className="error">{error}</p>}
          <div className="modal-actions">
            <button className="btn" onClick={submit} disabled={!ids.length}>开始批量刮削</button>
            <button className="btn subtle" onClick={onClose}>取消</button>
          </div>
        </>
      ) : (
        <>
          <div className="task-panel">
            <div className="task-line">
              <span className={`status ${task?.status || 'running'}`}>{task?.status || '启动中'}</span>
              <span>{task?.message || '正在处理…'}</span>
            </div>
            <div className="progress"><div style={{ width: `${task?.total ? (task.done / task.total) * 100 : 100}%` }} /></div>
            <div className="muted small">{task?.done || 0} / {task?.total || ids.length}</div>
          </div>
          {!!results.length && (
            <>
              <div className="batch-result-summary">
                <span className="ok">成功 {counts.ok}</span>
                <span className="muted">跳过 {counts.skipped}</span>
                <span className="error-text">失败 {counts.failed}</span>
                {artworkSummary && <span className="ok">艺人头像 {artworkSummary.done} 首</span>}
              </div>
              <div className="batch-result-list">
                {results.filter((r) => r._kind !== 'artwork_summary').map((r) => (
                  <div key={r.id} className={`batch-result ${r.status}`}>
                    <span className="batch-status">{r.status === 'ok' ? '✓' : r.status === 'skipped' ? '–' : '×'}</span>
                    <span className="batch-title">{r.title}</span>
                    <span className="muted small">
                      {r.status === 'ok'
                        ? `→ ${r.candidate || ''}${r.album ? ' · ' + r.album : ''}${r.year ? ' · ' + r.year : ''}（匹配 ${Math.round((r.score || 0) * 100)}%）`
                        : (r.reason || '')}
                    </span>
                  </div>
                ))}
              </div>
            </>
          )}
          <div className="modal-actions">
            {running && <button className="btn subtle" onClick={() => api.cancelTask(taskId)}>取消任务</button>}
            <button className="btn" disabled={running} onClick={onClose}>完成</button>
          </div>
        </>
      )}
    </Modal>
  )
}

export function MarkScrapedModal({ ids, onClose, onDone }) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [stats, setStats] = useState(null)
  useEffect(() => { api.stats().then(setStats).catch(() => {}) }, [])

  const submit = async (body) => {
    setBusy(true); setMessage('')
    try {
      const res = await api.markScraped(body)
      await onDone?.()
      onClose?.()
      notify(`已更新 ${res.updated} 首（${res.scraped ? '标记为已刮削' : '清除标记'}）`)
    } catch (e) { setMessage(`失败：${e.message}`) }
    finally { setBusy(false) }
  }

  return (
    <Modal title="刮削标记管理" onClose={onClose}>
      <p className="muted">已标记的曲目在批量刮削时会被跳过，避免重复消耗网络请求。标记只存于本地索引，不影响音频文件。重新扫描曲库也不会清除标记。</p>
      <p className="muted small">当前已刮削完整：{stats?.scraped || 0} / {stats?.tracks || 0} 首</p>
      <div className="settings-section">
        <strong>对选中曲目（{ids.length} 首）</strong>
        <div className="row">
          <button className="btn" disabled={busy || !ids.length} onClick={() => submit({ ids, scraped: 1 })}>标记为已刮削</button>
          <button className="btn subtle" disabled={busy || !ids.length} onClick={() => submit({ ids, scraped: 0 })}>清除标记</button>
        </div>
      </div>
      <div className="settings-section">
        <strong>整库操作</strong>
        <button className="btn subtle" disabled={busy} onClick={() => submit({ all_complete: true, scraped: 1 })}>一键标记现有元数据完整的曲目</button>
        <p className="muted small">首次使用时可点此把已经齐全的曲目标记为已刮削，避免全库重新刮削。判定标准：标题、艺术家、专辑、年份都有值。</p>
      </div>
      {message && <p className="muted">{message}</p>}
      <div className="modal-actions"><button className="btn" onClick={onClose}>完成</button></div>
    </Modal>
  )
}

export function ArtistArtworkModal({ ids, settings, onClose, onStarted, onDone }) {
  const [providers, setProviders] = useState([])
  const [provider, setProvider] = useState(settings?.scraper_provider || 'netease')
  const [overwrite, setOverwrite] = useState(false)
  const [taskId, setTaskId] = useState(null)
  const [task, setTask] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => { api.scrapers().then(setProviders).catch(() => {}) }, [])
  useEffect(() => {
    if (!taskId) return
    let alive = true
    let notified = false
    const poll = async () => {
      try {
        const data = await api.task(taskId)
        if (!alive) return
        setTask(data)
        if (['done', 'failed', 'cancelled'].includes(data.status)) {
          if (!notified) { notified = true; onDone?.() }
        } else setTimeout(poll, 500)
      } catch (_) {}
    }
    poll()
    return () => { alive = false }
  }, [taskId])

  const submit = async () => {
    try {
      const res = await api.artistArtwork({
        ids, options: { provider, overwrite: overwrite ? '1' : '0' },
      })
      setError(''); setTaskId(res.task_id); onStarted?.(res.task_id)
    } catch (e) { setError(e.message) }
  }

  const running = taskId && !['done', 'failed', 'cancelled'].includes(task?.status || 'running')
  const results = task?.result || []
  const saved = results.filter((r) => r.status === 'ok')

  return (
    <Modal title={`补全艺人头像 · 已选 ${ids.length} 首`} onClose={onClose} wide>
      {!taskId ? (
        <>
          <p className="muted">按每首曲目的艺术家名搜索头像，保存为该艺人文件夹内的 <code>folder.jpg</code>，Emby 音乐库会自动读取作为艺人头像。已是 Emby 推荐的「艺人/专辑/歌曲」结构才能定位到艺人文件夹；同一艺人只下载一次。</p>
          <div className="grid two">
            <label className="stacked"><span>首选数据源（无结果时自动尝试其他源）</span>
              <SourceSelect value={provider} onChange={(e) => setProvider(e.target.value)}>
                {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </SourceSelect>
            </label>
            <label className="check-field end"><input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} /><span>覆盖已有的 folder.jpg</span></label>
          </div>
          {error && <p className="error">{error}</p>}
          <div className="modal-actions">
            <button className="btn" onClick={submit} disabled={!ids.length}>开始补全</button>
            <button className="btn subtle" onClick={onClose}>取消</button>
          </div>
        </>
      ) : (
        <>
          <div className="task-panel">
            <div className="task-line">
              <span className={`status ${task?.status || 'running'}`}>{task?.status || '启动中'}</span>
              <span>{task?.message || '正在处理…'}</span>
            </div>
            <div className="progress"><div style={{ width: `${task?.total ? (task.done / task.total) * 100 : 100}%` }} /></div>
          </div>
          {!!saved.length && (
            <div className="batch-result-list">
              {saved.slice(0, 60).map((r, i) => (
                <div key={i} className="batch-result ok">
                  <span className="batch-status">✓</span>
                  <span className="batch-title">{r.artist}</span>
                  <span className="muted small">→ {r.path}</span>
                </div>
              ))}
            </div>
          )}
          <div className="modal-actions">
            {running && <button className="btn subtle" onClick={() => api.cancelTask(taskId)}>取消任务</button>}
            <button className="btn" disabled={running} onClick={onClose}>完成</button>
          </div>
        </>
      )}
    </Modal>
  )
}

export function DeleteModal({ tracks, onClose, onConfirm }) {
  const [dontAsk, setDontAsk] = useState(false)

  const submit = () => {
    if (dontAsk) deleteConfirm.setSkip(true)
    onConfirm?.(tracks.map((t) => t.id))
  }

  return (
    <Modal title="删除本地音乐文件" onClose={onClose} wide>
      <div className="danger-banner">
        <strong>确定删除选中的 {tracks.length} 个音频文件？</strong>
        <span>文件会被移入系统废纸篓（不是永久抹除），可从废纸篓恢复。曲库索引会同步删除。</span>
      </div>
      <div className="delete-list">
        {tracks.map((t) => (
          <div key={t.id} className="muted small path">{t.artist ? `${t.artist} — ` : ''}{t.title} · {t.path}</div>
        ))}
      </div>
      <label className="check-field skip-confirm">
        <input type="checkbox" checked={dontAsk} onChange={(e) => setDontAsk(e.target.checked)} />
        <span>下次不再提醒，点击删除后直接移入废纸篓</span>
      </label>
      <div className="modal-actions">
        <button className="btn danger" onClick={submit}>确认删除</button>
        <button className="btn subtle" onClick={onClose}>取消</button>
      </div>
    </Modal>
  )
}

export function DuplicateModal({ onClose, onConfirm }) {
  const [mode, setMode] = useState('meta')
  const [groups, setGroups] = useState(null)
  const [loading, setLoading] = useState(false)
  const [selected, setSelected] = useState([])  // track ids to delete
  const [dontAsk, setDontAsk] = useState(false)
  const [error, setError] = useState('')
  const skipConfirm = deleteConfirm.shouldSkip()

  const detect = async (nextMode = mode) => {
    setLoading(true); setError(''); setSelected([])
    try {
      const data = await api.duplicates(nextMode)
      setGroups(data.groups)
    } catch (e) { setError(e.message) }
    finally { setLoading(false) }
  }
  useEffect(() => { detect('meta') }, [])

  const toggleId = (id) => setSelected((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  // 每组保留音质最高的一首（后端已按质量排序并标记 keep_id），其余全选待删
  const selectWorst = () => {
    const ids = (groups || []).flatMap((g) => g.tracks.filter((t) => !t.recommended).map((t) => t.id))
    setSelected(ids)
  }
  const clearSelection = () => setSelected([])

  const submit = () => {
    if (!selected.length) return
    if (dontAsk) deleteConfirm.setSkip(true)
    onConfirm?.(selected)
  }

  const selectedCount = selected.length

  return (
    <Modal title="重复曲目检测" onClose={onClose} wide>
      <div className="dup-toolbar">
        <div className="row">
          <button className={`btn small-btn ${mode === 'meta' ? '' : 'subtle'}`} onClick={() => { setMode('meta'); detect('meta') }}>按标签（标题+艺术家）</button>
          <button className={`btn small-btn ${mode === 'file' ? '' : 'subtle'}`} onClick={() => { setMode('file'); detect('file') }}>按文件内容（MD5）</button>
        </div>
        <div className="muted small">
          重复组已按音质排序（无损/高码率优先），★ 为建议保留项；点「每组保留音质最佳」会自动勾选其余副本。内容模式为完全相同的文件。
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {loading && <p className="muted">正在扫描重复…{mode === 'file' ? '（内容模式需计算文件哈希，文件多时请稍候）' : ''}</p>}
      {!loading && groups && (
        groups.length === 0 ? (
          <p className="muted">没有发现重复曲目。</p>
        ) : (
          <>
            <div className="dup-summary">
              <span>发现 <strong>{groups.length}</strong> 组重复，共 <strong>{groups.reduce((n, g) => n + g.count, 0)}</strong> 首</span>
              <div className="row">
                <button className="btn subtle small-btn" onClick={selectWorst}>每组保留音质最佳，其余全选</button>
                <button className="btn subtle small-btn" onClick={clearSelection}>清空选择</button>
              </div>
            </div>
            <div className="dup-groups">
              {groups.map((g) => (
                <div key={g.key} className="dup-group">
                  <div className="dup-group-title">{g.tracks[0]?.title || g.key} <span className="muted small">· {g.count} 首重复</span></div>
                  {g.tracks.map((t) => (
                    <label key={t.id} className="dup-item">
                      <input type="checkbox" checked={selected.includes(t.id)} onChange={() => toggleId(t.id)} />
                      <span className="dup-item-main">
                        <span>{t.artist ? `${t.artist} — ` : ''}{t.title}</span>
                        <span className="muted small path">{t.rel_path} · {(t.size / 1048576).toFixed(1)} MB</span>
                        <span className={`dup-quality tier-${t.quality_tier || 1}`}>{t.quality_label || `${t.format} · ${t.bitrate || '?'} kbps`}</span>
                      </span>
                      {t.recommended
                        ? <span className="dup-keep">★ 音质最佳</span>
                        : (selected.includes(t.id) ? <span className="dup-mark-del">待删</span> : null)}
                    </label>
                  ))}
                </div>
              ))}
            </div>
            {selectedCount > 0 && (skipConfirm ? (
              <div className="modal-actions">
                <button className="btn danger" onClick={submit}>移入废纸篓 ({selectedCount})</button>
              </div>
            ) : (
              <div className="dup-confirm">
                <div className="danger-banner">
                  <strong>将移入废纸篓 {selectedCount} 个文件</strong>
                  <span>文件不会永久删除，可从系统废纸篓恢复。曲库索引会同步更新。</span>
                </div>
                <label className="check-field skip-confirm">
                  <input type="checkbox" checked={dontAsk} onChange={(e) => setDontAsk(e.target.checked)} />
                  <span>下次不再提醒，确认后直接移入废纸篓</span>
                </label>
                <div className="modal-actions">
                  <button className="btn danger" onClick={submit}>确认删除</button>
                </div>
              </div>
            ))}
          </>
        )
      )}
    </Modal>
  )
}

const vdupSize = (bytes) => {
  const n = Number(bytes || 0)
  if (!n) return '—'
  return n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GB` : `${(n / 1024 ** 2).toFixed(0)} MB`
}

// 影视重复：逐组选择「保留哪一项」，只有被显式勾选的项才会进入删除提交。
export function VideoDuplicateModal({ mediaType, onClose, onConfirm }) {
  const [groups, setGroups] = useState(null)
  const [picks, setPicks] = useState({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [dontAsk, setDontAsk] = useState(false)
  const skipConfirm = videoDupConfirm.shouldSkip()

  const detect = async () => {
    setLoading(true); setError(''); setConfirming(false)
    try {
      const data = await api.videoDuplicates(mediaType)
      const list = data.groups || []
      setGroups(list)
      // 每组只留一项：默认保留后端推荐项，其余全部标记为删除；点方框可改选保留项。
      const initial = {}
      list.forEach((g) => { initial[g.key] = g.keep_id })
      setPicks(initial)
    } catch (e) { setError(e.message) }
    finally { setLoading(false) }
  }
  useEffect(() => { detect() }, [mediaType])

  // 每组只能有一个保留项，其余一律计入删除；点其它项的方框即可把它改为保留。
  const keepIdOf = (group) => picks[group.key] || group.keep_id
  const setKeep = (group, id) => setPicks((prev) => ({ ...prev, [group.key]: id }))
  const autoPick = () => setPicks(() => {
    const next = {}
    ;(groups || []).forEach((g) => { next[g.key] = g.keep_id })
    return next
  })

  const selections = (groups || [])
    .map((g) => {
      const keep_id = keepIdOf(g)
      return { key: g.key, keep_id, delete_ids: g.items.filter((i) => i.id !== keep_id).map((i) => i.id) }
    })
    .filter((s) => s.delete_ids.length > 0)
  const deleteCount = selections.reduce((n, s) => n + s.delete_ids.length, 0)
  const deletedItems = (groups || []).flatMap((g) => {
    const keep = keepIdOf(g)
    return g.items.filter((i) => i.id !== keep)
  })

  const submit = () => {
    if (!deleteCount) return
    if (dontAsk) videoDupConfirm.setSkip(true)
    onConfirm?.(selections)
  }

  return (
    <Modal title="影视重复检测" onClose={onClose} wide>
      {error && <p className="error">{error}</p>}
      {loading && <p className="muted">正在比对片名、外部 ID 与季集信息…</p>}
      {!loading && groups && (
        groups.length === 0 ? (
          <p className="muted">没有发现重复电影或节目。</p>
        ) : confirming ? (
          <>
            <div className="danger-banner">
              <strong>将移入废纸篓 {deleteCount} 个条目</strong>
              <span>只删除你在上一步勾选的版本；每组保留项不动。文件可从系统废纸篓恢复，索引同步移除。</span>
            </div>
            <div className="delete-list">
              {deletedItems.map((i) => (
                <div key={i.id} className="muted small path">{i.title} {i.year} · {i.folder || i.rel_path}</div>
              ))}
            </div>
            <label className="check-field skip-confirm">
              <input type="checkbox" checked={dontAsk} onChange={(e) => setDontAsk(e.target.checked)} />
              <span>下次不再提醒，确认后直接移入废纸篓</span>
            </label>
            <div className="modal-actions">
              <button className="btn danger" onClick={submit}>确认删除 ({deleteCount})</button>
              <button className="btn subtle" onClick={() => setConfirming(false)}>返回修改</button>
            </div>
          </>
        ) : (
          <>
            <div className="dup-toolbar">
              <div className="muted small">
                每组只保留一项：绿色勾选为保留项，红色叉号为将移入废纸篓的版本；
                点击其它项的方框即可把该项改为保留。清晰度、编码、HDR、集数等信息用于人工比对。
              </div>
              <div className="dup-summary">
                <span>发现 <strong>{groups.length}</strong> 组重复候选，待删 <strong>{deleteCount}</strong> 项</span>
                <div className="row">
                  <button className="btn subtle small-btn" onClick={autoPick}>恢复推荐保留项</button>
                  <button className="btn subtle small-btn" onClick={detect}>重新检测</button>
                </div>
              </div>
            </div>
            <div className="vdup-groups">
              {groups.map((g) => {
                const keepId = keepIdOf(g)
                const kept = g.items.find((i) => i.id === keepId)
                return (
                  <div key={g.key} className="vdup-group">
                    <div className="vdup-group-head">
                      <strong>{g.items[0]?.title || g.key}</strong>
                      <span className={`vdup-conf ${g.confidence}`}>
                        {g.confidence === 'exact' ? '同片源 / 同外部 ID' : '疑似同名 · 请人工确认'}
                      </span>
                      {(g.evidence || []).length > 0 && (
                        <span className="muted small" title="二级校验依据">{g.evidence.join(' · ')}</span>
                      )}
                      <span className="muted small">{g.media_type === 'tv' ? '节目' : '电影'} · {g.count} 项</span>
                    </div>
                    {g.items.map((i) => {
                      const isKept = i.id === keepId
                      return (
                        <div key={i.id} className={`vdup-item ${isKept ? 'kept' : 'marked'}`}>
                          <input type="checkbox" className="vdup-box" checked={isKept}
                            onChange={() => setKeep(g, i.id)}
                            title={isKept ? '保留这一项（每组必须保留一项）' : '点击改为保留这一项，其余项将被删除'} />
                          <div className="vdup-item-main">
                            <div className="vdup-line">
                              <strong>{i.title}</strong>
                              <span className="muted small">{i.year}</span>
                              {i.recommended && <span className="dup-keep">★ 推荐</span>}
                              <span className={isKept ? 'dup-mark-keep' : 'dup-mark-del'}>{isKept ? '保留' : '删除'}</span>
                            </div>
                            <div className="vdup-metrics">
                              <span>清晰度 <b>{i.resolution || '—'}</b></span>
                              <span>编码 <b>{i.codec || '—'}</b></span>
                              <span>HDR <b>{i.hdr || 'SDR'}</b></span>
                              <span>位深 <b>{i.bit_depth ? `${i.bit_depth}bit` : '—'}</b></span>
                              <span>帧率 <b>{i.frame_rate || '—'}</b></span>
                              <span>音频 <b>{i.audio_codec || '—'}{i.audio_channels ? ` ${i.audio_channels}ch` : ''}</b></span>
                              <span>码率 <b>{i.bitrate ? `${(i.bitrate / 1e6).toFixed(1)} Mbps` : '—'}</b></span>
                              <span>大小 <b>{vdupSize(i.total_size)}</b></span>
                              {g.media_type === 'tv' && <>
                                <span>集数 <b>{i.episode_count} 集</b></span>
                                <span>季数 <b>{i.season_count} 季</b></span>
                                <span>集号 <b>{i.episode_summary || '—'}</b></span>
                              </>}
                              <span>字幕 <b>{i.has_subtitle ? '有' : '无'}</b></span>
                              <span>评分 <b>{i.quality_score}</b></span>
                            </div>
                            <div className="muted small path">{i.folder || i.rel_path} · {i.quality_label}</div>
                          </div>
                        </div>
                      )
                    })}
                    <div className="vdup-keep-line">当前保留：{kept?.title || '—'}（每组保留一项，其余将移入废纸篓）</div>
                  </div>
                )
              })}
            </div>
            <div className="modal-actions">
              <button className="btn danger" disabled={!deleteCount}
                onClick={() => (skipConfirm ? submit() : setConfirming(true))}>
                移入废纸篓 ({deleteCount})
              </button>
            </div>
          </>
        )
      )}
    </Modal>
  )
}

// P2-1：全库缺集总览。只读最近一次检测快照；任务顶部复用 TaskPanel 显示进度。
export function EpisodeAuditModal({ onClose, onStarted }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [taskId, setTaskId] = useState(null)
  const [expanded, setExpanded] = useState({})

  const load = async () => {
    setLoading(true); setError('')
    try { setData(await api.episodeAudit()) }
    catch (e) { setError(e.message) }
    finally { setLoading(false) }
  }
  useEffect(() => { load() }, [])

  const start = async () => {
    try {
      const res = await api.runEpisodeAudit()
      setTaskId(res.task_id)
      onStarted?.(res.task_id, null, '缺集检测')
    } catch (e) { setError(e.message) }
  }

  const items = [...(data?.items || [])].sort((a, b) =>
    (Number(b.missing_count) || 0) - (Number(a.missing_count) || 0) ||
    String(a.title || '').localeCompare(String(b.title || ''))
  )

  return (
    <Modal title="全库缺集总览" onClose={onClose} wide>
      {error && <p className="error">{error}</p>}
      {taskId && (
        <div className="audit-task">
          <TaskPanel taskId={taskId} onDone={async () => { await load(); setTaskId(null) }} />
        </div>
      )}
      {loading && !data ? <p className="muted">正在读取最近一次检测结果…</p> : (
        <>
          <div className="dup-toolbar">
            <div className="muted small">
              按剧集聚合本地文件与 TMDB 剧集表；第 0 季（特典）不参与检测。离线时展示上次成功结果，不会清空。
            </div>
            <div className="dup-summary">
              <span>
                {data?.checked_at
                  ? <>检测于 <strong>{data.checked_at}</strong> · {data.shows || 0} 部 · 共缺 <strong>{data.missing_total || 0}</strong> 集</>
                  : <>尚无检测记录</>}
              </span>
              <button className="btn subtle small-btn" disabled={!!taskId} onClick={start}>
                {taskId ? '检测中…' : '重新检测全库'}
              </button>
            </div>
          </div>
          {!items.length ? (
            <p className="muted">还没有检测记录。点「重新检测全库」生成一次快照。</p>
          ) : (
            <div className="audit-list">
              {items.map((item) => {
                const open = !!expanded[item.title_id]
                const missing = item.missing || []
                return (
                  <div key={item.title_id} className={`audit-show${item.missing_count ? ' has-missing' : ''}`}>
                    <button className="audit-head" onClick={() => setExpanded((s) => ({ ...s, [item.title_id]: !open }))}>
                      <span className={`audit-badge${item.missing_count ? ' warn' : ''}`}>
                        {item.error ? '检测失败' : (item.missing_count ? `缺 ${item.missing_count} 集` : '已齐全')}
                      </span>
                      <strong>{item.title || '未命名剧集'}</strong>
                      <span className="muted small">{item.year}</span>
                      <span className="muted small audit-numbers">
                        本地 {item.local_total || 0} / 远端 {item.remote_total || 0} · 本地多出 {item.local_only || 0}
                      </span>
                      <span className="audit-caret">{open ? '▾' : '▸'}</span>
                    </button>
                    {open && (
                      <div className="audit-detail">
                        {item.error && <p className="error">{item.error}（保留上次成功结果）</p>}
                        {!missing.length && !item.error && <p className="muted small">没有缺失的正片集数。</p>}
                        {!!missing.length && (
                          <div className="audit-episodes">
                            {missing.map((ep) => (
                              <span key={`${ep.season}-${ep.episode}`} className="audit-ep">
                                S{String(ep.season).padStart(2, '0')}E{String(ep.episode).padStart(2, '0')}
                                {ep.title ? ` · ${ep.title}` : ''}
                                {ep.air_date ? ` (${ep.air_date})` : ''}
                              </span>
                            ))}
                          </div>
                        )}
                        <div className="muted small">检测时间 {item.checked_at || '—'} · 来源 {item.provider || 'tmdb'}</div>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </>
      )}
    </Modal>
  )
}

const SCRAPE_DIFF_FIELDS = [
  ['title', '标题'], ['artist', '艺术家'], ['album', '专辑'],
  ['album_artist', '专辑艺术家'], ['year', '年份'], ['track', '曲目号'], ['disc', '碟号'],
]

export function ScrapeModal({ track, ids, onClose, onStarted, onDone }) {
  const [providers, setProviders] = useState([])
  const [provider, setProvider] = useState('')
  const [query, setQuery] = useState(track?.title || '')
  const [kind, setKind] = useState('album')
  const [result, setResult] = useState(null)
  const [detail, setDetail] = useState(null)
  const [chosen, setChosen] = useState(null)
  const [index, setIndex] = useState(0)
  const [taskId, setTaskId] = useState(null)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(null)
  const [artistArtwork, setArtistArtwork] = useState(true)

  useEffect(() => {
    api.scrapers().then((list) => {
      setProviders(list)
      setProvider((list[0] || {}).id || 'netease')
    }).catch(() => {})
  }, [])

  const matched = detail?.tracks?.[index]
  const current = track?.current_tags || {}

  const search = async () => {
    setError(''); setDetail(null); setResult(null); setChosen(null)
    try { setResult(await api.scrapeSearch({ provider, query, kind })) }
    catch (e) { setError(e.message) }
  }
  const openDetail = async (candidate) => {
    setChosen(candidate); setError('')
    try {
      const data = await api.scrapeDetail({ provider, candidate, track_id: track?.id })
      setDetail(data)
      setIndex(data.suggested_index ?? 0)
      if (data.error) setError(data.error)
    } catch (e) { setError(e.message) }
  }
  const apply = async () => {
    if (!matched || !track) { setError('请先选择一首本地曲目和一个刮削结果'); return }
    const filled = SCRAPE_DIFF_FIELDS.filter(([key]) => (matched[key] || '') && (matched[key] !== current[key]))
      .map(([key, label]) => label)
    setSaved({ count: 1, fields: filled })
    try {
      const res = await api.scrapeApply({ track_id: track.id, provider, candidate: chosen, detail, matched, options: { artist_artwork: artistArtwork ? '1' : '0' } })
      setTaskId(res.task_id)
      onStarted?.(res.task_id)
    } catch (e) { setError(e.message); setSaved(null) }
  }
  const applyBatch = async () => {
    if (!detail) return
    setSaved({ count: ids.length, fields: ['标题', '艺术家', '专辑', '年份'] })
    try {
      const res = await api.scrapeApplyBatch({ ids, provider, candidate: chosen, detail, options: { artist_artwork: artistArtwork ? '1' : '0' } })
      setTaskId(res.task_id)
      onStarted?.(res.task_id)
    } catch (e) { setError(e.message); setSaved(null) }
  }

  return (
    <Modal title="在线刮削" onClose={onClose} wide>
      {taskId ? <TaskPanel taskId={taskId} onDone={async (task) => {
        await onDone?.()
        onClose?.()
      }} /> : (
        <>
          <div className="row">
            <SourceSelect value={provider} onChange={(e) => setProvider(e.target.value)}>
              {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            </SourceSelect>
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="album">按专辑</option>
              <option value="song">按歌曲</option>
            </select>
            <input className="grow" placeholder="搜索关键词" value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && search()} />
            <button className="btn" onClick={search}>搜索</button>
          </div>
          <label className="check-field"><input type="checkbox" checked={artistArtwork} onChange={(e) => setArtistArtwork(e.target.checked)} /><span>保存时同步补全艺人头像（存为艺人文件夹内的 folder.jpg，Emby 会读取）</span></label>
          {error && <p className="error">{error}</p>}
          {result?.candidates?.length > 0 && (
            <>
              <p className="muted small">单击结果展开预览，双击直接用它写入当前曲目。搜索结果仅是预览，必须点「保存」或双击才会写入文件。</p>
              <div className="candidate-list">
                {result.candidates.map((c, i) => (
                  <button key={i} className={`candidate ${chosen?.id === c.id ? 'active' : ''}`}
                    onClick={() => openDetail(c)}
                    onDoubleClick={async () => {
                      setChosen(c); setError('')
                      try {
                        const data = await api.scrapeDetail({ provider, candidate: c, track_id: track?.id })
                        setDetail(data); setIndex(data.suggested_index ?? 0)
                        if (!track) { setError('请先选择一首本地曲目'); return }
                        const picked = (data.tracks || [])[data.suggested_index ?? 0]
                        if (!picked) { setError('该结果没有可写入的曲目'); return }
                        const filled = SCRAPE_DIFF_FIELDS.filter(([key]) => (picked[key] || '') && (picked[key] !== current[key])).map(([key, label]) => label)
                        setSaved({ count: 1, fields: filled })
                        const res = await api.scrapeApply({ track_id: track.id, provider, candidate: c, detail: data, matched: picked, options: { artist_artwork: artistArtwork ? '1' : '0' } })
                        setTaskId(res.task_id); onStarted?.(res.task_id)
                      } catch (e) { setError(e.message); setSaved(null) }
                    }}>
                    <span className="candidate-name">{c.name}</span>
                    <span className="muted small">{c.artist} · {c.year || '年份未知'} · {c.kind === 'album' ? '专辑' : '歌曲'}</span>
                  </button>
                ))}
              </div>
            </>
          )}
          {detail && (
            <div className="detail-result">
              <h3>{detail.album || chosen?.name} <span className="muted small">{detail.album_artist}{detail.year ? ' · ' + detail.year : ''}</span></h3>
              {(detail.error || detail.degraded) && (
                <p className="warn">{detail.error || '数据源详情受限，已用搜索结果补全专辑/年份/封面，曲目请用下方列表核对。'}</p>
              )}
              {detail.tracks?.length > 0 ? (
                <>
                  {detail.suggested_index == null && (
                    <p className="warn">没有自动匹配到高相似度曲目，请手动选择下面正确的那一首，再点保存。</p>
                  )}
                  {saved && <p className="saved-hint">正在写入 {saved.count} 首：{saved.fields.length ? saved.fields.join('、') : '所选字段'}（完成后详情会自动刷新）</p>}
                  <div className="save-row">
                    <div className="muted small">写入目标：{track ? `${track.title}${track.artist ? ' — ' + track.artist : ''}` : '未选择曲目'}</div>
                    <div className="row">
                      <button className="btn" disabled={!track || !matched} onClick={apply}>保存并写入当前曲目</button>
                      {ids.length > 1 && (
                        <button className="btn subtle" onClick={applyBatch}>按相似度写入选中的 {ids.length} 首</button>
                      )}
                    </div>
                  </div>
                  <label className="stacked">
                    <span>刮削结果曲目（按与当前曲目的相似度排序）</span>
                    <select value={index} onChange={(e) => setIndex(Number(e.target.value))}>
                      {detail.tracks.map((t, i) => (
                        <option key={i} value={i}>
                          {i === detail.suggested_index ? '★ ' : ''}{t.track ? t.track + '. ' : ''}{t.title} — {t.artist}（匹配 {t.match_score != null ? Math.round(t.match_score * 100) + '%' : '-'}）
                        </option>
                      ))}
                    </select>
                  </label>
                  <table className="diff-table">
                    <thead><tr><th>字段</th><th>当前值</th><th>刮削值</th></tr></thead>
                    <tbody>
                      {SCRAPE_DIFF_FIELDS.map(([key, label]) => {
                        const before = current[key] || ''
                        const after = matched?.[key] || ''
                        return (
                          <tr key={key} className={before !== after && after ? 'changed' : ''}>
                            <td>{label}</td><td>{before || '—'}</td><td>{after || '—'}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </>
              ) : <p className="muted">该结果没有曲目信息，换一个结果试试。</p>}
            </div>
          )}
        </>
      )}
    </Modal>
  )
}

const EMBY_TEMPLATE = '{album_artist}/{album}/{track:02d} - {title}'
const TEMPLATE_PRESETS = [
  { label: 'Emby 推荐（艺术家/专辑/曲目号 - 标题）', value: EMBY_TEMPLATE },
  { label: '带年份专辑（艺术家/年份 - 专辑/曲目号 - 标题）', value: '{album_artist}/{year} - {album}/{track:02d} - {title}' },
  { label: '含碟号（艺术家/专辑/Disc-曲目 标题）', value: '{album_artist}/{album}/{disc:02d}-{track:02d} {title}' },
]

export function OrganizeModal({ ids, sourceId, settings, sources = [], onClose, onStarted, onDone }) {
  const [template, setTemplate] = useState(settings.organize_template || EMBY_TEMPLATE)
  const [targetRoot, setTargetRoot] = useState('')
  const [rootWarning, setRootWarning] = useState('')
  const [policy, setPolicy] = useState(settings.collision_policy || 'skip')
  const [plans, setPlans] = useState(null)
  const [cleanupRoots, setCleanupRoots] = useState([])
  const [cleanEmpty, setCleanEmpty] = useState(true)
  const [emptyDirs, setEmptyDirs] = useState(null)
  const [taskId, setTaskId] = useState(null)
  const [taskPhase, setTaskPhase] = useState('')
  const [error, setError] = useState('')

  // 目标根目录若落在数据源的二级及以上子目录，整理会把全库集中塞进该子目录（历史事故场景）
  const targetRootWarning = (value) => {
    const norm = (p) => String(p || '').replace(/\\/g, '/').replace(/\/+$/, '')
    const target = norm(value)
    if (!target) return ''
    for (const s of sources) {
      const base = norm(s.path)
      if (!base) continue
      if (target === base) return ''
      if (target.startsWith(base + '/')) {
        const depth = target.slice(base.length + 1).split('/').filter(Boolean).length
        if (depth >= 2) {
          return `目标根目录「${value}」是数据源「${s.name || base}」下的 ${depth} 级子目录。整理会把选中的曲目全部集中移动到这个子目录内，而非各自的专辑目录（曾导致全库被塞进单个子目录）。建议留空，或填写数据源根目录：${base}`
        }
      }
    }
    return ''
  }

  const changeTargetRoot = (value) => {
    setTargetRoot(value)
    setRootWarning(targetRootWarning(value))
  }

  const confirmRootWarning = () => {
    const warn = targetRootWarning(targetRoot)
    setRootWarning(warn)
    return !warn || window.confirm(`${warn}\n\n仍要继续吗？`)
  }

  const loadEmptyDirs = async (roots) => {
    if (!roots.length) { setEmptyDirs([]); return }
    try {
      const res = await api.findEmptyDirs({ roots })
      setEmptyDirs(res.dirs)
    } catch (_) { setEmptyDirs([]) }
  }

  const preview = async () => {
    setError('')
    if (!confirmRootWarning()) return
    try {
      const res = await api.organizePreview({
        ids: ids.length ? ids : [], source_id: ids.length ? null : sourceId,
        template, target_root: targetRoot, collision_policy: policy,
      })
      setPlans(res.plans)
      setCleanupRoots(res.cleanup_roots || [])
      if (cleanEmpty) loadEmptyDirs(res.cleanup_roots || [])
    } catch (e) { setError(e.message) }
  }

  const execute = async () => {
    if (!confirmRootWarning()) return
    try {
      const res = await api.organizeExecute({ plans: plans.filter((p) => p.action !== 'unchanged') })
      setTaskPhase('organize'); setTaskId(res.task_id); onStarted?.(res.task_id)
    } catch (e) { setError(e.message) }
  }

  const handleTaskDone = async () => {
    if (taskPhase === 'organize' && cleanEmpty && cleanupRoots.length) {
      // 整理完成后再清理留下的空文件夹（自底向上，只删完全空的目录）
      try {
        const res = await api.cleanEmptyDirs({ roots: cleanupRoots })
        if (res.count > 0) {
          setTaskPhase('cleanup'); setTaskId(res.task_id); onStarted?.(res.task_id)
          return
        }
      } catch (_) {}
    }
    onDone?.()
    onClose()
  }

  const changeTemplate = (value) => {
    setTemplate(value)
  }

  return (
    <Modal title="整理与重命名" onClose={onClose} wide>
      {taskId ? <TaskPanel taskId={taskId} onDone={handleTaskDone} /> : (
        <>
          <div className="row">
            <label className="stacked grow"><span>模板预设</span>
              <select value={TEMPLATE_PRESETS.some((p) => p.value === template) ? template : '__custom'} onChange={(e) => { if (e.target.value !== '__custom') changeTemplate(e.target.value) }}>
                {TEMPLATE_PRESETS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
                <option value="__custom">自定义…</option>
              </select>
            </label>
            <button className="btn subtle small-btn" style={{ alignSelf: 'flex-end' }} onClick={() => changeTemplate(EMBY_TEMPLATE)}>恢复 Emby 默认</button>
          </div>
          <p className="muted small">可用变量：{"{artist} {album_artist} {album} {year} {disc:02d} {track:02d} {title} {genre} {ext}"}</p>
          <label className="stacked"><span>路径模板</span><input value={template} onChange={(e) => setTemplate(e.target.value)} /></label>
          <div className="row">
            <label className="stacked grow"><span>目标根目录（留空使用当前目录）</span><input value={targetRoot} onChange={(e) => changeTargetRoot(e.target.value)} placeholder="/Volumes/Music" /></label>
            <label className="stacked"><span>重名策略</span>
              <select value={policy} onChange={(e) => setPolicy(e.target.value)}>
                <option value="skip">跳过</option>
                <option value="rename">自动改名</option>
                <option value="overwrite">覆盖</option>
              </select>
            </label>
          </div>
          {rootWarning && <div className="path-warning"><strong>目录层级提醒</strong><span>{rootWarning}</span></div>}
          <label className="check-field"><input type="checkbox" checked={cleanEmpty} onChange={(e) => { setCleanEmpty(e.target.checked); if (e.target.checked && cleanupRoots.length) loadEmptyDirs(cleanupRoots) }} /><span>整理后清除空文件夹（只删完全空的目录，移入废纸篓可恢复）</span></label>
          {cleanEmpty && emptyDirs && emptyDirs.length > 0 && (
            <div className="muted small empty-dir-preview">检测到 {emptyDirs.length} 个空文件夹：{emptyDirs.slice(0, 5).map((d) => <div key={d} className="path">{d}</div>)}{emptyDirs.length > 5 && <div>…等</div>}</div>
          )}
          <button className="btn" onClick={preview}>预览变更</button>
          {error && <p className="error">{error}</p>}
          {plans && (
            <div className="plan-list">
              <div className="muted small">共 {plans.length} 项，其中 {plans.filter((p) => p.action !== 'unchanged').length} 项需变更</div>
              {plans.slice(0, 100).map((p, i) => (
                <div className="plan" key={i}>
                  <span className={`tag ${p.action}`}>{p.action}</span>
                  <div><div>{p.artist} — {p.title}</div><div className="muted small">{p.source} → {p.target}</div>{p.reason && <div className="small muted">{p.reason}</div>}</div>
                </div>
              ))}
              <button className="btn" onClick={execute} disabled={!plans.some((p) => p.action !== 'unchanged')}>执行整理</button>
            </div>
          )}
        </>
      )}
    </Modal>
  )
}

// 设置菜单按「做什么」而不是「哪类媒体」归拢：同类功能放在同一分组下，
// 所有分组默认展开，点到即用。影视刮削器电影/节目共用一套配置，只保留一个入口。
const SETTINGS_TREE = [
  { id: 'library', label: '媒体库', children: [
    { id: 'media-roots', label: '媒体库根目录' },
    { id: 'music-dirs', label: '音乐目录' },
    { id: 'movie-dirs', label: '电影目录' },
    { id: 'tv-dirs', label: '节目目录' },
  ] },
  { id: 'scraping', label: '刮削', children: [
    { id: 'music-scraper', label: '音乐刮削源' },
    { id: 'music-images', label: '音乐封面与歌词' },
    { id: 'video-scraper', label: '影视刮削器（电影/节目共用）' },
  ] },
  { id: 'automation', label: '自动化', children: [
    { id: 'auto-flows', label: '扫描 → 刮削 → 整理' },
    { id: 'auto-rename', label: '刮削后自动整理' },
  ] },
  { id: 'organizing', label: '整理与命名', children: [
    { id: 'music-organize', label: '音乐整理模板' },
  ] },
  { id: 'system', label: '系统与数据', children: [
    { id: 'ui', label: '界面' },
    { id: 'stats', label: '统计' },
    { id: 'technical', label: '技术字段' },
    { id: 'emby', label: 'Emby 同步' },
    { id: 'operations', label: '操作记录' },
    { id: 'taskhistory', label: '任务记录' },
  ] },
]

const SETTINGS_TITLES = {
  library: '媒体库', scraping: '刮削', automation: '自动化', organizing: '整理与命名', system: '系统与数据',
  ui: '界面', stats: '统计', technical: '技术字段', operations: '操作记录', taskhistory: '任务记录',
  'media-roots': '媒体库根目录',
  'music-dirs': '音乐 · 媒体库目录',
  'music-scraper': '音乐 · 刮削源', 'music-images': '音乐 · 封面与歌词',
  'music-organize': '音乐 · 整理与命名', emby: 'Emby 同步',
  'movie-dirs': '电影 · 媒体库目录', 'tv-dirs': '节目 · 媒体库目录',
  'video-scraper': '影视刮削器（电影/节目共用）',
  'movie-scraper': '电影 · 刮削器', 'tv-scraper': '节目 · 刮削器',
  'auto-flows': '自动化流程', 'auto-scrape': '自动化流程', 'auto-rename': '自动化 · 刮削后自动整理',
}

const DIR_LABELS = { music: '音乐', movie: '电影', tv: '节目' }
const DIR_COUNT_LABELS = { music: '首', movie: '部', tv: '集' }

const AUTOMATION_FLOWS = [
  { key: 'music', label: '音乐', stages: [
    { key: 'scan', label: '扫描目录', fixed: true },
    { key: 'scrape', label: '自动匹配刮削', setting: 'auto_music_scrape' },
    { key: 'organize', label: '自动重命名整理', setting: 'auto_music_organize' },
  ] },
  { key: 'movie', label: '电影', stages: [
    { key: 'scan', label: '扫描目录', fixed: true },
    { key: 'scrape', label: '自动匹配刮削', setting: 'auto_movie_scrape' },
    { key: 'organize', label: '自动重命名整理', setting: 'auto_movie_organize' },
  ] },
  { key: 'tv', label: '节目', stages: [
    { key: 'scan', label: '扫描目录', fixed: true },
    { key: 'scrape', label: '自动匹配刮削', setting: 'auto_tv_scrape' },
    { key: 'organize', label: '自动重命名整理', setting: 'auto_tv_organize' },
  ] },
]

function AutomationFlowSettings({ form, setForm }) {
  const on = (stage) => stage.fixed || String(form[stage.setting] || '0') === '1'
  const toggle = (flow, stage, index) => {
    if (stage.fixed) return
    const next = { ...form }
    const enabled = !on(stage)
    next[stage.setting] = enabled ? '1' : '0'
    // 后置环节依赖前置环节：开启整理必须同时开启刮削；关闭刮削则连带关闭整理。
    if (enabled) {
      for (const prev of flow.stages.slice(0, index)) {
        if (prev.setting) next[prev.setting] = '1'
      }
    } else {
      for (const later of flow.stages.slice(index + 1)) {
        if (later.setting) next[later.setting] = '0'
      }
    }
    setForm(next)
  }
  return (
    <>
      <span className="muted small">
        勾选绿色圆圈即可启用对应环节。扫描为固定入口；勾选「自动匹配刮削」后，扫描目录会立即刮削新增/未完成的条目；
        再勾选「自动重命名整理」则在刮削写入后继续按 Emby 规则改名归位。各媒体类型独立配置，保存后立即生效。
      </span>
      <div className="automation-flows">
        {AUTOMATION_FLOWS.map((flow) => (
          <div className="automation-flow" key={flow.key}>
            <div className="automation-flow-label">{flow.label}</div>
            <div className="automation-flow-track">
              {flow.stages.map((stage, index) => {
                const active = on(stage)
                const prevActive = index === 0 || on(flow.stages[index - 1])
                return (
                  <React.Fragment key={stage.key}>
                    {index > 0 && (
                      <span className={`automation-flow-line${prevActive && active ? ' on' : ''}`} aria-hidden="true" />
                    )}
                    <button type="button"
                      className={`automation-flow-node${active ? ' on' : ''}${stage.fixed ? ' fixed' : ''}`}
                      disabled={!!stage.fixed}
                      title={stage.fixed ? '扫描是自动化流程的固定入口' : `点击${active ? '关闭' : '开启'}：${stage.label}`}
                      onClick={() => toggle(flow, stage, index)}>
                      <span className="automation-flow-circle">{active ? '✓' : ''}</span>
                      <span>{stage.label}</span>
                    </button>
                  </React.Fragment>
                )
              })}
            </div>
          </div>
        ))}
      </div>
    </>
  )
}

// 媒体库根目录：一个根目录自动生成 5 类目 + 下载区，卡片展示计数/缺失目录/扫描时间。
const ROOT_CATEGORY_DIRS = [
  { dir: '电影', label: '电影', media: 'movie' },
  { dir: '电视剧', label: '电视剧', media: 'tv' },
  { dir: '动漫', label: '动漫', media: 'tv' },
  { dir: '剧场版动画', label: '剧场版动画', media: 'movie' },
  { dir: '音乐', label: '音乐', media: 'music' },
]
const ROOT_STAGING_DIR = '待整理'
const ROOT_DOWNLOAD_DIRS = ['节目', '电影', '音乐']

function MediaRootsSettings({ onSourcesChanged, onTask }) {
  const [roots, setRoots] = useState([])
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [path, setPath] = useState('')
  const [createDownload, setCreateDownload] = useState(true)
  const [openDownload, setOpenDownload] = useState({})

  const load = async () => {
    try { setRoots(await api.roots()) } catch (e) { setMsg(e.message) }
  }
  useEffect(() => { load() }, [])

  const pick = async () => {
    setBusy(true); setMsg('')
    try {
      const picked = await api.pickFolder('选择媒体库根目录')
      if (picked.path) setPath(picked.path)
      else if (picked.error) setMsg(`无法打开系统目录选择器：${picked.error}，请在下方手动输入路径`)
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const add = async () => {
    const value = path.trim()
    if (!value) { setMsg('请先选择或输入根目录路径'); return }
    setBusy(true); setMsg('')
    try {
      const res = await api.addRoot({ path: value, create_download: createDownload })
      setPath(''); setMsg(res.existing ? '该根目录已登记，直接复用。' : `已添加根目录，生成 ${res.sources.length} 个目录源（未自动扫描，请点扫描）。`)
      onSourcesChanged?.()
      load()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const repair = async (root) => {
    setBusy(true); setMsg('')
    try {
      const res = await api.repairRoot(root.id)
      setMsg(`已补齐 ${res.created_dirs.length} 个缺失目录，并补登记数据源。`)
      onSourcesChanged?.(); load()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const remove = async (root) => {
    if (!window.confirm(`解除登记根目录「${root.name}」？只解除登记，不会删除任何磁盘文件。`)) return
    setBusy(true); setMsg('')
    try {
      await api.deleteRoot(root.id, false)
      setMsg('已解除登记（未删除磁盘文件）。')
      onSourcesChanged?.(); load()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const countsOf = (root) => {
    const c = root.counts || {}
    return [
      `${c.movie_count || 0} 部电影`, `${c.episode_count || 0} 集剧集`, `${c.track_count || 0} 首音乐`,
    ].join(' · ')
  }

  return (
    <>
      <div className="settings-section">
        <strong>媒体库根目录</strong>
        <span className="muted small">添加一个根目录（如 /Volumes/Media4T），系统自动生成「电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐」五个类目和「待整理」下载暂存区（待整理不参与媒体库扫描，确认后的资源直接归入同盘的对应类目目录）。</span>
        <div className="dir-add">
          <input value={path} placeholder="/Volumes/Media4T"
            onChange={(e) => setPath(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') add() }} />
          <button type="button" className="btn subtle small-btn" onClick={pick} disabled={busy}>浏览…</button>
          <button type="button" className="btn small-btn" onClick={add} disabled={busy || !path.trim()}>+ 添加根目录</button>
        </div>
        {!!path && (
          <div className="root-preview">
            <span className="muted small">将自动创建：</span>
            <span className="root-preview-dirs">
              <em className="staging">{ROOT_STAGING_DIR}</em>
              {ROOT_CATEGORY_DIRS.map((d) => <em key={d.dir}>{d.dir}</em>)}
              {createDownload && <em className="download">下载/节目 · 下载/电影 · 下载/音乐</em>}
            </span>
            <span className="muted small">下载整理会自动扫描 {path.trim().replace(/\/+$/, '')}/{ROOT_STAGING_DIR}；资源人工确认后移动到同一块硬盘的对应类目目录。</span>
            <label className="check-field">
              <input type="checkbox" checked={createDownload} onChange={(e) => setCreateDownload(e.target.checked)} />
              <span>同时创建旧版「下载/节目 · 下载/电影 · 下载/音乐」兼容目录（可选，不参与媒体库扫描）</span>
            </label>
          </div>
        )}
        {!!msg && <span className="muted small">{msg}</span>}
      </div>

      {roots.length === 0 ? (
        <p className="muted small">还没有媒体库根目录。</p>
      ) : (
        <div className="root-list">
          {roots.map((root) => (
            <div className="root-card" key={root.id}>
              <div className="root-card-head">
                <strong>{root.name}</strong>
                <span className="dir-path" title={root.path}>{root.path}</span>
              </div>
              <div className="root-card-body">
                <span className="root-counts">{countsOf(root)}</span>
                <span className="muted small">上次扫描：{root.counts?.last_scan_at ? new Date(root.counts.last_scan_at).toLocaleString() : '尚未扫描'}</span>
              </div>
              {(root.missing_dirs || []).length > 0 && (
                <div className="root-missing" title={(root.missing_dirs || []).join('\n')}>
                  <span className="root-missing-dot" />缺失 {(root.missing_dirs || []).length} 个子目录
                  <button type="button" className="btn subtle small-btn" disabled={busy} onClick={() => repair(root)}>一键补齐</button>
                </div>
              )}
              <div className="root-download">
                <button type="button" className="link-btn" onClick={() => setOpenDownload((o) => ({ ...o, [root.id]: !o[root.id] }))}>
                  {openDownload[root.id] ? '▾' : '▸'} 下载区（不参与媒体库扫描）
                </button>
                {openDownload[root.id] && (
                  <div className="root-download-list">
                    {(root.sources || []).filter((s) => s.role === 'download').map((s) => (
                      <span key={s.id} className="dir-path">{s.path}</span>
                    ))}
                  </div>
                )}
              </div>
              <div className="root-card-actions">
                <button type="button" className="btn danger small-btn" disabled={busy} onClick={() => remove(root)}>解除登记</button>
              </div>
            </div>
          ))}
        </div>
      )}
    </>
  )
}

// 音乐 / 电影 / 节目 三个模块的媒体库目录：可增可减，改动立即生效
function MediaDirsSettings({ mediaType, sources = [], onSourcesChanged, onTask }) {
  const label = DIR_LABELS[mediaType] || '媒体'
  const [path, setPath] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  // 云盘识别：value=null 未确认（后端自动识别）/true 云盘 /false 本地；auto 表示来自自动识别
  const [cloudState, setCloudState] = useState({ value: null, auto: false, fs: '' })
  const list = sources.filter((s) => (s.media_type || 'music') === mediaType)

  const probePath = async (target) => {
    if (!target) { setCloudState({ value: null, auto: false, fs: '' }); return }
    try {
      const res = await api.probeCloud(target)
      setCloudState(res.detected
        ? { value: true, auto: true, fs: res.fs_type }
        : { value: null, auto: false, fs: '' })
    } catch (_) {
      setCloudState({ value: null, auto: false, fs: '' })
    }
  }

  const toggleCloud = () => {
    setCloudState((prev) => ({ value: !prev.value, auto: false, fs: prev.fs }))
  }

  const countOf = (s) => {
    if ((s.media_type || 'music') === 'music') return `${s.track_count || 0} 首`
    if (s.media_type === 'movie') return `${s.movie_count || 0} 部`
    return `${s.episode_count || 0} 集`
  }

  const pick = async () => {
    setBusy(true); setMsg('')
    try {
      const picked = await api.pickFolder(`选择${label}目录`)
      if (picked.path) { setPath(picked.path); await probePath(picked.path) }
      else if (picked.error) setMsg(`无法打开系统目录选择器：${picked.error}，请在下方手动输入路径`)
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const add = async () => {
    const value = path.trim()
    if (!value) { setMsg('请先选择或输入目录路径'); return }
    setBusy(true); setMsg('')
    try {
      // value=null 时不传 is_cloud，交给后端自动识别；用户确认过则显式传值。
      const body = { path: value, media_type: mediaType }
      if (cloudState.value !== null) body.is_cloud = cloudState.value
      const res = await api.addSource(body)
      setPath(''); setCloudState({ value: null, auto: false, fs: '' })
      const cloudTip = res.is_cloud ? (res.cloud_auto ? '（自动识别为云盘）' : '（已标记为云盘）') : ''
      setMsg(`已添加「${res.name}」，正在后台扫描…${cloudTip}`)
      onTask?.(res.task_id)
      onSourcesChanged?.()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const remove = async (source) => {
    if (!window.confirm(`删除目录「${source.name}」？只清理索引，不会删除磁盘文件。`)) return
    setBusy(true); setMsg('')
    try {
      await api.deleteSource(source.id)
      setMsg(`已删除「${source.name}」`)
      onSourcesChanged?.()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const rescan = async (source) => {
    setBusy(true); setMsg('')
    try {
      const res = await api.scan(source.id)
      setMsg(`正在重新扫描「${source.name}」…`)
      onTask?.(res.task_id)
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  const toggleSourceCloud = async (source) => {
    const next = !source.is_cloud
    setBusy(true); setMsg('')
    try {
      await api.setSourceCloud(source.id, next)
      setMsg(`已将「${source.name}」标记为${next ? '云盘' : '本地目录'}`)
      onSourcesChanged?.()
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  return (
    <>
      <div className="settings-section">
        <strong>{label}媒体库目录</strong>
        <span className="muted small">可添加多个目录。添加后立即在后台扫描并更新索引；点「更新」重新扫描单个目录，「删除」只清理数据库记录，不会删除磁盘文件。</span>
        <div className="dir-add">
          <input value={path} placeholder={`/Volumes/Media/${label}`}
            onChange={(e) => { setPath(e.target.value); probePath(e.target.value) }}
            onKeyDown={(e) => { if (e.key === 'Enter') add() }} />
          <button type="button" className={`cloud-toggle ${cloudState.value ? 'on' : ''}`}
            title={cloudState.value === null ? '云盘/网络挂载：自动识别，或点击手动标记' : (cloudState.value ? '已标记为云盘，点击改为本地' : '本地目录，点击标记为云盘')}
            onClick={toggleCloud}>☁</button>
          <button type="button" className="btn subtle small-btn" onClick={pick} disabled={busy}>浏览…</button>
          <button type="button" className="btn small-btn" onClick={add} disabled={busy || !path.trim()}>+ 添加目录</button>
        </div>
        {cloudState.value !== null && (
          <span className="muted small">
            {cloudState.auto && cloudState.fs
              ? `☁ 自动识别为云盘/网络挂载（${cloudState.fs}）`
              : (cloudState.value ? '☁ 已手动标记为云盘' : '本地目录')}
          </span>
        )}
        {!!msg && <span className="muted small">{msg}</span>}
      </div>
      {list.length === 0 ? (
        <p className="muted small">还没有添加{label}目录。</p>
      ) : (
        <div className="dir-list">
          {list.map((source) => (
            <div className="dir-item" key={source.id}>
              <div className="dir-main">
                <strong>{source.name}{source.is_cloud ? ' ☁' : ''}</strong>
                <span className="dir-path" title={source.path}>{source.path}</span>
              </div>
              <span className="dir-count">{countOf(source)}</span>
              <button type="button" className={`cloud-toggle ${source.is_cloud ? 'on' : ''}`} disabled={busy}
                title={source.is_cloud ? '已标记为云盘，点击改为本地' : '点击标记为云盘/网络挂载'}
                onClick={() => toggleSourceCloud(source)}>☁</button>
              <button type="button" className="btn subtle small-btn" disabled={busy} onClick={() => rescan(source)}>更新</button>
              <button type="button" className="btn danger small-btn" disabled={busy} onClick={() => remove(source)}>删除</button>
            </div>
          ))}
        </div>
      )}
      <p className="muted small">共 {list.length} 个{label}目录 · 共 {list.reduce((sum, s) => sum + ((s.media_type === 'tv' ? s.episode_count : (s.media_type === 'movie' ? s.movie_count : s.track_count)) || 0), 0)} {DIR_COUNT_LABELS[mediaType] || '条'}</p>
    </>
  )
}

export function SettingsModal({ settings, initialTab = '', onClose, onSaved, onThemeChange, onChanged, sources = [], onSourcesChanged, onTask }) {
  const [form, setForm] = useState(settings)
  const [active, setActive] = useState(initialTab || 'ui')
  const [query, setQuery] = useState('')
  // 菜单树默认全部展开；搜索时也会强制展开命中分组，减少一次点击。
  const [openGroups, setOpenGroups] = useState(() => SETTINGS_TREE.map((g) => g.id))
  const [cookie, setCookie] = useState('')
  const [cookieMsg, setCookieMsg] = useState('')
  const [stats, setStats] = useState(null)
  const [ops, setOps] = useState([])
  const [recentTasks, setRecentTasks] = useState([])
  const [tech, setTech] = useState(null)
  const [techBusy, setTechBusy] = useState(false)
  const [dataError, setDataError] = useState('')

  useEffect(() => {
    if (active === 'stats') api.stats().then(setStats).catch((e) => setDataError(e.message))
    if (active === 'operations') api.operations().then(setOps).catch((e) => setDataError(e.message))
    if (active === 'taskhistory') api.recentTasks().then(setRecentTasks).catch((e) => setDataError(e.message))
    if (active === 'technical') api.technicalCoverage().then(setTech).catch((e) => setDataError(e.message))
  }, [active])

  const save = async () => {
    try { onSaved(await api.saveSettings(form)); onClose() } catch (e) { alert(e.message) }
  }
  const saveCookie = async () => {
    try {
      const res = await api.saveNeteaseCookie(cookie)
      setCookie(''); setCookieMsg('已保存 Cookie'); onSaved?.(res)
    } catch (e) { setCookieMsg(e.message) }
  }
  const removeCookie = async () => {
    try {
      const res = await api.clearNeteaseCookie()
      setCookieMsg('已清除 Cookie'); onSaved?.(res)
    } catch (e) { setCookieMsg(e.message) }
  }
  const rollback = async (id) => {
    try {
      await api.rollback(id)
      setOps(await api.operations())
      onChanged?.()
    } catch (e) { setDataError(e.message) }
  }
  const runTechnicalBackfill = async () => {
    try {
      setTechBusy(true); setDataError('')
      const res = await api.technicalBackfill()
      onTask?.(res.task_id, { kind: 'technical_backfill' }, '补齐技术字段')
    } catch (e) { setDataError(e.message) } finally { setTechBusy(false) }
  }
  // 批量补缺失的主题曲音频：首首写 theme.mp3，Emby 浏览时自动播放。
  const runThemeAudioBatch = async () => {
    try {
      setDataError('')
      const res = await api.batchThemeAudio({ media_type: 'tv', only_missing: true })
      onTask?.(res.task_id, { kind: 'themes_audio' }, '批量下载主题曲')
    } catch (e) { setDataError(e.message) }
  }
  const toggleGroup = (id) => {
    setOpenGroups((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }
  const filteredTree = SETTINGS_TREE.map((group) => {
    const q = query.trim().toLowerCase()
    if (!q) return group
    const children = (group.children || []).filter((item) => item.label.toLowerCase().includes(q))
    if (group.label.toLowerCase().includes(q) || children.length) {
      return { ...group, children: children.length ? children : group.children }
    }
    return null
  }).filter(Boolean)

  const checkField = (key, label) => (
    <label className="check-field" key={key}>
      <input type="checkbox" checked={form[key] === '1'} onChange={(e) => setForm({ ...form, [key]: e.target.checked ? '1' : '0' })} />
      <span>{label}</span>
    </label>
  )

  // 默认刮削内容：保存后在刮削窗口选中候选时自动套用。
  const defaultPrefs = parseScrapePrefs(form.video_scrape_content)
  const toggleScrapePref = (key) => {
    const next = new Set(defaultPrefs)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    setForm({ ...form, video_scrape_content: VIDEO_SCRAPE_KEYS.filter((k) => next.has(k)).join(',') })
  }
  const renderScrapePrefs = (items, prefix) => items.map(([key, label]) => (
    <label className="pref-item" key={`${prefix}-${key}`}>
      <input type="checkbox" checked={defaultPrefs.has(key)} onChange={() => toggleScrapePref(key)} />
      <span>{label}</span>
    </label>
  ))

  // 影视刮削器配置（电影/节目共用同一套 Provider 设置）
  const videoScraperForm = () => (
    <>
      <div className="settings-section">
        <strong>TMDB（主刮削源）</strong>
        <span className="muted small">API Key 需自行到 themoviedb.org 申请；未配置时仅可预览，不会写入示例数据。密钥仅保存在本机。</span>
        <label className="stacked"><span>API Key{form.tmdb_api_key_configured === '1' && form.tmdb_api_key === '********' ? '（已配置，留空不修改）' : ''}</span>
          <input type="password" value={form.tmdb_api_key === '********' ? '' : (form.tmdb_api_key || '')}
            placeholder={form.tmdb_api_key_configured === '1' ? '已配置，输入新 Key 可替换' : '粘贴 TMDB API Key'}
            onChange={(e) => setForm({ ...form, tmdb_api_key: e.target.value })} />
        </label>
        <label className="stacked"><span>元数据语言</span>
          <select value={form.tmdb_language || 'zh-CN'} onChange={(e) => setForm({ ...form, tmdb_language: e.target.value })}>
            <option value="zh-CN">简体中文</option><option value="zh-TW">繁体中文</option>
            <option value="en-US">英语</option><option value="ja-JP">日语</option>
          </select>
        </label>
        <label className="stacked"><span>地区</span>
          <input value={form.tmdb_region || 'CN'} onChange={(e) => setForm({ ...form, tmdb_region: e.target.value })} placeholder="CN" />
        </label>
      </div>
      <div className="settings-section">
        <strong>IMDb 补充（可选）</strong>
        <span className="muted small">配置 OMDb Key 后，刮削时会按 imdb_id 补充评分；不配置则只落库 IMDb ID。</span>
        <label className="stacked"><span>OMDb API Key{form.omdb_api_key_configured === '1' && form.omdb_api_key === '********' ? '（已配置）' : ''}</span>
          <input type="password" value={form.omdb_api_key === '********' ? '' : (form.omdb_api_key || '')}
            placeholder="可选，粘贴 OMDb API Key"
            onChange={(e) => setForm({ ...form, omdb_api_key: e.target.value })} />
        </label>
      </div>
      <div className="settings-section">
        <strong>刮削与写入</strong>
        {checkField('generate_nfo', '刮削时生成 NFO（Emby 规范）')}
        {checkField('auto_organize', '刮削完成后自动整理文件（按 Emby 规则改名归位）')}
        {checkField('ingest_auto_next_step', '认剧选中候选后直接进入对季')}
        <span className="muted small">开启后，电影/剧集刮削写入完成即自动改名并归位（剧集统一进 Season 01、系列电影拍平到媒体库根目录）。自动整理只做改名/移动，<b>删除无效文件与空目录仍需你在「检查命名」里确认</b>。</span>
        <label className="stacked"><span>匹配接受分数线（0-100）</span>
          <input type="number" min="0" max="100" value={form.video_match_threshold || '75'}
            onChange={(e) => setForm({ ...form, video_match_threshold: e.target.value })} />
        </label>
        <label className="stacked"><span>分级国家（逗号分隔，按顺序命中）</span>
          <input value={form.certification_country || 'CN,US'}
            onChange={(e) => setForm({ ...form, certification_country: e.target.value })} placeholder="CN,US" />
        </label>
        <label className="stacked"><span>刮削代理（可选）</span>
          <input value={form.video_proxy || ''}
            onChange={(e) => setForm({ ...form, video_proxy: e.target.value })} placeholder="http://127.0.0.1:7897" />
        </label>
        <span className="muted small">国内网络可能无法直连 TMDB。填入本地代理地址后，仅刮削请求走代理，不影响浏览器访问本机服务。低于分数线的候选会跳过，仅保留供人工确认；手动编辑过的字段自动锁定，不被覆盖。</span>
        {checkField('video_theme_scrape', '刮削时一并获取主题曲')}
        <span className="muted small">主题曲来自 Bangumi（动漫优先）/ MAL 兜底；抓取失败不会影响刮削结果。</span>
        {checkField('video_theme_audio_auto', '刮削后自动下载主题曲音频（Emby 可播放）')}
        <span className="muted small">音频来自 TelevisionTunes：首首写到节目根目录 <code>theme.mp3</code>，Emby 浏览时自动播放；多首写进 <code>theme-music/</code>。未开启时也可在节目详情「主题曲」里手动下载。</span>
        <button type="button" className="btn subtle small-btn" onClick={runThemeAudioBatch}>批量下载缺失主题曲</button>
      </div>
      <div className="settings-section">
        <strong>需要刮削的内容（默认选择）</strong>
        <span className="muted small">保存后，下次选中条目/候选时自动套用以下勾选，无需重复选择。也可在刮削窗口点「存为默认」更新。</span>
        {checkField('video_scrape_auto_apply', '选中候选时自动套用默认内容')}
        <div className="pref-grid">
          <span className="pref-caption">字段</span>
          {renderScrapePrefs(VIDEO_SCRAPE_FIELDS, 'field')}
        </div>
        <div className="pref-grid">
          <span className="pref-caption">图片</span>
          {renderScrapePrefs(VIDEO_SCRAPE_IMAGES, 'image')}
        </div>
        <div className="pref-options">
          {checkField('video_download_images', '下载勾选图片')}
          {checkField('video_generate_nfo', '生成 NFO')}
          {checkField('video_no_overwrite', '不覆盖手动锁定字段')}
        </div>
        <button type="button" className="btn subtle small-btn" onClick={() => setForm({ ...form, video_scrape_content: DEFAULT_VIDEO_SCRAPE_CONTENT })}>恢复默认选择</button>
      </div>
    </>
  )

  const renderContent = () => {
    if (dataError) return <p className="error">{dataError}</p>
    switch (active) {
      case 'ui':
        return (
          <>
            <div className="settings-section">
              <strong>外观</strong>
              <div className="theme-single">
                <span className="theme-single-dot" />
                <div>
                  <b>影院深色</b>
                  <small>界面只有这一套配色：近黑底 + 紫罗兰强调色，长时间浏览不刺眼。</small>
                </div>
              </div>
            </div>
            <div className="settings-section">
              <strong>删除确认</strong>
              <label className="check-field">
                <input type="checkbox" checked={!deleteConfirm.shouldSkip()} onChange={(e) => deleteConfirm.setSkip(!e.target.checked)} />
                <span>删除文件前显示确认提示</span>
              </label>
              <span className="muted small">关闭后点击删除会直接把文件移入废纸篓，仍可从系统废纸篓恢复。</span>
            </div>
          </>
        )
      case 'stats':
        if (!stats) return <p className="muted">加载中…</p>
        return (
          <>
            <div className="grid four stats">
              <div><strong>{stats.tracks}</strong><span>曲目</span></div>
              <div><strong>{stats.artists}</strong><span>艺术家</span></div>
              <div><strong>{stats.albums}</strong><span>专辑</span></div>
              <div><strong>{(stats.bytes / 1024 / 1024 / 1024).toFixed(2)} GB</strong><span>总大小</span></div>
            </div>
            <p className="muted">缺少封面：{stats.no_cover || 0} 首 · 缺少歌词：{stats.no_lyrics || 0} 首</p>
            <div className="section-head">格式分布</div>
            {stats.formats.map((f) => (
              <div className="bar-row" key={f.format}>
                <span>{f.format || '未知'}</span><div className="bar"><div style={{ width: `${(f.count / stats.tracks) * 100}%` }} /></div><span>{f.count}</span>
              </div>
            ))}
          </>
        )
      case 'technical':
        return (
          <>
            <span className="muted small">
              技术字段来自 ffprobe 实测。没有 ffprobe 时只能按文件名推断，HDR / 帧率 / 码率 / 音频编码会大面积为空。
            </span>
            {!tech ? <p className="muted">读取中…</p> : (
              <>
                <div className={`tech-probe ${tech.ffprobe.available ? 'ok' : 'bad'}`}>
                  <div>
                    <strong>{tech.ffprobe.available ? 'ffprobe 已就绪' : 'ffprobe 未安装'}</strong>
                    <span className="muted small tech-probe-path">
                      {tech.ffprobe.path || '未找到可执行文件'}{tech.ffprobe.version ? ` · ${tech.ffprobe.version}` : ''}
                    </span>
                  </div>
                  {!tech.ffprobe.available && (
                    <span className="muted small">装 ffmpeg，或把 ffprobe 放到 ~/.emby-media-manager/bin/ffprobe 后点刷新。</span>
                  )}
                </div>

                <div className="tech-total">
                  <div className="tech-total-head">
                    <strong>字段完整度</strong>
                    <span className="muted small">{tech.complete_files}/{tech.total_files} 个文件 7 项齐全（不含 HDR）· {tech.complete_percent}%</span>
                  </div>
                  <div className="tech-bar"><i style={{ width: `${tech.complete_percent}%` }} /></div>
                </div>

                <div className="tech-fields">
                  {tech.fields.map((f) => (
                    <div className="tech-field" key={f.key}>
                      <span className="tech-field-label">{f.label}</span>
                      <div className="tech-bar"><i style={{ width: `${f.percent}%` }} /></div>
                      <span className="tech-field-num">{f.filled}/{tech.total_files} · {f.percent}%</span>
                    </div>
                  ))}
                </div>

                <div className="tech-actions">
                  <button className="btn" disabled={techBusy || !tech.ffprobe.available} onClick={runTechnicalBackfill}>
                    {techBusy ? '已提交…' : '补齐技术字段'}
                  </button>
                  <button className="btn subtle" onClick={() => api.technicalCoverage().then(setTech).catch((e) => setDataError(e.message))}>
                    刷新覆盖率
                  </button>
                  <span className="muted small">只更新技术列，不改标题、不动刮削状态；网盘源默认跳过。</span>
                </div>
              </>
            )}
          </>
        )
      case 'operations':
        return (
          <>
            {ops.length === 0 && <p className="muted">还没有变更记录。</p>}
            {ops.map((op) => (
              <div className="operation" key={op.id}>
                <div><strong>{{ move: '整理移动', delete: '移入废纸篓' }[op.kind] || '标签写入'}</strong> <span className="muted small">{op.created_at}</span></div>
                <div className="muted small path">{op.target_path}</div>
                {op.kind === 'delete' ? (
                  <span className="muted small">从废纸篓恢复</span>
                ) : (
                  <button className="btn subtle small-btn" disabled={!!op.rolled_back_at || !op.backup_path} onClick={() => rollback(op.id)}>
                    {op.rolled_back_at ? '已回滚' : op.backup_path ? '回滚' : '无备份'}
                  </button>
                )}
              </div>
            ))}
          </>
        )
      case 'taskhistory':
        return (
          <>
            <span className="muted small">任务中心会自动清除已完成的任务，这里保留最近 100 条完整记录。</span>
            {recentTasks.length === 0 && <p className="muted">还没有任务记录。</p>}
            {recentTasks.map((task) => (
              <div className="operation" key={task.id}>
                <div><strong>{task.kind}</strong>
                  <span className={`status ${task.status || ''}`} style={{ marginLeft: 8 }}>{task.status}</span>
                  <span className="muted small" style={{ marginLeft: 8 }}>#{task.id} · {task.created_at}</span>
                </div>
                <div className="muted small">{task.message || '—'}</div>
                {!!task.errors?.length && <div className="muted small" style={{ color: 'var(--danger-ink)' }}>错误：{task.errors.join('；')}</div>}
              </div>
            ))}
          </>
        )
      case 'media-roots':
        return <MediaRootsSettings onSourcesChanged={onSourcesChanged} onTask={onTask} />
      case 'music-dirs':
        return <MediaDirsSettings mediaType="music" sources={sources} onSourcesChanged={onSourcesChanged} onTask={onTask} />
      case 'music-scraper':
        return (
          <>
            <label className="stacked"><span>默认刮削源</span>
              <SourceSelect value={form.scraper_provider || ''} onChange={(e) => setForm({ ...form, scraper_provider: e.target.value })}>
                <option value="netease">网易云音乐</option><option value="qq">QQ音乐</option><option value="migu">咪咕音乐</option>
              </SourceSelect>
            </label>
            <div className="settings-section">
              <strong>网易云账户 Cookie（可选）</strong>
              <span className="muted small">当前状态：{settings?.netease_cookie_configured === '1' ? '已配置 ' + (settings?.netease_cookie || '********') : '未配置'}。登录后粘贴完整 Cookie 可解除专辑详情风控；仅保存在本机，不会明文回显。</span>
              <label className="stacked"><span>新 Cookie</span>
                <input type="password" value={cookie} onChange={(e) => setCookie(e.target.value)} placeholder="粘贴 music.163.com 的完整 Cookie" />
              </label>
              <div className="row">
                <button className="btn subtle small-btn" onClick={saveCookie} disabled={!cookie.trim()}>保存 Cookie</button>
                {settings?.netease_cookie_configured === '1' && <button className="btn subtle small-btn" onClick={removeCookie}>清除</button>}
                {!!cookieMsg && <span className="muted small">{cookieMsg}</span>}
              </div>
            </div>
          </>
        )
      case 'music-images':
        return (
          <>
            {checkField('cover_download', '刮削时下载封面')}
            {checkField('lyrics_download', '刮削时抓取歌词')}
            <span className="muted small">封面与歌词均写入音乐文件内嵌标签；艺人头像在刮削时保存到艺人目录 folder.jpg。</span>
          </>
        )
      case 'music-organize':
        return (
          <>
            <label className="stacked"><span>整理模板</span><input value={form.organize_template || ''} onChange={(e) => setForm({ ...form, organize_template: e.target.value })} /></label>
            <label className="stacked"><span>重名策略</span>
              <select value={form.collision_policy || 'skip'} onChange={(e) => setForm({ ...form, collision_policy: e.target.value })}>
                <option value="skip">跳过</option><option value="rename">自动改名</option><option value="overwrite">覆盖</option>
              </select>
            </label>
            {checkField('backup_enabled', '手动编辑前备份原文件（刮削不备份）')}
          </>
        )
      case 'emby':
        return (
          <>
            <span className="muted small">填写后可在歌单里同步到 Emby。API Key 在 Emby 后台「API 密钥」中生成；UserId 留空则自动取第一个用户。</span>
            <label className="stacked"><span>服务器地址</span><input value={form.emby_url || ''} onChange={(e) => setForm({ ...form, emby_url: e.target.value })} placeholder="http://192.168.1.10:8096" /></label>
            <label className="stacked"><span>API Key</span><input type="password" value={form.emby_api_key || ''} onChange={(e) => setForm({ ...form, emby_api_key: e.target.value })} /></label>
            <label className="stacked"><span>UserId（可选）</span><input value={form.emby_user_id || ''} onChange={(e) => setForm({ ...form, emby_user_id: e.target.value })} /></label>
            <label className="stacked"><span>路径映射（本机=&gt;Emby，每行一条）</span>
              <textarea rows="3" value={form.emby_path_map || ''} placeholder={'/Volumes/Media4T=>/media\n/Users/ricklee/Documents/Quark=>/media/cloud'} onChange={(e) => setForm({ ...form, emby_path_map: e.target.value })} />
            </label>
            <button className="btn subtle small-btn" onClick={async () => {
              try {
                const ok = await api.saveSettings(form)
                const res = await api.embyTest()
                alert(`连接成功：${res.server || 'Emby'} ${res.version || ''}\nUserId: ${res.user_id}`)
                onSaved(ok)
              } catch (e) { alert(e.message) }
            }}>测试连接</button>
            <button className="btn subtle small-btn" onClick={async () => {
              try {
                const res = await api.embyRefresh()
                alert(res.message || '已通知 Emby 刷新')
              } catch (e) { alert(e.message) }
            }}>刷新 Emby 媒体库</button>
            <p className="muted small">刮削或重命名后，若 Emby 仍显示旧片名，点此让它重新扫描磁盘（会读取新文件名与 NFO）。也可在 Emby 后台手动扫描。</p>
          </>
        )
      case 'auto-flows':
      case 'auto-scrape':
        return <AutomationFlowSettings form={form} setForm={setForm} />
      case 'movie-dirs':
        return <MediaDirsSettings mediaType="movie" sources={sources} onSourcesChanged={onSourcesChanged} onTask={onTask} />
      case 'movie-scraper':
      case 'tv-scraper':
      case 'video-scraper':
        return videoScraperForm()
      case 'tv-dirs':
        return <MediaDirsSettings mediaType="tv" sources={sources} onSourcesChanged={onSourcesChanged} onTask={onTask} />
      case 'auto-rename':
        return (
          <>
            <span className="muted small">此项与「电影 / 节目 → 刮削器」里的同名开关是同一份配置，在任何一处修改都生效。这里的开关控制刮削写入后是否立即按 Emby 规则改名归位。</span>
            <div className="settings-section">
              <strong>刮削后自动整理</strong>
              {checkField('auto_organize', '刮削完成后自动整理文件（按 Emby 规则改名归位）')}
              {checkField('generate_nfo', '刮削时生成 NFO（Emby 规范）')}
              <span className="muted small">开启后，电影/节目刮削写入完成即自动改名归位（剧集统一进 Season NN、系列电影拍平到媒体库根目录）。自动整理只做改名/移动，<b>删除无效文件与空目录仍需你在「检查命名」里确认</b>。</span>
            </div>
          </>
        )
      default:
        return <p className="muted">请选择左侧设置项。</p>
    }
  }

  return (
    <Modal title="设置" onClose={onClose} wide>
      <div className="settings-center">
        <div className="settings-nav">
          <input className="settings-search" placeholder="搜索设置…" value={query} onChange={(e) => setQuery(e.target.value)} />
          <div className="settings-tree">
            {filteredTree.map((group) => {
              const hasChildren = !!group.children?.length
              const isOpen = hasChildren && (query.trim() ? true : openGroups.includes(group.id))
              return (
                <div key={group.id}>
                  <button className={`settings-tree-group${hasChildren ? '' : ' leaf'}${active === group.id ? ' active' : ''}`} onClick={() => hasChildren ? toggleGroup(group.id) : setActive(group.id)}>
                    {hasChildren && <span className="settings-caret">{isOpen ? '▾' : '▸'}</span>}
                    {group.label}
                  </button>
                  {isOpen && group.children.map((item) => (
                    <button key={item.id} className={`settings-tree-item${active === item.id ? ' active' : ''}`} onClick={() => setActive(item.id)}>{item.label}</button>
                  ))}
                </div>
              )
            })}
          </div>
        </div>
        <div className="settings-content">
          <div className="settings-content-head"><h3>{SETTINGS_TITLES[active] || '设置'}</h3></div>
          <div className="settings-content-body">{renderContent()}</div>
          <div className="settings-center-actions">
            <button className="btn" onClick={save}>保存</button>
            <button className="btn subtle" onClick={onClose}>关闭</button>
          </div>
        </div>
      </div>
    </Modal>
  )
}

export function OperationsModal({ onClose, onChanged }) {
  const [items, setItems] = useState([])
  const [error, setError] = useState('')
  const load = () => api.operations().then(setItems).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const rollback = async (id) => {
    try { await api.rollback(id); load(); onChanged?.() } catch (e) { setError(e.message) }
  }
  return (
    <Modal title="操作记录与回滚" onClose={onClose} wide>
      {error && <p className="error">{error}</p>}
      {items.length === 0 && <p className="muted">还没有变更记录。</p>}
      {items.map((op) => (
        <div className="operation" key={op.id}>
          <div><strong>{{ move: '整理移动', delete: '移入废纸篓' }[op.kind] || '标签写入'}</strong> <span className="muted small">{op.created_at}</span></div>
          <div className="muted small path">{op.target_path}</div>
          {op.kind === 'delete' ? (
            <span className="muted small">从废纸篓恢复</span>
          ) : (
            <button className="btn subtle small-btn" disabled={!!op.rolled_back_at || !op.backup_path} onClick={() => rollback(op.id)}>
              {op.rolled_back_at ? '已回滚' : op.backup_path ? '回滚' : '无备份'}
            </button>
          )}
        </div>
      ))}
    </Modal>
  )
}

export function StatsModal({ onClose }) {
  const [stats, setStats] = useState(null)
  useEffect(() => { api.stats().then(setStats).catch(() => {}) }, [])
  return (
    <Modal title="曲库统计" onClose={onClose}>
      {!stats ? <p className="muted">加载中…</p> : (
        <>
          <div className="grid four stats">
            <div><strong>{stats.tracks}</strong><span>曲目</span></div>
            <div><strong>{stats.artists}</strong><span>艺术家</span></div>
            <div><strong>{stats.albums}</strong><span>专辑</span></div>
            <div><strong>{(stats.bytes / 1024 / 1024 / 1024).toFixed(2)} GB</strong><span>总大小</span></div>
          </div>
          <p className="muted">缺少封面：{stats.no_cover || 0} 首 · 缺少歌词：{stats.no_lyrics || 0} 首</p>
          <h3>格式分布</h3>
          {stats.formats.map((f) => (
            <div className="bar-row" key={f.format}>
              <span>{f.format || '未知'}</span><div className="bar"><div style={{ width: `${(f.count / stats.tracks) * 100}%` }} /></div><span>{f.count}</span>
            </div>
          ))}
        </>
      )}
    </Modal>
  )
}

// 季 / 分集详情面板：点击节目列表里的季或集，在右侧展示对应信息。
const fmtMinutes = (seconds) => {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n <= 0) return '-'
  const m = Math.floor(n / 60)
  const s = Math.round(n % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}
// 分集技术属性标签：分辨率 / 编码 / HDR / 音轨 / 字幕，替代一堆空值输入框
const episodeTechBadges = (d = {}) => {
  const out = []
  const res = String(d.resolution || '')
  if (/2160|4k|uhd/i.test(res)) out.push(['4K', 'res'])
  else if (/1080/i.test(res)) out.push(['1080p', 'res'])
  else if (/720/i.test(res)) out.push(['720p', 'res'])
  else if (res) out.push([res, 'res'])
  const codec = String(d.codec || '')
  if (/hevc|h\.?265|x265/i.test(codec)) out.push(['H.265', 'codec'])
  else if (/h\.?264|avc|x264/i.test(codec)) out.push(['H.264', 'codec'])
  else if (/av1/i.test(codec)) out.push(['AV1', 'codec'])
  else if (codec) out.push([codec, 'codec'])
  const hdr = String(d.hdr || '')
  if (/davinci|dolby.?vision|dv:/i.test(hdr)) out.push(['Dolby Vision', 'hdr'])
  else if (/hdr10\+/i.test(hdr)) out.push(['HDR10+', 'hdr'])
  else if (/hdr/i.test(hdr)) out.push(['HDR10', 'hdr'])
  const audio = String(d.audio_codec || '')
  const ch = Number(d.audio_channels || 0)
  const audioName = /atmos/i.test(audio) ? 'Atmos'
    : /truehd/i.test(audio) ? 'TrueHD'
      : /dts.?hd|dts/i.test(audio) ? 'DTS'
        : /aac/i.test(audio) ? 'AAC'
          : /flac/i.test(audio) ? 'FLAC' : audio
  if (audioName) out.push([`${audioName}${ch ? ` ${ch}ch` : ''}`, 'audio'])
  const subs = Number(d.stream_subtitle_count || 0)
  if (subs > 0) out.push([`内嵌字幕${subs > 1 ? ` ${subs} 条` : ''}`, 'sub'])
  if (Number(d.has_subtitle)) out.push(['外挂字幕', 'sub'])
  if (!subs && !Number(d.has_subtitle)) out.push(['无字幕', 'sub'])
  return out
}
// 第 0 季 = Emby 的 Specials
const seasonName = (n) => (Number(n) === 0 ? '特别篇' : `第 ${n} 季`)
// 兜底展示：文件名去掉扩展名、发布组前缀和纯技术性括号块（分辨率/编码/音轨）
const fileName = (rel) => {
  let name = String(rel || '').split('/').pop().replace(/\.[A-Za-z0-9]{2,4}$/, '')
  name = name.replace(/^\s*\[[^\]]*\]\s*/, '')
  name = name.replace(/\s*\[([^\]]*)\]/g, (m, core) =>
    (/[\u3040-\u30ff\u4e00-\u9fff]/.test(core) ? m : ''))
  name = name.replace(/[._]+/g, ' ').replace(/\s{2,}/g, ' ').trim()
  return name || String(rel || '').split('/').pop()
}

export function TvNodeDetail({ node, onBack, onOpenShow, onOpenEpisode, refreshKey = 0 }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const type = node?.type || 'season'
  const nodeId = node?.id

  // 只有切换到另一个季/集时才清空，刮削后的刷新保留旧内容直接替换，避免闪一下"读取中"
  const lastKeyRef = useRef('')
  useEffect(() => {
    let alive = true
    const key = `${type}:${nodeId}`
    if (lastKeyRef.current !== key) {
      lastKeyRef.current = key
      setData(null); setError('')
    }
    const req = type === 'season' ? api.tvSeason(nodeId) : api.tvEpisode(nodeId)
    req.then((d) => { if (alive) setData(d) })
      .catch((e) => { if (alive) setError(e.message) })
    return () => { alive = false }
  }, [type, nodeId, refreshKey])

  if (!data) {
    return (
      <>
        <div className="detail-head">
          <div className="cover-box"><div className="no-cover">…</div></div>
          <div>
            <h2>{type === 'season' ? '季信息' : '分集信息'}</h2>
            <p className="muted">{error || '正在读取…'}</p>
          </div>
        </div>
        <div className="detail-actions"><button className="btn subtle" onClick={onBack}>返回</button></div>
      </>
    )
  }

  const showLine = [data.show_title, data.show_year].filter(Boolean).join(' · ')

  if (type === 'season') {
    const episodes = data.episodes || []
    return (
      <>
        <div className="detail-head tv-node-head">
          <div className="cover-box">
            {data.has_poster
              ? <img src={assetUrl(`/api/tv/seasons/${data.id}/poster`)} alt="季海报" onError={(e) => { e.currentTarget.style.display = 'none' }} />
              : <div className="no-cover">无海报</div>}
          </div>
          <div>
            <h2>{data.title || seasonName(data.season_number)}</h2>
            <p className="muted">{showLine || '节目'}</p>
          </div>
        </div>
        <div className="detail-scroll">
          <div className="section-head">季信息</div>
          <div className="form-grid">
            <label><span>所属节目</span><input readOnly value={data.show_title || ''} /></label>
            <label><span>季号</span><input readOnly value={data.season_number === 0 ? '0（特别篇）' : (data.season_number ?? '')} /></label>
            <label><span>播出日期</span><input readOnly value={data.air_date || '未知'} /></label>
            <label><span>集数</span><input readOnly value={episodes.length || data.episode_count || 0} /></label>
          </div>
          <div className="section-head">简介</div>
          <p className="muted small overview-clamp">{data.overview || '暂无简介'}</p>
          <div className="section-head">本季分集（{episodes.length}）</div>
          <div className="tv-ep-list">
            {episodes.map((ep, idx) => (
              <button type="button" className="tv-ep-row" key={ep.id}
                onClick={() => onOpenEpisode?.(ep.id)} title={ep.title || ep.rel_path || '查看分集信息'}>
                <span className="episode-badge">
                  {ep.episode_number ? `E${String(ep.episode_number).padStart(2, '0')}` : `#${idx + 1}`}
                </span>
                <span className="tv-ep-name">{ep.title || fileName(ep.rel_path) || '未命名'}</span>
                {ep.air_date && <span className="muted tv-ep-date">{ep.air_date}</span>}
              </button>
            ))}
            {!episodes.length && <p className="muted small">本季暂无分集</p>}
          </div>
        </div>
        <div className="detail-actions">
          <button className="btn subtle" onClick={onBack}>返回</button>
          <button className="btn subtle" onClick={onOpenShow}>查看节目详情</button>
        </div>
      </>
    )
  }

  const se = data.episode_number
    ? `S${String(data.season_number || 0).padStart(2, '0')}E${String(data.episode_number).padStart(2, '0')}`
    : `S${String(data.season_number || 0).padStart(2, '0')}E??`
  return (
    <>
      <div className="detail-head tv-node-head">
        <div className="cover-box tv-still-box">
          {data.has_still
            ? <img src={assetUrl(`/api/tv/episodes/${data.id}/still`)} alt="剧照" onError={(e) => { e.currentTarget.style.display = 'none' }} />
            : <div className="no-cover">无剧照</div>}
        </div>
        <div>
          <h2>{data.title || (data.episode_number ? `第 ${data.episode_number} 集` : '未命名分集')}</h2>
          <p className="muted">{showLine ? `${showLine} · ${se}` : se}</p>
        </div>
      </div>
      <div className="detail-scroll">
        <div className="section-head">分集信息</div>
        <div className="form-grid">
          <label><span>播出时间</span><input readOnly value={data.air_date || '未知'} /></label>
          <label><span>时长</span><input readOnly value={Number(data.runtime) ? `${data.runtime} 分钟` : fmtMinutes(data.duration)} /></label>
          <label><span>TMDB ID</span><input readOnly value={data.tmdb_id || '-'} /></label>
          <label><span>IMDb ID</span><input readOnly value={data.imdb_id || '-'} /></label>
        </div>
        <div className="section-head">视频属性</div>
        {(() => {
          const badges = episodeTechBadges(data)
          return badges.length
            ? <div className="tv-tech-badges">
              {badges.map(([label, kind], i) => <em key={i} className={`media-badge ${kind}`} title={label}>{label}</em>)}
            </div>
            : <p className="muted small">暂无视频技术信息，刮削或刷新后可显示</p>
        })()}
        <div className="section-head">简介</div>
        <p className="muted small overview-clamp">{data.overview || '暂无简介'}</p>
        <div className="section-head">文件</div>
        <div className="file-info">
          <div><span>路径</span><b>{data.rel_path || data.path || '-'}</b></div>
        </div>
      </div>
      <div className="detail-actions">
        <button className="btn subtle" onClick={onBack}>返回</button>
        <button className="btn subtle" onClick={onOpenShow}>查看节目详情</button>
      </div>
    </>
  )
}

// 影视批量编辑：只写入勾选的字段，写入后这些字段会被标记为手动锁定。
const VIDEO_BATCH_FIELDS = [
  ['title', '标题'], ['original_title', '原名'], ['year', '年份'],
  ['release_date', '上映日期'], ['rating', '评分'], ['runtime', '时长（分钟）'],
  ['genres', '类型'], ['countries', '地区'], ['languages', '语言'],
  ['studios', '制作公司'], ['networks', '播出网络'], ['status', '状态'],
  ['certification', '分级'], ['tagline', '标语'], ['overview', '简介'],
]

export function VideoBatchModal({ ids, onClose, onDone }) {
  const [enabled, setEnabled] = useState({})
  const [values, setValues] = useState({})
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  const submit = async () => {
    const updates = {}
    Object.keys(enabled).forEach((key) => { if (enabled[key]) updates[key] = values[key] || '' })
    if (!Object.keys(updates).length) { setMsg('请先勾选要修改的字段'); return }
    setBusy(true); setMsg('')
    try {
      const res = await api.videoBatchEdit(ids, updates)
      const failed = (res.failed || []).length
      await onDone?.()
      if (failed) {
        setMsg(`已更新 ${res.updated} / ${res.requested} 个条目，${failed} 个失败`)
      } else {
        onClose?.()
        notify(`已更新 ${res.updated} 个条目`)
      }
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  return (
    <Modal title={`批量编辑 · 已选 ${ids.length} 个条目`} onClose={onClose} wide>
      {msg && <p className="hint-text">{msg}</p>}
      <p className="muted small">只写入勾选的字段，留空会清空该字段。写入后这些字段会被标记为手动锁定，自动刮削不再覆盖。</p>
      <div className="grid three video-batch-grid">
        {VIDEO_BATCH_FIELDS.map(([key, label]) => (
          <label className="check-field" key={key}>
            <input type="checkbox" checked={!!enabled[key]}
              onChange={(e) => setEnabled({ ...enabled, [key]: e.target.checked })} />
            <span className="field-label">{label}</span>
            <input value={values[key] || ''} disabled={!enabled[key]}
              onChange={(e) => setValues({ ...values, [key]: e.target.value })} />
          </label>
        ))}
      </div>
      <div className="modal-actions">
        <button className="btn" disabled={busy || !ids.length} onClick={submit}>写入选中条目</button>
        <button className="btn subtle" onClick={onClose}>取消</button>
      </div>
    </Modal>
  )
}

// 影视刮削弹窗（M2）：搜索候选 → 差异确认 → 写入
export function VideoScrapeModal({ media, settings = {}, onStarted, onPrefsSaved, onClose, onDone, onCompare,
  onScraped, deferOrganize = false }) {
  const [query, setQuery] = useState(media.title || '')
  const [result, setResult] = useState(null)
  const [diff, setDiff] = useState(null)
  const [selected, setSelected] = useState(null)
  // 默认勾选来自设置；每次新条目打开弹窗都会按当前设置初始化。
  const [prefs, setPrefs] = useState(() => parseScrapePrefs(settings.video_scrape_content))
  const [autoApply, setAutoApply] = useState(settings.video_scrape_auto_apply !== '0')
  const [fieldSel, setFieldSel] = useState({})
  const [imageSel, setImageSel] = useState({})
  const [noOverwrite, setNoOverwrite] = useState(settings.video_no_overwrite === '1')
  const [wantImages, setWantImages] = useState(settings.video_download_images !== '0')
  const [wantNfo, setWantNfo] = useState(settings.video_generate_nfo !== '0')
  const [busy, setBusy] = useState(false)
  const [searching, setSearching] = useState(false)
  const [msg, setMsg] = useState('')
  const [msgError, setMsgError] = useState(false)
  // 刮削源切换弹窗：后端只暴露已注册 provider，IMDb 仅用于评分增强。
  const [provider, setProvider] = useState('tmdb')
  const [providerOpen, setProviderOpen] = useState(false)
  const [providerConfig, setProviderConfig] = useState(null)
  // Only the newest search/pick may update state; stale responses are dropped
  // so switching candidates never shows the previously selected item's detail.
  const reqRef = useRef(0)
  // 新搜索会 abort 上一个请求：用户改错片名后立即重搜，不等旧任务返回。
  const searchAbortRef = useRef(null)
  // TV: 选中候选即后台预取剧集比较数据，缓存按候选 ID 保存，切换候选不会互相覆盖。
  // 三态：idle（未请求）/ loading（获取中）/ ready（已获取）/ error（失败）。
  const compareCacheRef = useRef({})
  const [compareState, setCompareState] = useState({})

  const prefetchTvCompare = (externalId) => {
    if (media.media_type !== 'tv' || !externalId || !onCompare) return
    const key = String(externalId)
    if (compareCacheRef.current[key] || compareState[key] === 'loading') return
    setCompareState((s) => ({ ...s, [key]: 'loading' }))
    api.tvCompare({
      media_id: media.id, provider: result?.provider || 'tmdb', external_id: key,
    }).then((data) => {
      compareCacheRef.current[key] = data
      setCompareState((s) => ({ ...s, [key]: 'ready' }))
    }).catch(() => {
      // 预取失败不影响本次刮削；打开比较窗口时仍会重新请求。
      setCompareState((s) => ({ ...s, [key]: 'error' }))
    })
  }

  useEffect(() => {
    api.videoProviders().then(setProviderConfig).catch(() => setProviderConfig(null))
  }, [])

  const doSearch = async (q, withProvider = provider) => {
    // 旧搜索直接中止，旧的详情请求也一并失效；界面只认最新一次搜索。
    if (searchAbortRef.current) searchAbortRef.current.abort()
    const controller = new AbortController()
    searchAbortRef.current = controller
    // 注意：同一次操作里只递增一次 reqRef，否则旧响应可能因 reqId 巧合相等而混入。
    const reqId = ++reqRef.current
    setBusy(true); setSearching(true); setMsg(''); setMsgError(false)
    try {
      const res = await api.videoScrapeSearch(
        { media_id: media.id, query: q || '', provider: withProvider },
        { signal: controller.signal },
      )
      if (reqId !== reqRef.current) return
      searchAbortRef.current = null
      setResult(res); setSelected(null); setDiff(null)
      // 搜索框回填后端实际使用的查询词（已剥掉【】[] 等标签），所见即所搜
      if (res.query) setQuery(res.query)
      if (res.is_mock) setMsg('当前未配置 TMDB API Key，正在使用离线示例数据演示流程。可在设置中填入 Key 刮削真实元数据。')
    } catch (e) {
      if (e?.name === 'AbortError' || controller.signal.aborted) return
      if (reqId === reqRef.current) { setMsg(e.message); setMsgError(true) }
    } finally {
      if (reqId === reqRef.current) { setBusy(false); setSearching(false) }
    }
  }

  useEffect(() => {
    doSearch(media.title || '')
    return () => { if (searchAbortRef.current) searchAbortRef.current.abort() }
  }, [])

  const pickCandidate = (cand) => {
    // 选中即可确定：详情只用于右侧预览，改为非阻塞加载，不占用「确定」按钮。
    const reqId = ++reqRef.current
    setSelected(cand); setDiff(null); setMsg('')
    prefetchTvCompare(cand.external_id)
    // 详情仅用于展示差异/海报预览；后台确定时由后端自行重新拉取并全量写入。
    api.videoScrapeDetail({
      media_id: media.id, provider: result.provider, external_id: cand.external_id,
    }).then((d) => {
      if (reqId !== reqRef.current) return
      setDiff(d)
      const init = {}
      const IMG = {}
      for (const f of (d.fields || [])) init[f.key] = autoApply ? prefs.has(f.key) : !!f.selected
      for (const i of (d.images || [])) IMG[i.key] = autoApply ? prefs.has(i.key) : !!i.selected
      if (!Object.values(init).some(Boolean) && !Object.values(IMG).some(Boolean)) {
        for (const f of (d.fields || [])) init[f.key] = true
        for (const i of (d.images || [])) IMG[i.key] = true
      }
      setFieldSel(init); setImageSel(IMG)
    }).catch(() => { /* 预览失败不影响确定：后端任务会自行取详情 */ })
  }

  const doApply = async () => {
    if (!selected) return
    setBusy(true); setMsg('')
    try {
      // 选中候选后立即执行：只传标识，详情由后端在后台任务内获取并全量写入。
      // 这样「确定」不再等待详情加载，进度/结果统一在任务中心查看。
      const res = await api.videoScrapeApply({
        media_id: media.id, provider: result.provider,
        external_id: selected.external_id,
        fetch_detail: true,
        download_images: wantImages, generate_nfo: wantNfo,
        query: query || result.query, score: selected.score || 0,
        as_task: true,
        // 从整理目录进来时只写元数据，不改名/迁移；文件留给「执行迁移」。
        auto_organize: !deferOrganize,
      })
      // 人工比对/改选的候选回填到整理条目，返回清单后显示用户最终确认的结果。
      onScraped?.({
        candidates: result?.candidates || [],
        choice: {
          title: selected.title || '', year: selected.year || '',
          external_id: selected.external_id, score: selected.score || 0,
          poster: selected.poster_url || selected.poster || '',
        },
        confidence: (selected.score || 0) / 100,
        status: 'confirmed',
      })
      // 写入转入后台任务：立即关闭刮削页面，进度交给页面底部任务中心。
      if (res?.task_id) onStarted?.(res.task_id)
      onClose?.()
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  const saveAsDefault = async () => {
    if (!diff) { setMsg('请先选择候选，再保存默认内容'); return }
    const content = serializeScrapePrefs(fieldSel, imageSel)
    try {
      const saved = await api.saveSettings({
        video_scrape_content: content,
        video_scrape_auto_apply: '1',
        video_download_images: wantImages ? '1' : '0',
        video_generate_nfo: wantNfo ? '1' : '0',
        video_no_overwrite: noOverwrite ? '1' : '0',
      })
      setPrefs(parseScrapePrefs(content)); setAutoApply(true)
      onPrefsSaved?.(saved)
      setMsg('已存为默认：下次选中条目会自动套用这些勾选')
    } catch (e) { setMsg(e.message) }
  }

  const chooseProvider = async (name) => {
    setProviderOpen(false)
    if (name === provider) return
    setProvider(name)
    setResult(null); setSelected(null); setDiff(null)
    await doSearch(query, name)
  }

  const detail = diff?.detail || {}
  const credits = detail.credits || {}
  const cast = credits.cast || []
  const crew = credits.crew || []
  const detailPoster = tmdbProxy(detail.poster_url || selected?.poster_url || '')
  const toggleField = (key) => setFieldSel((s) => ({ ...s, [key]: !s[key] }))
  // 紧凑信息条数据：评分/片长/日期/类型/导演(主创)/主演前 3，取代整页演员表
  // detail 是 provider 原始返回：genres 可能是 [{name}] 数组或 pipe 字符串
  const metaGenres = (Array.isArray(detail.genres)
    ? detail.genres.map((g) => (typeof g === 'string' ? g : g?.name || ''))
    : String(detail.genres || '').split('|')).filter(Boolean).slice(0, 4)
  const directors = crew.filter((p) => p.job === 'Director').map((p) => p.name).slice(0, 2).join(' / ')
  const creators = crew.filter((p) => ['Creator', 'Writer', 'Screenplay'].includes(p.job)).map((p) => p.name).slice(0, 2).join(' / ')
  const topCast = cast.slice(0, 3).map((p) => p.name).join(' / ')
  // 刮削选项：固定清单按 key 展开；差异返回前禁用，返回后回填当前值→新值与锁定态。
  const diffFieldMap = {}
  for (const f of (diff?.fields || [])) diffFieldMap[f.key] = f
  // 剧集情况：按候选缓存的三态结果，切换候选互不覆盖。
  const cmpKey = selected ? String(selected.external_id) : ''
  const cmpState = compareState[cmpKey] // 'idle' | 'loading' | 'ready' | 'error'
  const cmpData = compareCacheRef.current[cmpKey]
  const epStatusText = (() => {
    if (cmpState === 'ready' && cmpData?.stats) {
      const s = cmpData.stats
      let text = `本地 ${s.local ?? 0} 集 · 在线 ${s.remote ?? 0} 集 · 已匹配 ${s.matched ?? 0} 集`
      if (s.remote_only) text += ` · 本地缺失 ${s.remote_only} 集`
      if (s.local_only) text += ` · 在线缺失 ${s.local_only} 集`
      return text
    }
    if (cmpState === 'error') return '获取失败，重新选择候选可重试'
    return '获取中...'
  })()

  return (
    <Modal title={`搜索${media.media_type === 'tv' ? '节目' : '电影'}`} onClose={onClose} wide className="scrape-modal">
      {busy && !searching && <p className="muted small">处理中…</p>}
      {msg && (msgError ? (
        <div className="state-block error-state" role="alert">
          <span>{msg}</span>
          <button className="btn subtle small-btn" onClick={() => doSearch(query)}>重试搜索</button>
        </div>
      ) : <p className="hint-text">{msg}</p>)}

      <div className="tmm-main">
        <div className="tmm-searchbar">
          <button type="button" className="provider-trigger" title="查看刮削源"
            onClick={() => setProviderOpen(true)}>
            <BrandIcon name={provider} alt="" fallback={<span className="rating-platform-text">{provider.toUpperCase()}</span>} />
            <span>{provider === 'mock' ? '离线示例' : provider.toUpperCase()}</span>
          </button>
          <input className="grow" value={query} placeholder="输入片名搜索"
            onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && doSearch(query)} />
          <select disabled title="语言">
            <option>中文 (简体) (zh)</option>
          </select>
          <button className="btn" title="修改片名后可直接重新搜索，旧搜索会立即中止" onClick={() => doSearch(query)}>{searching ? '搜索中…' : '搜索'}</button>
        </div>

        <div className="tmm-results">
          <table className="tmm-table">
            <thead><tr><th className="tmm-check-col"></th><th>搜索结果</th><th>年份</th><th>数据库编号</th></tr></thead>
            <tbody>
              {searching && [0, 1, 2].map((i) => (
                <tr key={`sk-${i}`} className="skeleton-row">
                  <td className="tmm-check-col"><span className="skeleton sk-check" /></td>
                  <td><span className="skeleton sk-title" /></td>
                  <td><span className="skeleton sk-year" /></td>
                  <td><span className="skeleton sk-id" /></td>
                </tr>
              ))}
              {!searching && (result?.candidates || []).map((c, i) => {
                const isActive = selected?.external_id === c.external_id
                const score = Math.round(c.score || 0)
                const level = score >= 80 ? 'good' : score >= 50 ? 'mid' : 'low'
                return (
                  <tr key={i} className={isActive ? 'active' : ''} onClick={() => pickCandidate(c)}>
                    <td className="tmm-check-col">
                      <input type="checkbox" checked={isActive}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => pickCandidate(c)} aria-label={`选择候选 ${c.title}`} />
                    </td>
                    <td>{c.title} <span className={`confidence-badge ${level}`} title="匹配置信度">{score}%</span></td>
                    <td>{c.year || '-'}</td>
                    <td>{c.external_id}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {!searching && !msgError && result && !(result.candidates || []).length && (
            <div className="state-block empty-state">
              <strong>没有找到候选</strong>
              <span>换个片名或去掉括号里的版本信息后再搜一次。</span>
              <button className="btn subtle small-btn" onClick={() => doSearch(query)}>重新搜索</button>
            </div>
          )}
        </div>

        <div className="tmm-detail">
          {selected ? (
            <>
              <div className="tmm-detail-head">
                {detailPoster
                  ? <img className="tmm-poster" src={detailPoster} alt="海报"
                      onError={(e) => { e.currentTarget.style.display = 'none' }} />
                  : <div className="tmm-poster tmm-no-poster">无海报</div>}
                <div className="tmm-detail-text">
                  <h3>{detail.title || selected.title} <span className="muted small">({detail.year || selected.year})</span></h3>
                  <div className="muted small">{detail.original_title || selected.original_title || ''}</div>
                  <div className="tmm-tagline">{detail.tagline || ''}</div>
                  <div className="tmm-overview">{detail.overview || selected.overview || '无简介'}</div>
                </div>
              </div>
              {media.media_type === 'tv' && (
                <div className="tmm-tvinfo">
                  <span>首播 {selected.release_date || selected.year || '-'}</span>
                  <span>季数 {(detail.seasons || []).length || '-'}</span>
                  <span>集数 {(detail.seasons || []).reduce((n, s) => n + (s.episodes || []).length, 0) || '-'}</span>
                  {detail.networks?.[0] && <span>播出网络 {typeof detail.networks[0] === 'string' ? detail.networks[0] : detail.networks[0].name}</span>}
                  {detail.status && <span>状态 {detail.status}</span>}
                </div>
              )}
              {/* 剧集情况：独立一行，状态文案 + 右侧「比较」按钮，仅获取成功后按钮可点 */}
              {media.media_type === 'tv' && (
                <div className="tmm-epstatus">
                  <span className="epstatus-text">剧集情况：{epStatusText}</span>
                  {onCompare && (
                    <button className="btn small-btn" disabled={cmpState !== 'ready'}
                      onClick={() => onCompare(selected.external_id, compareCacheRef.current[String(selected.external_id)])}
                      title={cmpState === 'ready' ? '剧集目录已预加载，点击立即打开'
                        : cmpState === 'error' ? '获取失败，重新选择候选可重试' : '正在获取剧集情况…'}>
                      比较
                    </button>
                  )}
                </div>
              )}
              {/* 紧凑信息条：不再渲染整页演员表（几十行会把弹窗撑出屏幕），
                  改为两三行内展示完关键信息，详情区高度固定，切换候选不跳屏 */}
              <div className="tmm-meta-compact">
                {!diff ? <span className="muted small">详情加载中…</span> : (
                  <>
                    {!!detail.rating && <span className="tmm-meta-chip">★ {detail.rating}</span>}
                    {!!detail.runtime && <span className="tmm-meta-chip">{detail.runtime} 分钟</span>}
                    {!!detail.release_date && <span className="tmm-meta-chip">{String(detail.release_date).slice(0, 10)}</span>}
                    {!!detail.certification && <span className="tmm-meta-chip">{detail.certification}</span>}
                    {metaGenres.map((g) => <span key={g} className="tmm-meta-chip soft">{g}</span>)}
                    {!!(directors || creators) && (
                      <span className="tmm-meta-line">{media.media_type === 'tv' ? '主创' : '导演'} {directors || creators}</span>
                    )}
                    {!!topCast && <span className="tmm-meta-line">主演 {topCast}</span>}
                  </>
                )}
              </div>
            </>
          ) : (
            <div className="empty-detail">从左侧选择一个搜索结果查看详情</div>
          )}
        </div>
      </div>

      <div className="tmm-fields">
        <div className="tmm-fields-head">
          <span className="diff-head">刮削选项</span>
        </div>
        <div className="tmm-tags">
          {VIDEO_SCRAPE_FIELDS.map(([key, label]) => {
            const f = diffFieldMap[key]
            const disabled = !diff
            const shown = (v) => (key === 'rating' ? formatRating(v, '（空）') : (v || '（空）'))
            return (
              <button key={key} type="button" disabled={disabled}
                className={`tmm-tag${fieldSel[key] ? ' on' : ''}${f?.locked ? ' locked' : ''}`}
                title={f
                  ? `${label}：当前 ${shown(f.current)} → 新值 ${shown(f.incoming)}${f.locked ? '（已手动锁定）' : ''}`
                  : `${label}${disabled ? '（选择候选后可选）' : ''}`}
                onClick={() => toggleField(key)}>
                {label}{fieldSel[key] ? ' ×' : ''}
              </button>
            )
          })}
          {VIDEO_SCRAPE_IMAGES.map(([key, label]) => (
            <button key={key} type="button" disabled={!diff}
              className={`tmm-tag${imageSel[key] ? ' on' : ''}`}
              title={`图片：${label}${!diff ? '（选择候选后可选）' : ''}`}
              onClick={() => setImageSel((s) => ({ ...s, [key]: !s[key] }))}>
              {label}{imageSel[key] ? ' ×' : ''}
            </button>
          ))}
        </div>
        <div className="tmm-options">
          <label className="muted small"><input type="checkbox" checked={noOverwrite}
            onChange={(e) => setNoOverwrite(e.target.checked)} /> 不要覆盖现有数据（保留手动修改过的字段）</label>
          <label className="muted small"><input type="checkbox" checked={wantImages}
            onChange={(e) => setWantImages(e.target.checked)} /> 下载勾选图片</label>
          <label className="muted small"><input type="checkbox" checked={wantNfo}
            onChange={(e) => setWantNfo(e.target.checked)} /> 生成 NFO</label>
          <button type="button" className="btn subtle small-btn" title="把当前勾选保存为默认值" onClick={saveAsDefault}>存为默认</button>
        </div>
      </div>

      <div className="modal-actions">
        <button className="btn subtle" onClick={onClose}>取消</button>
        <button className="btn" title="选中后立即在后台刮削全部内容，进度见任务中心" disabled={!selected} onClick={doApply}>确定</button>
      </div>

      {providerOpen && (
        <Modal title="刮削源" onClose={() => setProviderOpen(false)}>
          <p className="muted small">影视元数据统一由 TMDB 提供；IMDb 仅用于评分增强，不作为独立搜索来源。</p>
          <div className="provider-list">
            {[
              { id: 'tmdb', name: 'The Movie Database', desc: '影片/剧集、演员、海报与剧照',
                status: providerConfig?.tmdb_configured ? '已配置 API Key' : '未配置 Key（使用离线示例）' },
            ].map((p) => (
              <button key={p.id} className={`provider-option${provider === p.id ? ' active' : ''}`}
                onClick={() => chooseProvider(p.id)}>
                <BrandIcon name={p.id} alt="" fallback={<span className="rating-platform-text">{p.id.toUpperCase()}</span>} />
                <span className="provider-option-body">
                  <strong>{p.name}</strong>
                  <small>{p.desc}</small>
                  <small className="muted">{p.status}</small>
                </span>
                {provider === p.id && <span className="provider-current">当前</span>}
              </button>
            ))}
          </div>
        </Modal>
      )}
    </Modal>
  )
}

// tMM 节目："将本地文件与可用剧集列表进行比较"
export function EpisodeMappingModal({ media, externalId = '', onClose, onDone }) {
  const [items, setItems] = useState([])
  const [busy, setBusy] = useState(true)
  const [msg, setMsg] = useState('')

  const load = async () => {
    setBusy(true); setMsg('')
    try {
      const res = await api.episodeMapping(media.id, externalId)
      setItems(res.items || [])
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }
  useEffect(() => { load() }, [])

  const mark = (index, status) => setItems((list) => list.map((item, i) => (
    i === index ? { ...item, status } : item
  )))

  const save = async () => {
    const payload = items
      .filter((i) => i.status !== 'auto')
      .map((i) => ({
        tmdb_season: i.tmdb_season, tmdb_episode: i.tmdb_episode,
        local_season: i.local_season, local_episode: i.local_episode,
        status: i.status, confidence: i.confidence, evidence: i.evidence,
      }))
    setBusy(true); setMsg('')
    try {
      const res = await api.episodeMappingSave(media.id, payload)
      await onDone?.()
      onClose?.()
      notify(`已保存 ${res.saved} 条映射决策`)
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  const low = items.filter((i) => Number(i.confidence || 0) < 0.6).length
  return (
    <Modal title="季集映射确认" onClose={onClose} wide className="compare-modal">
      {busy && <p className="muted small">处理中…</p>}
      {msg && <p className="hint-text">{msg}</p>}
      <div className="compare-head">
        <div className="compare-summary muted small">
          共 {items.length} 集 · 低置信度 {low} 集 · 置信度综合标题、播出日期、时长和集号
        </div>
        <div className="compare-controls">
          <button className="btn subtle small-btn" onClick={load}>刷新</button>
        </div>
      </div>
      <div className="compare-table-wrap">
        <table className="tmm-table compare-table">
          <thead><tr>
            <th>在线季集</th><th>在线标题</th><th>本地季集</th>
            <th>置信度</th><th>证据</th><th>决策</th>
          </tr></thead>
          <tbody>
            {items.map((item, index) => (
              <tr key={`${item.tmdb_season}-${item.tmdb_episode}`}>
                <td>S{String(item.tmdb_season).padStart(2, '0')}E{String(item.tmdb_episode).padStart(2, '0')}</td>
                <td title={item.tmdb_title}>{item.tmdb_title || '-'}</td>
                <td>{item.local_season
                  ? `S${String(item.local_season).padStart(2, '0')}E${String(item.local_episode).padStart(2, '0')}`
                  : <span className="muted">未匹配</span>}</td>
                <td>{Number(item.confidence || 0).toFixed(2)}</td>
                <td className="compare-file" title={item.evidence}>{item.evidence || '-'}</td>
                <td>
                  <button className={`btn small-btn ${item.status === 'confirmed' ? '' : 'subtle'}`}
                    onClick={() => mark(index, item.status === 'confirmed' ? 'auto' : 'confirmed')}>
                    {item.status === 'confirmed' ? '已确认' : '确认'}
                  </button>
                  {' '}
                  <button className={`btn small-btn ${item.status === 'rejected' ? '' : 'subtle'}`}
                    onClick={() => mark(index, item.status === 'rejected' ? 'auto' : 'rejected')}>
                    {item.status === 'rejected' ? '已否决' : '否决'}
                  </button>
                </td>
              </tr>
            ))}
            {!items.length && !busy && <tr><td colSpan="6" className="muted">暂无可确认的映射</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="modal-actions">
        <button className="btn subtle" onClick={onClose}>取消</button>
        <button className="btn" disabled={busy || !items.some((i) => i.status !== 'auto')} onClick={save}>保存决策</button>
      </div>
    </Modal>
  )
}

export function TvCompareModal({ media, initialExternalId = '', initialData = null, onClose, onDone }) {
  // 候选选中时已在后台预取比较数据；ID 一致时直接渲染，省掉打开窗口的等待。
  const preloaded = initialData
    && (!initialExternalId || String(initialData.external_id || '') === String(initialExternalId))
    ? initialData : null
  const [data, setData] = useState(preloaded)
  const [sortBy, setSortBy] = useState('air')  // air | file
  const [checked, setChecked] = useState(() => {
    const init = {}
    ;(preloaded?.rows || []).forEach((r) => {
      if (r.local_id && (r.matched || r.local_only)) init[r.local_id] = true
    })
    return init
  })
  const [busy, setBusy] = useState(!preloaded)
  const [msg, setMsg] = useState('')
  const [mappingOpen, setMappingOpen] = useState(false)

  const load = async () => {
    setBusy(true); setMsg('')
    try {
      const res = await api.tvCompare({
        media_id: media.id, provider: 'tmdb', external_id: initialExternalId || '', refresh: true,
      })
      setData(res)
      const init = {}
      ;(res.rows || []).forEach((r) => {
        if (r.local_id && (r.matched || r.local_only)) init[r.local_id] = true
      })
      setChecked(init)
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }
  useEffect(() => { if (!preloaded) load() }, [])  // 无预取结果时才发起请求

  const rows = React.useMemo(() => {
    const list = [...(data?.rows || [])]
    if (sortBy === 'file') {
      list.sort((a, b) => (a.file_name || '').localeCompare(b.file_name || '', 'zh'))
    } else {
      list.sort((a, b) => (a.season - b.season) || (a.episode - b.episode))
    }
    return list
  }, [data, sortBy])

  const toggleRow = (id) => setChecked((s) => ({ ...s, [id]: !s[id] }))
  const toggleAll = () => {
    const ids = rows.filter((r) => r.local_id).map((r) => r.local_id)
    const allOn = ids.length && ids.every((id) => checked[id])
    setChecked(Object.fromEntries(ids.map((id) => [id, !allOn])))
  }
  const selectedCount = Object.values(checked).filter(Boolean).length

  const apply = async () => {
    const mappings = rows
      .filter((r) => r.local_id && checked[r.local_id])
      .map((r) => ({
        local_id: r.local_id, season: r.season, episode: r.episode,
        title: r.remote_title || r.local_title, air_date: r.air_date,
        tmdb_episode_id: r.tmdb_episode_id,
      }))
    if (!mappings.length) { setMsg('请先勾选要应用的剧集'); return }
    setBusy(true); setMsg('')
    try {
      const res = await api.tvCompareApply({ media_id: media.id, mappings })
      await onDone?.()
      onClose?.()
      notify(`已更新 ${res.updated} 集`)
      return
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  const s = data?.stats || {}
  return (
    <>
    <Modal title="将本地文件与可用剧集列表进行比较" onClose={onClose}
      wide className="compare-modal">
      {busy && <p className="muted small">处理中…</p>}
      {msg && <p className="hint-text">{msg}</p>}
      <div className="compare-head">
        <div className="compare-summary muted small">
          本地 {s.local || 0} 集 · 在线 {s.remote || 0} 集 · 已匹配 {s.matched || 0}
          {s.remote_only ? ` · 本地缺失 ${s.remote_only} 集` : ''}
          {s.local_only ? ` · 在线缺失 ${s.local_only} 集` : ''}
        </div>
        <div className="compare-controls">
          <button className="btn subtle small-btn" title="重新读取在线剧集目录" onClick={load}>刷新</button>
          <button className="btn subtle small-btn" title="按标题、日期、时长校验每一集的映射" onClick={() => setMappingOpen(true)}>映射确认</button>
          <button className="btn subtle small-btn" onClick={toggleAll}>
            {selectedCount ? `取消全选 (${selectedCount})` : '全选'}
          </button>
          <select value={sortBy} onChange={(e) => setSortBy(e.target.value)} title="排序方式">
            <option value="air">播出顺序</option>
            <option value="file">文件顺序</option>
          </select>
        </div>
      </div>
      <div className="compare-table-wrap">
        <table className="tmm-table compare-table">
          <thead><tr>
            <th className="tmm-check-col"></th>
            <th>季</th><th>集</th><th>播出时间</th>
            <th>文件名</th><th>标题</th><th>剧集组</th>
          </tr></thead>
          <tbody>
            {busy && !data && Array.from({ length: 13 }, (_, i) => (
              <tr key={`cmp-sk-${i}`} className="skeleton-row">
                <td className="tmm-check-col"><span className="skeleton sk-check" /></td>
                <td><span className="skeleton sk-id" /></td>
                <td><span className="skeleton sk-id" /></td>
                <td><span className="skeleton sk-year" /></td>
                <td><span className="skeleton sk-title" /></td>
                <td><span className="skeleton sk-title" /></td>
                <td><span className="skeleton sk-id" /></td>
              </tr>
            ))}
            {!busy && rows.map((r) => (
              <tr key={`${r.season}-${r.episode}`}
                className={`${!r.local_id ? 'remote-only' : ''}${r.local_only ? 'local-only' : ''}`}
                title={!r.local_id ? '在线有这一集，但本地没有对应文件' : (r.local_only ? '本地有文件，但在线剧集目录中没有这一集' : undefined)}>
                <td className="tmm-check-col">
                  {r.local_id && <input type="checkbox" checked={!!checked[r.local_id]}
                    onChange={() => toggleRow(r.local_id)} />}
                </td>
                <td>{r.season}</td>
                <td>{r.episode}</td>
                <td>{r.air_date || '-'}</td>
                <td className="compare-file" title={r.file_name}>{r.file_name || <span className="muted">（无本地文件）</span>}</td>
                <td>{r.remote_title || r.local_title || '-'}</td>
                <td>{r.group || '-'}</td>
              </tr>
            ))}
            {!rows.length && !busy && <tr><td colSpan="7" className="muted">暂无可比较的剧集</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="modal-actions">
        <button className="btn subtle" onClick={onClose}>取消</button>
        <button className="btn" disabled={busy || !selectedCount} onClick={apply}>应用选中映射</button>
      </div>
    </Modal>
    {mappingOpen && <EpisodeMappingModal media={media} externalId={initialExternalId}
      onClose={() => setMappingOpen(false)} onDone={onDone} />}
    </>
  )
}

// 刮削完成后的 Emby 命名检查：列出目录/季目录/文件的当前名与目标名，确认后重命名。
export const namingSummary = (info) => {
  const c = info?.counts || {}
  return [
    c.folder ? `${c.folder} 个目录` : '',
    c.season ? `${c.season} 个季目录` : '',
    c.move ? (info?.media_type === 'movie'
      ? `${c.move} 个文件需新建电影目录` : `${c.move} 个分集需归入季目录`) : '',
    c.file ? `${c.file} 个文件` : '',
    c.sidecar ? `${c.sidecar} 个附属文件需归位` : '',
    c.stray ? `${c.stray} 个元数据错位` : '',
    c.empty_dir ? `${c.empty_dir} 个空目录` : '',
    c.junk ? `${c.junk} 个无效文件` : '',
  ].filter(Boolean).join('、')
}

// 右下角提示：刮削完成后告诉用户命名可整理。需要用户确认，不会自动消失。
export function NamingNotice({ info, onOpen, onClose }) {
  const summary = namingSummary(info)
  const c = info?.counts || {}
  const cleanupOnly = !c.folder && !c.season && !c.move && !c.file && !c.sidecar && !c.stray
    && (c.junk || c.empty_dir)
  return (
    <div className="naming-toast" role="status">
      <div className="naming-toast-head">
        <strong>{cleanupOnly ? '目录待清理' : '命名待整理'}</strong>
        <button className="icon-btn" onClick={onClose} title="关闭">×</button>
      </div>
      <p className="naming-toast-title">
        {info?.title || '当前条目'}{info?.year ? ` (${info.year})` : ''}
      </p>
      <p className="naming-toast-meta">
        {summary
          ? `${summary}${cleanupOnly ? '，待确认清理' : '，不符合 Emby 命名规则'}`
          : (cleanupOnly ? '存在待清理文件' : '目录结构不符合 Emby 命名规则')}
      </p>
      <div className="naming-toast-actions">
        <button className="btn small-btn" onClick={onOpen}>查看并整理</button>
        <button className="btn subtle small-btn" onClick={onClose}>忽略</button>
      </div>
      <p className="naming-toast-hint">需要你确认后才会改动文件</p>
    </div>
  )
}

export function VideoNamingModal({ info, onClose, onDone }) {
  const items = info?.items || []
  const [selected, setSelected] = useState(() =>
    Object.fromEntries(items.map((i) => [i.current, true])))
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [result, setResult] = useState(null)

  const chosen = items.filter((i) => selected[i.current])
  const allOn = items.length > 0 && chosen.length === items.length
  const summary = namingSummary(info)
  const isMovie = info?.media_type === 'movie'
  const junkCount = chosen.filter((i) => i.kind === 'junk').length
  const dirCount = chosen.filter((i) => i.kind === 'empty_dir').length

  const apply = async () => {
    if (!chosen.length) return
    if (junkCount || dirCount) {
      const parts = [
        junkCount ? `${junkCount} 个无效文件` : '',
        dirCount ? `${dirCount} 个空目录` : '',
      ].filter(Boolean).join('、')
      if (!window.confirm(`将删除 ${parts}（不可恢复），其余项按 Emby 规则整理。确定继续？`)) return
    }
    setBusy(true); setMsg('')
    try {
      const res = await api.videoNamingApply(info.media_id, chosen.map((i) => i.current))
      if (res.ok && !(res.errors || []).length) {
        // 成功就关窗，结果只留一条右下角提示，不再弹居中提示挡着界面
        onDone?.(res)
        onClose?.()
        return
      }
      setResult(res)
      setMsg(res.message || '重命名未完成')
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  return (
    <Modal title="命名检查 · Emby 规则" onClose={onClose} className="naming-modal">
      <div className="naming-head">
        <strong>{info?.title || '当前条目'}{info?.year ? ` (${info.year})` : ''}</strong>
        <span className="muted small">
          {summary ? `${summary}，建议按 Emby 规则整理` : '命名已符合规则'}
        </span>
        <span className="naming-rule">
          {info?.media_type === 'movie'
            ? '规则：电影名 (年份) / 电影名 (年份).mkv'
            : '规则：剧名 (年份) / Season 01 / 剧名 - S01E01 - 分集标题.mkv · 剧照同名 -thumb.jpg'}
        </span>
      </div>
      {!!(info?.warnings || []).length && (
        <ul className="naming-warn">{(info.warnings || []).map((w, i) => <li key={i}>{w}</li>)}</ul>
      )}
      {items.length > 0 && (
        <>
          <div className="naming-toolbar">
            <label className="check-field">
              <input type="checkbox" checked={allOn}
                onChange={() => setSelected(Object.fromEntries(items.map((i) =>
                  [i.current, !allOn])))} />
              全选
            </label>
            <span className="muted small">已选 {chosen.length} / {items.length} 项</span>
          </div>
          <div className="naming-scroll">
            <table className="naming-table">
              <thead>
                <tr><th /><th>项目</th><th>当前名称</th><th>目标名称</th><th>说明</th></tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.current}>
                    <td><input type="checkbox" checked={!!selected[item.current]}
                      onChange={() => setSelected((s) => ({ ...s, [item.current]: !s[item.current] }))} /></td>
                    <td className="naming-kind">{
                      item.kind === 'folder' ? '目录'
                        : item.kind === 'new_folder' ? '新建目录'
                          : item.kind === 'season' ? '季目录'
                          : item.kind === 'move' ? (isMovie ? '移入目录' : '归入季')
                            : item.kind === 'sidecar' ? '附属文件'
                              : item.kind === 'stray' ? '错位元数据'
                                : item.kind === 'empty_dir' ? '空目录'
                                  : item.kind === 'junk' ? '无效文件' : item.label
                    }</td>
                    <td className="naming-name" title={item.current}>{item.current_name}</td>
                    <td className="naming-name" title={item.target}>{item.target_name}</td>
                    <td className="naming-reason">{item.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {!!msg && <p className={`naming-msg${result && !result.ok ? ' bad' : ''}`}>{msg}</p>}
      {!!(result?.errors || []).length && (
        <ul className="error-list">{result.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
      )}
      <div className="modal-actions">
        <button className="btn subtle" onClick={onClose}>{result ? '关闭' : '稍后再说'}</button>
        <button className="btn" disabled={busy || !chosen.length} onClick={apply}>
          执行整理{chosen.length ? `（${chosen.length}）` : ''}
        </button>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------- 下载目录整理器

function ingestSize(bytes) {
  const n = Number(bytes) || 0
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(0)} MB`
  if (n >= 1024) return `${(n / 1024).toFixed(0)} KB`
  return `${n} B`
}

const INGEST_KIND_LABEL = { movie: '电影', tv: '节目', music: '音乐', unknown: '待确认' }
// 自动初步分类（任务 4 的 media_kind）→ 展示徽章
const MEDIA_KIND_LABEL = {
  music: '音乐', movie: '电影', movie_series: '系列电影', tv: '节目',
  mixed: '混合内容', unknown: '待判定',
}
const INGEST_STATUS_LABEL = {
  pending: '待识别', identified: '已识别', confirmed: '已确认', moved: '已迁移',
  scraped: '已刮削', skipped: '已跳过', incomplete: '下载未完成', failed: '失败',
}

export function IngestModal({ onClose, startTask, onScrape, scrollStateRef, refreshTick = 0 }) {
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState({})
  const [busy, setBusy] = useState('')
  const [progress, setProgress] = useState('')
  const [msg, setMsg] = useState('')
  const [msgError, setMsgError] = useState(false)
  const [showConfig, setShowConfig] = useState(false)
  const [dirInput, setDirInput] = useState('')
  const [cats, setCats] = useState({ movie: '电影', tv: '节目', music: '音乐' })
  const [nameDraft, setNameDraft] = useState({})
  const [listQuery, setListQuery] = useState('')
  const [loadError, setLoadError] = useState('')
  const pollRef = useRef(null)
  const listRef = useRef(null)
  const restoredScrollRef = useRef(false)

  const load = async () => {
    try {
      const res = await api.ingestItems()
      setLoadError('')
      setData(res)
      setCats(res.config?.categories || cats)
      // 默认为「已识别/待识别且有把握」的条目打勾，高置信批量通过
      setSelected((prev) => {
        if (Object.keys(prev).length) return prev
        const next = {}
        for (const item of res.items || []) {
          if (['identified', 'confirmed'].includes(item.status)) next[item.id] = true
          else if (item.status === 'pending' && item.confidence >= 0.7 && item.kind !== 'unknown') next[item.id] = true
        }
        return next
      })
    } catch (e) { setLoadError(e.message); setMsgError(true); setMsg(e.message) }
  }

  useEffect(() => { load(); return () => clearInterval(pollRef.current) }, [])

  // 去刮削时弹窗会卸载，离开前记下滚动位置；回来后数据加载完再按原位置恢复。
  useEffect(() => () => {
    const list = listRef.current
    if (!list || !scrollStateRef) return
    scrollStateRef.current = {
      listTop: list.scrollTop,
      bodyTop: list.closest('.modal-body')?.scrollTop || 0,
    }
  }, [scrollStateRef])

  useEffect(() => {
    if (!data || restoredScrollRef.current || !scrollStateRef?.current) return
    restoredScrollRef.current = true
    const { listTop, bodyTop } = scrollStateRef.current
    requestAnimationFrame(() => {
      const list = listRef.current
      if (!list) return
      if (bodyTop) list.closest('.modal-body')?.scrollTo({ top: bodyTop })
      if (listTop) list.scrollTo({ top: listTop })
    })
  }, [data, scrollStateRef])

  // 后台任务结束（包括从整理目录发起的刮削）后同步刷新清单，移除已完成条目。
  const firstRefreshRef = useRef(true)
  useEffect(() => {
    if (firstRefreshRef.current) { firstRefreshRef.current = false; return }
    load()
  }, [refreshTick])

  const pollUntilIdle = (label, taskId) => {
    setBusy(label)
    setProgress('任务已提交…')
    clearInterval(pollRef.current)
    let ticks = 0
    pollRef.current = setInterval(async () => {
      ticks += 1
      try {
        if (taskId) {
          // 任务中心权威状态：直接展示后端 progress.message，避免靠清单指纹猜测完成。
          const task = await api.task(taskId)
          const parts = [task.done ? `${task.done}${task.total ? `/${task.total}` : ''}` : '', task.message]
            .filter(Boolean)
          setProgress(parts.join(' · '))
          if (['done', 'failed', 'cancelled'].includes(task.status)) {
            clearInterval(pollRef.current)
            setBusy('')
            setProgress('')
            setMsgError(task.status !== 'done')
            // 任务中心已经显示后端 progress.message；弹窗内只留结论，避免同一句结果重复两遍。
            setMsg(task.status === 'done'
              ? `${label}完成`
              : `${label}未完成：${task.message || '请到任务中心查看'}`)
            load()
            return
          }
        }
        if (ticks > 120) {
          clearInterval(pollRef.current)
          setBusy(''); setProgress('')
          setMsgError(true); setMsg(`${label}超时，请到任务中心查看进度`)
        }
      } catch (e) {
        clearInterval(pollRef.current)
        setBusy(''); setProgress('')
        setMsgError(true); setMsg(e.message)
      }
    }, 1200)
  }

  const runTask = async (fn, label, meta) => {
    setMsgError(false); setMsg('')
    try {
      const res = await fn()
      if (res?.task_id) {
        startTask?.(res.task_id, meta || null, label)
        pollUntilIdle(label, res.task_id)
      } else {
        setMsg(res?.message || `${label}完成`)
        load()
      }
    } catch (e) { setMsgError(true); setMsg(e.message) }
  }

  // 「去刮削」：后端会确认最可能的候选、必要时先归集并登记媒体文件，
  // 拿到 media_id 后交给上层打开既有的刮削界面，刮削完按设置自动命名。
  const scrapeItem = async (item) => {
    setBusy('准备刮削'); setMsgError(false); setMsg(''); setProgress('')
    try {
      const res = await api.ingestScrapeEntry(item.id)
      setMsg(res.message || `已准备「${res.title || item.name}」`)
      load()
      onScrape?.(res.media_id, item.id, res.media_type || item.kind)
    } catch (e) {
      setMsgError(true)
      setMsg(`进入刮削失败：${e.message}`)
      setBusy(''); setProgress('')
      load()
    }
  }

  const saveConfig = async (nextDirs, nextCats) => {
    try {
      const res = await api.ingestSaveConfig({
        dirs: nextDirs ?? data?.config?.dirs ?? [],
        categories: nextCats || cats,
      })
      setData((d) => (d ? { ...d, config: res } : d))
      setMsg('目录配置已保存')
    } catch (e) { setMsg(e.message) }
  }

  const addDir = async () => {
    const path = dirInput.trim()
    if (!path) return
    const dirs = [...(data?.config?.dirs || []), path]
    setDirInput('')
    await saveConfig(dirs)
  }

  const removeDir = async (dir) => {
    const dirs = (data?.config?.dirs || []).filter((d) => d !== dir)
    await saveConfig(dirs)
  }

  const pickDir = async () => {
    try {
      const res = await api.pickFolder('选择下载目录')
      if (res?.path) setDirInput(res.path)
    } catch (e) { setMsg(e.message) }
  }

  const items = data?.items || []
  const doneStatuses = ['moved', 'skipped', 'scraped', 'incomplete']
  const chosenIds = items.filter((i) => selected[i.id] && !doneStatuses.includes(i.status))
    .map((i) => i.id)
  const needsIdentify = items.some((i) => ['movie', 'tv'].includes(i.kind)
    && !doneStatuses.includes(i.status))

  const updateItem = async (id, body) => {
    try {
      const res = await api.ingestUpdateItem(id, body)
      // 多视频合集被改成「电影」时，后端会拆成多个单片条目，直接刷新清单。
      if (res?.split?.created?.length) {
        setMsg(res.split.message || `已拆分为 ${res.split.created.length} 个电影条目`)
        load()
        return
      }
      setData((d) => ({
        ...d,
        items: (d.items || []).map((i) => (i.id === id ? { ...i, ...body, choice: body.choice || i.choice } : i)),
      }))
    } catch (e) { setMsg(e.message) }
  }

  // 人工改识别名称：写回后端并让旧候选失效，下一次批量识别按新名字搜索。
  const saveName = async (item) => {
    const value = (nameDraft[item.id] ?? '').trim()
    const current = item.clean_title || item.title_guess || ''
    if (!value || value === current) return
    setMsgError(false)
    try {
      await api.ingestUpdateItem(item.id, {
        title_guess: value, clean_title: value, reset_identification: true,
      })
      setData((d) => ({
        ...d,
        items: (d.items || []).map((i) => (i.id === item.id ? {
          ...i, title_guess: value, clean_title: value, candidates: [],
          choice: {}, status: 'pending', confidence: 0, error: '',
        } : i)),
      }))
      setMsg(`识别名称已改为「${value}」，点「批量识别」按新名字搜索并刮削`)
    } catch (e) {
      setMsgError(true); setMsg(e.message)
      // 乐观更新失败：把输入框回滚到后端仍保存的旧名称。
      setNameDraft((d) => ({ ...d, [item.id]: current }))
    }
  }

  const chooseCandidate = (item, cand) => {
    const choice = item.kind === 'music'
      ? { artist: cand.artist || '', album: cand.title || '', year: cand.year || '' }
      : { title: cand.title, year: cand.year, external_id: cand.id, score: cand.score }
    updateItem(item.id, { choice, status: 'confirmed', confidence: (cand.score || 0) / 100 })
  }

  // 人工标记类型：写 user_kind，此后任何自动分类不得覆盖。
  const setKindManually = async (item, kind) => {
    if (kind === 'unknown') return
    try {
      await api.ingestSetKind(item.id, kind)
      const legacy = kind === 'music' ? 'music'
        : kind === 'tv' ? 'tv'
          : kind === 'movie' ? 'movie'
            : kind === 'movie_series' ? 'movie' : 'unknown'
      setData((d) => d ? {
        ...d,
        items: (d.items || []).map((i) => i.id === item.id
          ? { ...i, media_kind: kind, user_kind: kind, kind: legacy } : i),
      } : d)
      setMsg(`已将「${item.name}」标记为 ${MEDIA_KIND_LABEL[kind] || kind}`)
    } catch (e) { setMsgError(true); setMsg(e.message) }
  }

  // 自动初步整理：音乐全自动入库，视频只生成方案（dry_run 之外不移动视频）。
  const autoOrganize = () => {
    const autoCount = items.filter((i) => (i.media_kind || i.kind) === 'music'
      && Number(i.confidence) >= 0.9 && !doneStatuses.includes(i.status)).length
    const videoCount = items.filter((i) => ['movie', 'movie_series', 'tv', 'mixed']
      .includes(i.media_kind || i.kind) && !doneStatuses.includes(i.status)).length
    if (!autoCount && !videoCount) { setMsg('没有可自动整理的内容'); return }
    const tip = `将自动入库 ${autoCount} 条音乐，并为 ${videoCount} 条视频生成整理方案（视频默认不自动移动）。继续？`
    if (!window.confirm(tip)) return
    runTask(() => api.ingestAutoOrganize({}), '自动初步整理')
  }

  const skip = async (ids) => {
    let before = null
    setData((d) => {
      if (!d) return d
      before = d.items
      return { ...d, items: d.items.map((i) => ids.includes(i.id) ? { ...i, status: 'skipped' } : i) }
    })
    try {
      await api.ingestSkip(ids)
      setMsg(`已跳过 ${ids.length} 项`)
      setSelected((s) => {
        const next = { ...s }; ids.forEach((id) => { delete next[id] }); return next
      })
      load()
    } catch (e) {
      if (before) setData((d) => (d ? { ...d, items: before } : d))
      setMsgError(true); setMsg(e.message)
    }
  }

  const q = listQuery.trim().toLowerCase()
  const visibleItems = q
    ? items.filter((i) => [i.name, i.path, i.clean_title, i.title_guess]
      .some((v) => String(v || '').toLowerCase().includes(q)))
    : items
  const groups = [
    { kind: 'tv', title: '节目' },
    { kind: 'movie', title: '电影' },
    { kind: 'music', title: '音乐' },
    { kind: 'unknown', title: '待确认' },
  ].map((g) => ({ ...g, rows: visibleItems.filter((i) => i.kind === g.kind && !doneStatuses.includes(i.status)) }))
    .filter((g) => g.rows.length)

  const counts = data?.counts || {}
  const identifiedCount = (counts.identified || 0) + (counts.confirmed || 0) + (counts.moved || 0) + (counts.scraped || 0)
  const confirmedCount = (counts.confirmed || 0) + (counts.moved || 0) + (counts.scraped || 0)
  const steps = [
    { label: '扫描', hint: items.length ? `${items.length} 项` : '未扫描', done: items.length > 0 },
    { label: '识别', hint: identifiedCount ? `${identifiedCount} 项` : '待识别', done: identifiedCount > 0 },
    { label: '确认归集', hint: confirmedCount ? `${confirmedCount} 项` : '待确认', done: confirmedCount > 0 },
    { label: '刮削命名', hint: counts.scraped ? `${counts.scraped} 项` : '待刮削', done: counts.scraped > 0 },
  ]
  const activeStep = steps.findIndex((s) => !s.done)

  return (
    <Modal title="整理下载目录" onClose={onClose} wide>
      <div className="ingest-head">
        <div className="ingest-dirs">
          {(data?.config?.dirs || []).map((dir) => (
            <span key={dir} className={`ingest-dir-chip${(data?.config?.missing || []).includes(dir) ? ' bad' : ''}`}>
              {dir}
              <button className="icon-btn" title="移除" onClick={() => removeDir(dir)}>×</button>
            </span>
          ))}
          {!(data?.config?.dirs || []).length && <span className="muted small">还没有配置下载目录</span>}
        </div>
        <div className="ingest-filter">
          <input className="input" placeholder="筛选条目名称 / 路径" value={listQuery}
            onChange={(e) => setListQuery(e.target.value)} aria-label="筛选整理条目" />
          {!!listQuery && <button className="icon-btn" title="清除筛选" onClick={() => setListQuery('')}>×</button>}
        </div>
        <div className="ingest-actions">
          <button className="btn subtle small-btn" onClick={() => setShowConfig((v) => !v)}>
            {showConfig ? '收起设置' : '目录设置'}
          </button>
          <button className="btn subtle small-btn" disabled={!!busy || !(data?.config?.dirs || []).length}
            title="只做目录结构遍历与自动分类，不请求网络"
            onClick={() => runTask(api.ingestScan, '扫描目录')}>扫描目录（仅结构）</button>
          <button className="btn small-btn" disabled={!!busy || !items.length}
            title="音乐自动匹配刮削并移动；视频只生成方案待确认"
            onClick={autoOrganize}>自动初步整理</button>
          <button className="btn subtle small-btn" disabled={!!busy || !needsIdentify}
            title="按每条的识别名称搜索 TMDB 候选，确认后自动归集、刮削并按需命名"
            onClick={() => runTask(() => api.ingestBatchScrape([]), '批量识别')}>批量识别</button>
          <button className="btn small-btn" disabled={!!busy || !chosenIds.length}
            onClick={() => runTask(() => api.ingestApply(chosenIds), `迁移 ${chosenIds.length} 项`, { mediaId: null })}>
            执行迁移{chosenIds.length ? `（${chosenIds.length}）` : ''}
          </button>
        </div>
      </div>

      <div className="ingest-steps">
        {steps.map((step, index) => (
          <div key={step.label}
            className={`ingest-step${step.done ? ' done' : ''}${index === activeStep ? ' active' : ''}`}>
            <span className="ingest-step-no">{step.done ? '✓' : index + 1}</span>
            <span className="ingest-step-label">{step.label}</span>
            <small>{step.hint}</small>
          </div>
        ))}
      </div>

      {showConfig && (
        <div className="ingest-config">
          <div className="ingest-config-row">
            <input className="input" placeholder="输入下载目录绝对路径，或点浏览选择" value={dirInput}
              onChange={(e) => setDirInput(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') addDir() }} />
            <button className="btn subtle small-btn" onClick={pickDir}>浏览…</button>
            <button className="btn subtle small-btn" onClick={addDir}>添加</button>
          </div>
          <div className="ingest-config-row">
            <label className="muted small">分类子目录名：</label>
            {['movie', 'tv', 'music'].map((key) => (
              <label key={key} className="check-field">
                {INGEST_KIND_LABEL[key]}
                <input className="input ingest-cat-input" value={cats[key] || ''}
                  onChange={(e) => setCats((c) => ({ ...c, [key]: e.target.value }))}
                  onBlur={() => saveConfig(undefined, cats)} />
              </label>
            ))}
          </div>
          <p className="muted small">整理后每个下载目录内会生成这三个子目录，内容按类型迁入；同名目标按内容合并（适合每季一个文件夹的剧）。</p>
        </div>
      )}

      {(busy || msg) && (
        <div className={`ingest-msg${msgError ? ' error' : ''}`} role={msgError ? 'alert' : 'status'}>
          <span>{busy ? `${busy}中…${progress ? ` · ${progress}` : ''}` : msg}</span>
          {busy && (() => {
            const m = progress.match(/(\d+)\s*\/\s*(\d+)/)
            const pct = m && Number(m[2]) ? Math.min(100, (Number(m[1]) / Number(m[2])) * 100) : null
            return <div className={`ingest-progress${pct === null ? ' indeterminate' : ''}`}>
              <div style={pct === null ? undefined : { width: `${pct}%` }} />
            </div>
          })()}
          {!busy && msgError && <button className="btn subtle small-btn" onClick={load}>重新加载</button>}
        </div>
      )}

      {chosenIds.length > 0 && (
        <div className="ingest-batch-bar">
          <span>已选 <strong>{chosenIds.length}</strong> 项</span>
          <button className="btn subtle small-btn" onClick={() => skip(chosenIds)}>跳过选中</button>
          <button className="btn subtle small-btn" onClick={() => setSelected({})}>取消选择</button>
          <small className="muted">执行迁移会移动并重命名文件，请确认清单后再执行</small>
        </div>
      )}

      <div className="ingest-list" ref={listRef}>
        {!data && [0, 1, 2, 3].map((i) => (
          <div key={i} className="ingest-skeleton-row">
            <span className="skeleton sk-check" />
            <span className="skeleton sk-title" />
            <span className="skeleton sk-year" />
          </div>
        ))}
        {data && loadError && (
          <div className="state-block error-state" role="alert">
            <span>整理清单加载失败：{loadError}</span>
            <button className="btn subtle small-btn" onClick={load}>重试</button>
          </div>
        )}
        {data && !loadError && !items.length && (
          <div className="state-block empty-state">
            <strong>还没有待整理的内容</strong>
            <span>配置下载目录后点「扫描下载目录」，先识别再确认迁移。</span>
          </div>
        )}
        {data && !loadError && items.length && !visibleItems.length && (
          <div className="state-block empty-state">
            <strong>没有符合「{listQuery}」的条目</strong>
            <button className="btn subtle small-btn" onClick={() => setListQuery('')}>清除筛选</button>
          </div>
        )}
        {groups.map((group) => (
          <div key={group.kind} className="ingest-group">
            <div className="ingest-group-head">
              <strong>{group.title}</strong>
              <span className="muted small">{group.rows.length} 项</span>
            </div>
            {group.rows.map((item) => {
              const choice = item.choice || {}
              const candidates = item.candidates || []
              // 展示用户当前选中的候选（人工比对回填后不一定是第一个），其余作为备选。
              const topCand = candidates.find((c) => String(choice.external_id || '') === String(c.id)) || candidates[0]
              // 音乐候选没有「最可能」卡片，全部列出；影视只列当前候选之外的备选。
              const alternates = ['music', 'unknown'].includes(item.kind)
                ? candidates.slice(0, 3)
                : candidates.filter((c) => c !== topCand).slice(0, 3)
              const scraped = !!item.media_scraped && item.status !== 'scraped'
              const statusText = `${INGEST_STATUS_LABEL[item.status] || item.status}${scraped ? ' · 已刮削' : ''}`
              return (
                <div key={item.id} className={`ingest-row${item.status === 'incomplete' || item.status === 'failed' ? ' dim' : ''}`}>
                  <input type="checkbox" checked={!!selected[item.id]} disabled={item.status === 'incomplete'}
                    onChange={() => setSelected((s) => ({ ...s, [item.id]: !s[item.id] }))} />
                  <div className="ingest-main">
                    <div className="ingest-name-line">
                      <span className="ingest-name" title={item.path}>{item.name}</span>
                      <span className={`ingest-kind-badge k-${item.media_kind || item.kind}`}
                        title={item.media_kind === 'mixed' && item.children?.length
                          ? item.children.map((c) => `${MEDIA_KIND_LABEL[c.media_kind] || c.media_kind} ${c.count}`).join(' · ')
                          : ''}>
                        {MEDIA_KIND_LABEL[item.media_kind] || MEDIA_KIND_LABEL[item.kind] || '待判定'}
                      </span>
                      {!!item.user_kind && <span className="ingest-manual-tag" title="已手动标记，自动分类不再覆盖">已手动标记</span>}
                      <span className={`ingest-status s-${item.status}${scraped ? ' s-scraped' : ''}`}>{statusText}</span>
                    </div>
                    {/* 识别名称独占下一行，提示放进 placeholder，不再单独占一个标签 */}
                    <div className="ingest-title-line">
                      <input className="input ingest-title-input"
                        placeholder="识别名称（可修改）"
                        title="不对可改，批量识别按此名称搜索"
                        value={nameDraft[item.id] ?? (item.clean_title || item.title_guess || '')}
                        onChange={(e) => setNameDraft((d) => ({ ...d, [item.id]: e.target.value }))}
                        onBlur={() => saveName(item)}
                        onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }} />
                      {['movie', 'tv'].includes(item.kind) && item.status !== 'incomplete' && !topCand && (
                        <button className="btn subtle small-btn" disabled={!!busy}
                          title="按当前识别名称搜索候选，确认后打开刮削界面"
                          onClick={() => scrapeItem(item)}>去刮削 →</button>
                      )}
                    </div>
                    <div className="ingest-meta">
                      {item.video_count ? `${item.video_count} 个视频` : ''}
                      {item.audio_count ? `${item.video_count ? ' · ' : ''}${item.audio_count} 个音频` : ''}
                      {item.file_count ? ` · 共 ${item.file_count} 个文件` : ''}
                      {item.size ? ` · ${ingestSize(item.size)}` : ''}
                      {item.reason ? ` · ${item.reason}` : ''}
                      {item.target_name ? ` · 已归集：${item.target_name.split(/[\\/]/).pop()}` : ''}
                      {item.error ? ` · ${item.error}` : ''}
                    </div>
                    {topCand && !['music', 'unknown'].includes(item.kind) && (
                      <div className="ingest-pick" title="最可能的匹配，点「去刮削」确认后写入元数据">
                        {topCand.poster && (
                          <img className="ingest-pick-poster" src={tmdbProxy(topCand.poster)} alt="" />
                        )}
                        <div className="ingest-pick-info">
                          <span className="ingest-pick-label">最可能</span>
                          <strong>{topCand.title || item.name}</strong>
                          {topCand.year ? <span> · {topCand.year}</span> : null}
                          <small>
                            <span className={`confidence-badge ${(topCand.score || 0) >= 80 ? 'good' : (topCand.score || 0) >= 50 ? 'mid' : 'low'}`}>
                              匹配 {Math.round(topCand.score || 0)}%
                            </span>
                            · TMDB #{topCand.id}
                          </small>
                        </div>
                        <button className="btn small-btn" disabled={!!busy}
                          title="确认该候选、必要时先归集，然后打开刮削界面写入元数据/NFO/海报并按规则命名"
                          onClick={() => scrapeItem(item)}>去刮削 →</button>
                      </div>
                    )}
                    {alternates.length > 0 && (
                      <div className="ingest-candidates" title="其他候选，点选后确认">
                        {alternates.map((cand) => {
                          const active = item.kind === 'music'
                            ? (choice.album === cand.title || (!choice.album && cand.id === 'tag'))
                            : String(choice.external_id || '') === String(cand.id)
                          return (
                            <button key={`${cand.id}-${cand.title}`}
                              className={`ingest-cand${active ? ' active' : ''}`}
                              onClick={() => chooseCandidate(item, cand)}
                              title={cand.reasons || ''}>
                              {cand.title || cand.album || '未命名'}
                              {cand.year ? ` · ${cand.year}` : ''}
                              <small>{Math.round(cand.score || 0)}</small>
                            </button>
                          )
                        })}
                      </div>
                    )}
                  </div>
                  <div className="ingest-row-actions">
                    <select className="input ingest-kind-select" value={item.media_kind || item.kind}
                      onChange={(e) => setKindManually(item, e.target.value)}>
                      <option value="music">音乐</option>
                      <option value="movie">电影</option>
                      <option value="movie_series">系列电影</option>
                      <option value="tv">节目</option>
                      <option value="mixed">混合内容</option>
                      <option value="unknown">待判定</option>
                    </select>
                    <button className="btn subtle small-btn" onClick={() => skip([item.id])}>跳过</button>
                  </div>
                </div>
              )
            })}
          </div>
        ))}
        {items.some((i) => ['moved', 'skipped', 'scraped'].includes(i.status)) && (
          <p className="muted small">
            已完成 {items.filter((i) => i.status === 'scraped').length} 项刮削、
            {items.filter((i) => i.status === 'moved').length} 项迁移、
            {items.filter((i) => i.status === 'skipped').length} 项跳过。
          </p>
        )}
      </div>
    </Modal>
  )
}
