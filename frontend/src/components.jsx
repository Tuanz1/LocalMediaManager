import React, { useEffect, useRef, useState } from 'react'
import { api, deleteConfirm } from './api'

export const FIELD_LABELS = {
  title: '标题', artist: '艺术家', album_artist: '专辑艺术家', album: '专辑',
  genre: '流派', year: '年份', track: '曲目号', disc: '碟号', composer: '作曲',
  comment: '注释', lyrics: '歌词', language: '语言', bpm: 'BPM', copyright: '版权',
}

// 统一主题应用入口：light / dark / system
export function applyTheme(mode) {
  const media = window.matchMedia?.('(prefers-color-scheme: dark)')
  const dark = mode === 'dark' || (mode === 'system' && !!media?.matches)
  document.documentElement.dataset.theme = dark ? 'dark' : 'light'
}

export function Modal({ title, onClose, children, wide = false, className = '' }) {
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className={`modal ${wide ? 'wide' : ''} ${className}`} onMouseDown={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">×</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  )
}

export function TaskPanel({ taskId, onDone }) {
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
    <div className="task-panel">
      <div className="task-line">
        <span className={`status ${task?.status || 'running'}`}>{task?.status || '启动中'}</span>
        <span>{task?.message || '正在处理…'}</span>
      </div>
      <div className="progress"><div style={{ width: `${task?.total ? (task.done / task.total) * 100 : 100}%` }} /></div>
      <div className="muted small">{task?.done || 0} / {task?.total || 0}</div>
      {!!task?.errors?.length && (
        <ul className="error-list">{task.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
      )}
      {task && !['done', 'failed', 'cancelled'].includes(task.status) && (
        <button className="btn subtle" onClick={() => api.cancelTask(taskId)}>取消任务</button>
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
              <select value={provider} onChange={(e) => setProvider(e.target.value)}>
                {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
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
      setMessage(`已更新 ${res.updated} 首（${res.scraped ? '标记为已刮削' : '清除标记'}）`)
      await onDone?.()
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
              <select value={provider} onChange={(e) => setProvider(e.target.value)}>
                {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
              </select>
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
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              {providers.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
            </select>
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

const SETTINGS_TREE = [
  { id: 'general', label: '常规', children: [
    { id: 'ui', label: '界面设置' },
    { id: 'stats', label: '统计' },
    { id: 'operations', label: '操作记录' },
  ] },
  { id: 'preset', label: '媒体中心预设' },
  { id: 'music', label: '音乐', children: [
    { id: 'music-scraper', label: '刮削器' },
    { id: 'music-images', label: '图片与歌词' },
    { id: 'music-organize', label: '整理与命名' },
    { id: 'emby', label: 'Emby 同步' },
  ] },
  { id: 'movie', label: '电影', children: [
    { id: 'movie-scraper', label: '刮削器' },
    { id: 'movie-images', label: '图片' },
    { id: 'movie-nfo', label: 'NFO 设置' },
    { id: 'movie-subtitle', label: '字幕' },
    { id: 'movie-rename', label: '重命名规则' },
  ] },
  { id: 'tv', label: '电视节目', children: [
    { id: 'tv-ui', label: '界面设置' },
    { id: 'tv-dirs', label: '媒体库目录' },
    { id: 'tv-scraper', label: '刮削器选项' },
    { id: 'tv-images', label: '图片' },
    { id: 'tv-nfo', label: 'NFO 设置' },
    { id: 'tv-subtitle', label: '字幕' },
  ] },
  { id: 'automation', label: '自动化', children: [
    { id: 'auto-scrape', label: '自动刮削' },
    { id: 'auto-rename', label: '自动重命名' },
  ] },
]

const SETTINGS_TITLES = {
  ui: '界面设置', stats: '统计', operations: '操作记录', preset: '媒体中心预设',
  'music-scraper': '音乐 · 刮削器', 'music-images': '音乐 · 图片与歌词',
  'music-organize': '音乐 · 整理与命名', emby: 'Emby 同步',
  'movie-scraper': '电影 · 刮削器', 'movie-images': '电影 · 图片',
  'movie-nfo': '电影 · NFO 设置', 'movie-subtitle': '电影 · 字幕', 'movie-rename': '电影 · 重命名规则',
  'tv-ui': '电视节目 · 界面设置', 'tv-dirs': '电视节目 · 媒体库目录',
  'tv-scraper': '电视节目 · 刮削器选项', 'tv-images': '电视节目 · 图片',
  'tv-nfo': '电视节目 · NFO 设置', 'tv-subtitle': '电视节目 · 字幕',
  'auto-scrape': '自动化 · 自动刮削', 'auto-rename': '自动化 · 自动重命名',
}

function PlaceholderSettings({ title, lines }) {
  return (
    <div className="settings-placeholder">
      <strong>{title}</strong>
      {lines.map((line) => <p className="muted small" key={line}>{line}</p>)}
      <span className="tag pending">后续阶段开放</span>
    </div>
  )
}

export function SettingsModal({ settings, onClose, onSaved, onThemeChange, onChanged }) {
  const [form, setForm] = useState(settings)
  const [active, setActive] = useState('ui')
  const [query, setQuery] = useState('')
  const [openGroups, setOpenGroups] = useState(['general', 'music'])
  const [cookie, setCookie] = useState('')
  const [cookieMsg, setCookieMsg] = useState('')
  const [stats, setStats] = useState(null)
  const [ops, setOps] = useState([])
  const [dataError, setDataError] = useState('')

  useEffect(() => {
    if (active === 'stats') api.stats().then(setStats).catch((e) => setDataError(e.message))
    if (active === 'operations') api.operations().then(setOps).catch((e) => setDataError(e.message))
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

  // 影视刮削器配置（电影/电视共用同一套 Provider 设置）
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
      </div>
    </>
  )

  const renderContent = () => {
    if (dataError) return <p className="error">{dataError}</p>
    switch (active) {
      case 'ui':
        return (
          <>
            <div className="theme-picker">
              <span className="theme-picker-label">外观主题</span>
              <div className="theme-options">
                {[
                  { value: 'light', label: '亮色', icon: '☀' },
                  { value: 'dark', label: '深色', icon: '☾' },
                  { value: 'system', label: '随系统', icon: '◐' },
                ].map((t) => (
                  <button key={t.value} type="button" className={`theme-option${(form.theme || 'system') === t.value ? ' active' : ''}`} onClick={() => {
                    setForm({ ...form, theme: t.value }); onThemeChange?.(t.value)
                  }}>
                    <span className="theme-option-icon">{t.icon}</span><span>{t.label}</span>
                  </button>
                ))}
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
      case 'preset':
        return (
          <>
            <span className="muted small">为媒体中心设置优化配置（快速设置媒体管理软件的 NFO 兼容格式与艺术图文件名）。当前仅 Emby 可用，其它预设将后续支持。</span>
            <div className="preset-grid">
              {['Kodi v17+', 'XBMC/Kodi <v17', 'Plex', 'Jellyfin', 'Emby', 'MediaPortal 1.x', 'MediaPortal 2.x'].map((name) => (
                <button key={name} className={`btn ${name === 'Emby' ? '' : 'subtle'}`} disabled={name !== 'Emby'}>{name}</button>
              ))}
            </div>
          </>
        )
      case 'music-scraper':
        return (
          <>
            <label className="stacked"><span>默认刮削源</span>
              <select value={form.scraper_provider || ''} onChange={(e) => setForm({ ...form, scraper_provider: e.target.value })}>
                <option value="netease">网易云音乐</option><option value="qq">QQ音乐</option><option value="migu">咪咕音乐</option>
              </select>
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
            <button className="btn subtle small-btn" onClick={async () => {
              try {
                const ok = await api.saveSettings(form)
                const res = await api.embyTest()
                alert(`连接成功：${res.server || 'Emby'} ${res.version || ''}\nUserId: ${res.user_id}`)
                onSaved(ok)
              } catch (e) { alert(e.message) }
            }}>测试连接</button>
          </>
        )
      case 'auto-scrape':
        return (
          <>
            <span className="muted small">自动刮削会处理全部未刮削条目：优先网易云，无法匹配时依次尝试 QQ 音乐、咪咕，并补全封面、歌词与艺人头像。进度在右下角任务浮层显示。</span>
            <div className="settings-section"><strong>当前默认源</strong><span className="muted small">{{ netease: '网易云音乐', qq: 'QQ音乐', migu: '咪咕音乐' }[form.scraper_provider] || '网易云音乐'}</span></div>
          </>
        )
      case 'movie-scraper':
        return videoScraperForm()
      case 'movie-images':
        return <PlaceholderSettings title="电影图片" lines={[
          '将支持海报 poster、背景 fanart、横幅 banner、剧照与演员头像。',
          '图片按 Emby 友好命名保存到影片目录。',
        ]} />
      case 'movie-nfo':
        return <PlaceholderSettings title="电影 NFO" lines={[
          '已确认：首期生成 NFO，并保留全局开关。',
          '将生成 movie.nfo，包含简介、演员、评分等信息。',
        ]} />
      case 'movie-subtitle':
        return <PlaceholderSettings title="电影字幕" lines={[
          '已确认：只做本地字幕发现与整理，不自动下载字幕。',
          '将支持同名字幕识别、语言后缀规范化与缺失提示。',
        ]} />
      case 'movie-rename':
        return <PlaceholderSettings title="电影重命名规则" lines={[
          '默认模板：Movies/{title} ({year})/{title} ({year}).ext',
          '支持执行前预览、冲突策略、回滚与空目录清理。',
        ]} />
      case 'tv-ui':
        return <PlaceholderSettings title="电视节目界面设置" lines={[
          '当前列表为剧集 → 季 → 分集三级树形结构，点击箭头逐层展开。',
          '后续将支持自定义列与排序字段。',
        ]} />
      case 'tv-dirs':
        return <PlaceholderSettings title="电视节目媒体库目录" lines={[
          '在左侧面板通过「添加目录」并选择媒体类型为「电视」即可新增。',
          '每个目录可配置排除词、最小文件大小与字幕扫描。',
        ]} />
      case 'tv-scraper':
        return videoScraperForm()
      case 'tv-images':
        return <PlaceholderSettings title="电视节目图片" lines={[
          '将支持剧集海报/背景、季海报、单集剧照与演员头像。',
        ]} />
      case 'tv-nfo':
        return <PlaceholderSettings title="电视节目 NFO" lines={[
          '将生成 tvshow.nfo、season.nfo 与 SxxExx.nfo。',
        ]} />
      case 'tv-subtitle':
        return <PlaceholderSettings title="电视节目字幕" lines={[
          '仅整理本地字幕，不自动下载。',
        ]} />
      case 'auto-rename':
        return <PlaceholderSettings title="自动重命名" lines={[
          '扫描完成后自动整理新条目的功能将在后续阶段开放。',
        ]} />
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

// 影视刮削弹窗（M2）：搜索候选 → 差异确认 → 写入
export function VideoScrapeModal({ media, onClose, onDone, onCompare }) {
  const [query, setQuery] = useState(media.title || '')
  const [result, setResult] = useState(null)
  const [diff, setDiff] = useState(null)
  const [selected, setSelected] = useState(null)
  const [fieldSel, setFieldSel] = useState({})
  const [imageSel, setImageSel] = useState({})
  const [noOverwrite, setNoOverwrite] = useState(false)
  const [wantImages, setWantImages] = useState(true)
  const [wantNfo, setWantNfo] = useState(true)
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  // Only the newest search/pick may update state; stale responses are dropped
  // so switching candidates never shows the previously selected item's detail.
  const reqRef = useRef(0)

  const doSearch = async (q) => {
    const reqId = ++reqRef.current
    setBusy(true); setMsg('')
    try {
      const res = await api.videoScrapeSearch({ media_id: media.id, query: q || '' })
      if (reqId !== reqRef.current) return
      setResult(res); setSelected(null); setDiff(null)
      if (res.is_mock) setMsg('当前未配置 TMDB API Key，正在使用离线示例数据演示流程。可在设置中填入 Key 刮削真实元数据。')
    } catch (e) { if (reqId === reqRef.current) setMsg(e.message) }
    finally { if (reqId === reqRef.current) setBusy(false) }
  }

  useEffect(() => { doSearch(media.title || '') }, [])

  const pickCandidate = async (cand) => {
    const reqId = ++reqRef.current
    setSelected(cand); setBusy(true); setMsg('')
    try {
      const d = await api.videoScrapeDetail({
        media_id: media.id, provider: result.provider, external_id: cand.external_id,
      })
      if (reqId !== reqRef.current) return
      setDiff(d)
      const init = {}; const IMG = {}
      (d.fields || []).forEach((f) => { init[f.key] = !!f.selected })
      (d.images || []).forEach((i) => { IMG[i.key] = !!i.selected })
      setFieldSel(init); setImageSel(IMG)
    } catch (e) { if (reqId === reqRef.current) setMsg(e.message) }
    finally { if (reqId === reqRef.current) setBusy(false) }
  }

  const doApply = async () => {
    if (!selected) return
    setBusy(true); setMsg('')
    try {
      // External IDs are not part of the visible diff list but must always be
      // persisted, otherwise artwork/NFO and IMDb enrichment lack their IDs.
      const selectedFields = [...Object.keys(fieldSel).filter((k) => fieldSel[k]),
        'tmdb_id', 'imdb_id', 'tmdb_collection_id', 'collection_name']
      const forceFields = noOverwrite ? [] : (diff?.fields || []).filter((f) => f.locked && fieldSel[f.key]).map((f) => f.key)
      const res = await api.videoScrapeApply({
        media_id: media.id, provider: result.provider,
        external_id: selected.external_id,
        incoming: diff.incoming || {}, detail: diff.detail || {},
        selected_fields: selectedFields, force_fields: forceFields,
        images: Object.fromEntries((diff.images || []).map((i) => [i.key, { selected: !!imageSel[i.key] }])),
        download_images: wantImages, generate_nfo: wantNfo,
        query: query || result.query, score: selected.score || 0,
      })
      setMsg(`写入成功：${res.fields_written.length} 个字段，${res.credits_written} 位演职员，${(res.nfo || []).length} 个 NFO`)
      await onDone?.()
      setTimeout(() => onClose(), 700)
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  const detail = diff?.detail || {}
  const credits = detail.credits || {}
  const cast = credits.cast || []
  const crew = credits.crew || []
  const detailPoster = detail.poster_url || selected?.poster_url || ''
  const toggleField = (key) => setFieldSel((s) => ({ ...s, [key]: !s[key] }))

  return (
    <Modal title={`搜索${media.media_type === 'tv' ? '电视节目' : '电影'} · ${media.title}`} onClose={onClose} wide className="scrape-modal">
      {busy && <p className="muted small">处理中…</p>}
      {msg && <p className="hint-text">{msg}</p>}

      <div className="tmm-source">
        <span>{(media.sample_path || media.media_key || '').replace(/^(movie|tv):/, '')}</span>
      </div>

      <div className="tmm-searchbar">
        <select value={result?.provider || 'tmdb'} disabled title="刮削器">
          <option value="tmdb">themoviedb.org</option>
        </select>
        <input className="grow" value={query} placeholder="输入片名搜索"
          onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && doSearch(query)} />
        <select disabled title="语言">
          <option>中文 (简体) (zh)</option>
        </select>
        <button className="btn" disabled={busy} onClick={() => doSearch(query)}>搜索</button>
      </div>

      <div className="tmm-main">
        <div className="tmm-results">
          <table className="tmm-table">
            <thead><tr><th className="tmm-check-col"></th><th>搜索结果</th><th>年份</th><th>数据库编号</th></tr></thead>
            <tbody>
              {(result?.candidates || []).map((c, i) => {
                const isActive = selected?.external_id === c.external_id
                return (
                  <tr key={i} className={isActive ? 'active' : ''} onClick={() => pickCandidate(c)}>
                    <td className="tmm-check-col">
                      <input type="checkbox" checked={isActive}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => pickCandidate(c)} />
                    </td>
                    <td>{c.title} <span className="tmm-score">{Math.round(c.score)}</span></td>
                    <td>{c.year || '-'}</td>
                    <td>{c.external_id}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {!result?.candidates?.length && <p className="muted small" style={{ padding: 12 }}>没有找到候选，换个关键词试试。</p>}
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
                  {detail.networks?.[0] && <span>电视网 {typeof detail.networks[0] === 'string' ? detail.networks[0] : detail.networks[0].name}</span>}
                  {detail.status && <span>状态 {detail.status}</span>}
                </div>
              )}
              <table className="tmm-table tmm-credits">
                <thead><tr><th>名称</th><th>角色</th></tr></thead>
                <tbody>
                  {cast.slice(0, 30).map((p, i) => (
                    <tr key={`c${i}`}><td>{p.name}</td><td>{p.character || '演员'}</td></tr>
                  ))}
                  {crew.filter((p) => ['Director', 'Writer', 'Screenplay', 'Creator'].includes(p.job)).slice(0, 10).map((p, i) => (
                    <tr key={`w${i}`}><td>{p.name}</td><td>{p.job}</td></tr>
                  ))}
                  {!cast.length && !crew.length && <tr><td colSpan="2" className="muted">暂无演职员信息</td></tr>}
                </tbody>
              </table>
              <div className="tmm-detail-actions">
                <button className="btn subtle small-btn" title="查看海报">海报</button>
                <button className="btn subtle small-btn" title="按播出顺序查看">显示顺序</button>
                {media.media_type === 'tv' && onCompare && (
                  <button className="btn small-btn" onClick={() => onCompare(selected.external_id)}>比较</button>
                )}
              </div>
            </>
          ) : (
            <div className="empty-detail">从左侧选择一个搜索结果查看详情</div>
          )}
        </div>
      </div>

      <div className="tmm-fields">
        <div className="diff-head">刮削以下内容</div>
        <div className="tmm-tags">
          {(diff?.fields || []).map((f) => (
            <button key={f.key} type="button"
              className={`tmm-tag${fieldSel[f.key] ? ' on' : ''}${f.locked ? ' locked' : ''}`}
              title={`${f.label}：当前 ${f.current || '（空）'} → 新值 ${f.incoming || '（空）'}${f.locked ? '（已手动锁定）' : ''}`}
              onClick={() => toggleField(f.key)}>
              {f.label}{fieldSel[f.key] ? ' ×' : ''}
            </button>
          ))}
          {(diff?.images || []).map((img) => (
            <button key={img.key} type="button" className={`tmm-tag${imageSel[img.key] ? ' on' : ''}`}
              title={`图片：${img.label}`}
              onClick={() => setImageSel((s) => ({ ...s, [img.key]: !s[img.key] }))}>
              {img.label}{imageSel[img.key] ? ' ×' : ''}
            </button>
          ))}
          {!diff && <span className="muted small">选择候选后可在此选择要写入的字段</span>}
        </div>
        <div className="tmm-options">
          <label className="muted small"><input type="checkbox" checked={noOverwrite}
            onChange={(e) => setNoOverwrite(e.target.checked)} /> 不要覆盖现有数据（保留手动修改过的字段）</label>
          <label className="muted small"><input type="checkbox" checked={wantImages}
            onChange={(e) => setWantImages(e.target.checked)} /> 下载勾选图片</label>
          <label className="muted small"><input type="checkbox" checked={wantNfo}
            onChange={(e) => setWantNfo(e.target.checked)} /> 生成 NFO</label>
        </div>
      </div>

      <div className="modal-actions">
        <button className="btn subtle" onClick={onClose}>取消</button>
        <button className="btn" disabled={busy || !selected || (!Object.values(fieldSel).some(Boolean) && !Object.values(imageSel).some(Boolean))} onClick={doApply}>确定</button>
      </div>
    </Modal>
  )
}

// tMM 电视节目："将本地文件与可用剧集列表进行比较"
export function TvCompareModal({ media, initialExternalId = '', onClose, onDone }) {
  const [data, setData] = useState(null)
  const [sortBy, setSortBy] = useState('air')  // air | file
  const [checked, setChecked] = useState({})   // local_id -> bool
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  const load = async () => {
    setBusy(true); setMsg('')
    try {
      const res = await api.tvCompare({
        media_id: media.id, provider: 'tmdb', external_id: initialExternalId || '',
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
  useEffect(() => { load() }, [])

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
      setMsg(`已更新 ${res.updated} 集`)
      await onDone?.()
      setTimeout(() => onClose(), 600)
    } catch (e) { setMsg(e.message) }
    finally { setBusy(false) }
  }

  const s = data?.stats || {}
  return (
    <Modal title="将本地文件与可用剧集列表进行比较" onClose={onClose}
      wide className="compare-modal">
      {busy && <p className="muted small">处理中…</p>}
      {msg && <p className="hint-text">{msg}</p>}
      <div className="compare-head">
        <div className="compare-summary muted small">
          本地 {s.local || 0} 集 · 在线 {s.remote || 0} 集 · 已匹配 {s.matched || 0}
          {s.local_only ? ` · 仅本地 ${s.local_only}` : ''}
          {s.remote_only ? ` · 仅在线 ${s.remote_only}` : ''}
        </div>
        <div className="compare-controls">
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
            {rows.map((r) => (
              <tr key={`${r.season}-${r.episode}`}
                className={`${!r.local_id ? 'remote-only' : ''}${r.local_only ? 'local-only' : ''}`}>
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
  )
}
