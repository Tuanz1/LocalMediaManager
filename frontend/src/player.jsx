import React, { useEffect, useRef, useState } from 'react'
import { api } from './api'
import { Modal } from './components'

function fmtTime(sec) {
  if (!isFinite(sec) || sec < 0) return '0:00'
  const m = Math.floor(sec / 60)
  const s = Math.floor(sec % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

/** Bottom playback bar. Queue is an array of track dicts; onQueueChange lets parent update it. */
export function Player({ queue, index, onIndexChange, onQueueChange }) {
  const audioRef = useRef(null)
  const [playing, setPlaying] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [duration, setDuration] = useState(0)
  const [volume, setVolume] = useState(0.8)
  const [mode, setMode] = useState('order') // order | loop | shuffle
  const [error, setError] = useState('')

  const track = queue[index]

  useEffect(() => {
    const audio = audioRef.current
    if (!audio || !track) return
    audio.src = api.streamUrl(track.id)
    audio.load()
    setCurrentTime(0)
    setError('')
    if (playing) audio.play().catch((e) => setError(e.message))
  }, [track?.id])

  useEffect(() => {
    if (audioRef.current) audioRef.current.volume = volume
  }, [volume])

  const play = () => {
    const audio = audioRef.current
    if (!audio || !track) return
    audio.play().then(() => setPlaying(true)).catch((e) => setError(e.message))
  }
  const pause = () => {
    audioRef.current?.pause()
    setPlaying(false)
  }
  const next = (auto = false) => {
    if (!queue.length) return
    if (mode === 'shuffle' && queue.length > 1) {
      let n = index
      while (n === index) n = Math.floor(Math.random() * queue.length)
      onIndexChange(n)
    } else if (index < queue.length - 1) {
      onIndexChange(index + 1)
    } else if (mode === 'loop' || auto) {
      onIndexChange(0)
    } else {
      setPlaying(false)
    }
  }
  const prev = () => {
    if (index > 0) onIndexChange(index - 1)
    else if (audioRef.current) audioRef.current.currentTime = 0
  }
  const seek = (value) => {
    const audio = audioRef.current
    if (audio && duration) {
      audio.currentTime = value
      setCurrentTime(value)
    }
  }
  const cycleMode = () => setMode((m) => m === 'order' ? 'loop' : m === 'loop' ? 'shuffle' : 'order')

  if (!track) return null

  return (
    <div className="player-bar">
      <audio
        ref={audioRef}
        onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
        onLoadedMetadata={(e) => setDuration(e.currentTarget.duration || 0)}
        onEnded={() => next(true)}
        onError={() => setError('无法播放该音频文件，格式可能不受浏览器支持')}
      />
      <div className="player-track">
        <div className="player-title">{track.title || '未命名'}</div>
        <div className="player-artist muted small">{track.artist || ''}</div>
      </div>
      <div className="player-controls">
        <button className="icon-btn" onClick={prev} title="上一首">⏮</button>
        <button className="icon-btn play-btn" onClick={playing ? pause : play} title={playing ? '暂停' : '播放'}>{playing ? '⏸' : '▶'}</button>
        <button className="icon-btn" onClick={() => next(false)} title="下一首">⏭</button>
        <button className="icon-btn mode-btn" onClick={cycleMode} title={`播放模式：${ { order: '顺序', loop: '循环', shuffle: '随机' }[mode] }`}>
          {{ order: '⇥', loop: '↻', shuffle: '⤨' }[mode]}
        </button>
      </div>
      <div className="player-progress">
        <span className="small">{fmtTime(currentTime)}</span>
        <input type="range" min="0" max={duration || 0} step="0.1" value={currentTime} onChange={(e) => seek(Number(e.target.value))} />
        <span className="small">{fmtTime(duration)}</span>
      </div>
      <div className="player-extra">
        <span className="small muted">音量</span>
        <input type="range" min="0" max="1" step="0.05" value={volume} onChange={(e) => setVolume(Number(e.target.value))} />
        <span className="small muted">{index + 1}/{queue.length}</span>
        <button className="icon-btn" title="从队列移除" onClick={() => {
          const nq = queue.filter((_, i) => i !== index)
          onQueueChange(nq, Math.min(index, nq.length - 1))
        }}>✕</button>
      </div>
      {error && <div className="player-error" onClick={() => setError('')}>{error}</div>}
    </div>
  )
}

/** Playlist management modal: create/rename/delete, edit tracks, sync to Emby. */
export function PlaylistModal({ selectedIds, allTracks, onClose, onPlay, onStarted }) {
  const [items, setItems] = useState([])
  const [current, setCurrent] = useState(null)
  const [newName, setNewName] = useState('')
  const [error, setError] = useState('')
  const [info, setInfo] = useState('')

  const load = async () => {
    try {
      const list = await api.playlists()
      setItems(list)
      if (!current && list.length) setCurrent(list[0].id)
    } catch (e) { setError(e.message) }
  }
  useEffect(() => { load() }, [])

  const detail = current ? items.find((p) => p.id === current) : null
  const [tracks, setTracks] = useState([])
  useEffect(() => {
    if (!current) { setTracks([]); return }
    api.getPlaylist(current).then((p) => setTracks(p.tracks || [])).catch((e) => setError(e.message))
  }, [current, items])

  const create = async () => {
    if (!newName.trim()) return
    try {
      const p = await api.createPlaylist({ name: newName, track_ids: selectedIds })
      setNewName(''); await load(); setCurrent(p.id)
    } catch (e) { setError(e.message) }
  }
  const addSelected = async () => {
    if (!current || !selectedIds.length) { setError('请先勾选曲目'); return }
    try { await api.addPlaylistTracks(current, selectedIds); await load() }
    catch (e) { setError(e.message) }
  }
  const removeTrack = async (tid) => {
    try { await api.removePlaylistTrack(current, tid); await load() }
    catch (e) { setError(e.message) }
  }
  const rename = async () => {
    if (!detail) return
    const name = window.prompt('歌单名称', detail.name)
    if (!name) return
    try { await api.renamePlaylist(current, name); await load() }
    catch (e) { setError(e.message) }
  }
  const remove = async () => {
    if (!detail || !window.confirm(`删除歌单「${detail.name}」？不会删除音乐文件。`)) return
    try { await api.deletePlaylist(current); setCurrent(null); await load() }
    catch (e) { setError(e.message) }
  }
  const sync = async () => {
    if (!current) return
    setError(''); setInfo('正在同步到 Emby…')
    try {
      const r = await api.syncPlaylist(current)
      setInfo(`已同步 ${r.synced} 首${r.missing?.length ? `，${r.missing.length} 首未在 Emby 媒体库匹配到` : ''}`)
      await load()
    } catch (e) { setError(e.message); setInfo('') }
  }

  return (
    <Modal title="歌单管理" onClose={onClose} wide>
        {error && <p className="error">{error}</p>}
        {info && <p className="saved-hint">{info}</p>}
        <div className="pl-layout">
          <div className="pl-sidebar">
            <div className="pl-create">
              <input placeholder="新歌单名称" value={newName} onChange={(e) => setNewName(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && create()} />
              <button className="btn small-btn" onClick={create}>新建</button>
            </div>
            <div className="pl-list">
              {items.map((p) => (
                <button key={p.id} className={`pl-item ${p.id === current ? 'active' : ''}`} onClick={() => setCurrent(p.id)}>
                  <span>{p.name}</span><span className="muted small">{p.track_count} 首</span>
                </button>
              ))}
              {!items.length && <p className="muted small">还没有歌单，先新建一个。</p>}
            </div>
          </div>
          <div className="pl-main">
            {detail ? (
              <>
                <div className="pl-toolbar">
                  <div><strong>{detail.name}</strong><span className="muted small"> · {tracks.length} 首</span></div>
                  <div className="row">
                    <button className="btn subtle small-btn" onClick={addSelected} disabled={!selectedIds.length}>加入勾选的 {selectedIds.length} 首</button>
                    <button className="btn subtle small-btn" onClick={() => onPlay(tracks)} disabled={!tracks.length}>播放全部</button>
                    <button className="btn subtle small-btn" onClick={rename}>重命名</button>
                    <button className="btn small-btn" onClick={sync} disabled={!tracks.length}>同步到 Emby</button>
                    <button className="btn subtle small-btn" onClick={remove}>删除歌单</button>
                  </div>
                </div>
                {detail.last_sync_at && <p className="muted small">上次同步：{detail.last_sync_at}</p>}
                <div className="pl-tracks">
                  {tracks.map((t, i) => (
                    <div key={t.id} className="pl-track" onDoubleClick={() => onPlay(tracks, i)}>
                      <span className="muted small pl-idx">{i + 1}</span>
                      <span className="pl-track-main">{t.title}<small className="muted">{t.artist}</small></span>
                      <button className="icon-btn" title="从此首播放" onClick={() => onPlay(tracks, i)}>▶</button>
                      <button className="icon-btn" title="移除" onClick={() => removeTrack(t.id)}>✕</button>
                    </div>
                  ))}
                  {!tracks.length && <p className="muted">歌单为空。勾选曲目后点「加入勾选的曲目」，或在列表里双击播放。</p>}
                </div>
              </>
            ) : <p className="muted">选择或新建一个歌单。</p>}
          </div>
        </div>
    </Modal>
  )
}
