async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase()
  // 只读请求在网络抖动或连接被复用时可能偶发 Failed to fetch，自动重试；
  // 写操作不重试，避免重复执行。
  const maxAttempts = method === 'GET' ? 3 : 1
  let lastError
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      const response = await fetch(path, {
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        ...options,
        body: options.body ? JSON.stringify(options.body) : undefined,
      })
      if (!response.ok) {
        let message = `请求失败 ${response.status}`
        try {
          const data = await response.json()
          message = data.detail || message
        } catch (_) {}
        throw new Error(message)
      }
      return await response.json()
    } catch (e) {
      lastError = e
      const isNetworkError = e instanceof TypeError
      if (!isNetworkError || attempt === maxAttempts) break
      await new Promise((resolve) => setTimeout(resolve, 250 * attempt))
    }
  }
  throw lastError
}

export const api = {
  pickFolder: (title) => request('/api/dialog/folder', { method: 'POST', body: { title: title || '选择音乐目录' } }),
  sources: () => request('/api/sources'),
  roots: () => request('/api/roots'),
  addRoot: (body) => request('/api/roots', { method: 'POST', body }),
  repairRoot: (id) => request(`/api/roots/${id}/repair`, { method: 'POST', body: {} }),
  deleteRoot: (id, purge) => request(`/api/roots/${id}?purge=${purge ? 1 : 0}`, { method: 'DELETE' }),
  addSource: (body) => request('/api/sources', { method: 'POST', body }),
  probeCloud: (path) => request('/api/sources/probe-cloud?' + new URLSearchParams({ path }), { method: 'POST' }),
  setSourceCloud: (id, isCloud) => request(`/api/sources/${id}/cloud`, { method: 'PATCH', body: { is_cloud: isCloud } }),
  deleteSource: (id) => request(`/api/sources/${id}`, { method: 'DELETE' }),
  scan: (sourceId) => request('/api/scan', { method: 'POST', body: { source_id: sourceId } }),
  task: (id) => request(`/api/tasks/${id}`),
  recentTasks: (limit = 100) => request(`/api/tasks?limit=${limit}`),
  cancelTask: (id) => request(`/api/tasks/${id}/cancel`, { method: 'POST' }),
  tracks: (params) => request('/api/tracks?' + new URLSearchParams(params)),
  track: (id) => request(`/api/tracks/${id}`),
  filters: () => request('/api/filters'),
  updateTrack: (id, body) => request(`/api/tracks/${id}`, { method: 'PATCH', body }),
  batchUpdate: (body) => request('/api/tracks/batch-update', { method: 'POST', body }),
  deleteTracks: (body) => request('/api/tracks/delete', { method: 'POST', body }),
  duplicates: (mode) => request(`/api/duplicates?mode=${mode}`),
  scrapers: () => request('/api/scrapers'),
  scrapeSearch: (body) => request('/api/scrape/search', { method: 'POST', body }),
  scrapeDetail: (body) => request('/api/scrape/detail', { method: 'POST', body }),
  scrapeApply: (body) => request('/api/scrape/apply', { method: 'POST', body }),
  scrapeApplyBatch: (body) => request('/api/scrape/apply-batch', { method: 'POST', body }),
  batchScrape: (body) => request('/api/scrape/batch', { method: 'POST', body }),
  autoScrape: (body) => request('/api/scrape/auto', { method: 'POST', body }),
  artistArtwork: (body) => request('/api/artists/artwork', { method: 'POST', body }),
  markScraped: (body) => request('/api/tracks/mark-scraped', { method: 'POST', body }),
  saveNeteaseCookie: (cookie) => request('/api/scrapers/netease/cookie', { method: 'PUT', body: { cookie } }),
  clearNeteaseCookie: () => request('/api/scrapers/netease/cookie', { method: 'DELETE' }),
  organizePreview: (body) => request('/api/organize/preview', { method: 'POST', body }),
  organizeExecute: (body) => request('/api/organize/execute', { method: 'POST', body }),
  findEmptyDirs: (body) => request('/api/organize/empty-dirs', { method: 'POST', body }),
  cleanEmptyDirs: (body) => request('/api/organize/clean-empty', { method: 'POST', body }),
  operations: () => request('/api/operations'),
  technicalCoverage: () => request('/api/video/technical/coverage'),
  technicalBackfill: (limit = 0) => request(`/api/video/technical/backfill?limit=${limit}`, { method: 'POST' }),
  rollback: (id) => request(`/api/operations/${id}/rollback`, { method: 'POST' }),
  playlists: () => request('/api/playlists'),
  createPlaylist: (body) => request('/api/playlists', { method: 'POST', body }),
  getPlaylist: (id) => request(`/api/playlists/${id}`),
  renamePlaylist: (id, name) => request(`/api/playlists/${id}`, { method: 'PUT', body: { name } }),
  deletePlaylist: (id) => request(`/api/playlists/${id}`, { method: 'DELETE' }),
  setPlaylistTracks: (id, trackIds) => request(`/api/playlists/${id}/tracks`, { method: 'PUT', body: { track_ids: trackIds } }),
  addPlaylistTracks: (id, trackIds) => request(`/api/playlists/${id}/tracks`, { method: 'POST', body: { track_ids: trackIds } }),
  removePlaylistTrack: (id, trackId) => request(`/api/playlists/${id}/tracks/${trackId}`, { method: 'DELETE' }),
  syncPlaylist: (id) => request(`/api/playlists/${id}/sync`, { method: 'POST' }),
  embyTest: () => request('/api/emby/test', { method: 'POST' }),
  embyRefresh: () => request('/api/emby/refresh', { method: 'POST' }),
  embyRefreshItem: (id) => request(`/api/emby/refresh-item?media_id=${id}`, { method: 'POST' }),
  streamUrl: (id) => `/api/tracks/${id}/stream`,
  settings: () => request('/api/settings'),
  saveSettings: (settings) => request('/api/settings', { method: 'PUT', body: { settings } }),
  stats: () => request('/api/stats'),
  libraryHealth: (mediaType) => request('/api/library/health?media_type=' + mediaType),
  mediaList: (mediaType, params) => request(
    `/api/${mediaType === 'movie' ? 'movies' : 'tv/shows'}?` + new URLSearchParams(params)
  ),
  mediaFranchises: (params = {}) => request('/api/media/franchises?' + new URLSearchParams(params)),
  mediaKind: (id, kind) => request(`/api/media/${id}/kind`, { method: 'POST', body: { kind } }),
  mediaDetail: (id) => request(`/api/media/${id}`),
  mediaTechnical: (id) => request(`/api/media/${id}/technical`),
  mediaTrailers: (id) => request(`/api/media/${id}/trailers`),
  mediaThemes: (id) => request(`/api/media/${id}/themes`),
  scrapeMediaThemes: (id, body) => request(`/api/media/${id}/themes/scrape`, { method: 'POST', body }),
  downloadThemeAudio: (id, body) => request(`/api/media/${id}/themes/audio`, { method: 'POST', body }),
  batchThemeAudio: (body) => request('/api/themes/audio', { method: 'POST', body }),
  themeAudioUrl: (mediaId, themeId) => `/api/media/${mediaId}/theme-audio/${themeId}`,
  mediaFilters: (mediaType) => request(`/api/media/filters?media_type=${mediaType}`),
  tvSeasons: (showId) => request(`/api/tv/shows/${showId}/seasons`),
  tvSeason: (seasonId) => request(`/api/tv/seasons/${seasonId}`),
  tvEpisode: (episodeId) => request(`/api/tv/episodes/${episodeId}`),
  tvEpisodes: (seasonId) => request(`/api/tv/seasons/${seasonId}/episodes`),
  tvTree: (showId) => request(`/api/tv/shows/${showId}/tree`),
  tvRegroup: (sourceId) => request('/api/tv/regroup', { method: 'POST', body: { source_id: sourceId || null } }),
  // ---- 影视刮削（M2）----
  videoScrapeSearch: (body, options = {}) => request('/api/scrape/video/search', { ...options, method: 'POST', body }),
  videoScrapeDetail: (body) => request('/api/scrape/video/detail', { method: 'POST', body }),
  videoScrapeApply: (body) => request('/api/scrape/video/apply', { method: 'POST', body }),
  videoProviders: () => request('/api/video/providers/config'),
  tvCompare: (body) => request('/api/scrape/tv/compare', { method: 'POST', body }),
  tvCompareApply: (body) => request('/api/scrape/tv/compare/apply', { method: 'POST', body }),
  episodeMapping: (id, externalId = '') => request(`/api/media/${id}/episode-mapping?external_id=${encodeURIComponent(externalId)}`),
  episodeMappingSave: (id, items) => request(`/api/media/${id}/episode-mapping`, { method: 'POST', body: { items } }),
  videoAutoScrape: (body) => request('/api/scrape/video/auto', { method: 'POST', body }),
  episodeAudit: () => request('/api/video/episode-audit'),
  runEpisodeAudit: () => request('/api/video/episode-audit', { method: 'POST' }),
  videoEdit: (id, updates) => request(`/api/media/${id}`, { method: 'PUT', body: { updates } }),
  videoBatchEdit: (ids, updates) => request('/api/media/batch-edit', { method: 'POST', body: { ids, updates } }),
  videoNaming: (id) => request(`/api/media/${id}/naming`),
  videoNamingBatch: (mediaType) => request(`/api/naming/batch?media_type=${encodeURIComponent(mediaType || '')}`),
  videoNamingApply: (id, paths) => request(`/api/media/${id}/naming/apply`, { method: 'POST', body: { paths: paths || [] } }),
  videoNamingOrganize: (id) => request(`/api/media/${id}/naming/organize`, { method: 'POST' }),
  mediaRefresh: (id) => request(`/api/media/${id}/refresh`, { method: 'POST' }),
  mediaRefreshBatch: (ids) => request('/api/media/refresh-batch', { method: 'POST', body: { ids } }),
  mediaOpenFolder: (id) => request(`/api/media/${id}/open-folder`, { method: 'POST' }),
  mediaOpenFileFolder: (id) => request(`/api/media/${id}/open-file-folder`, { method: 'POST' }),
  openPath: (path) => request('/api/media/open-path', { method: 'POST', body: { path } }),
  mediaArtworkFill: (id, kind) => request(`/api/media/${id}/artwork/fill`, { method: 'POST', body: { kind } }),
  mediaDeleteFiles: (id, confirm, force = false) => request(`/api/media/${id}/delete-files`, { method: 'POST', body: { confirm, force } }),
  mediaLock: (id, locked, force = false) => request(`/api/media/${id}/lock`, { method: 'PUT', body: { locked, force } }),
  refreshLocks: (body = {}) => request('/api/maintenance/locks/refresh', { method: 'POST', body }),
  videoSettings: () => request('/api/video/providers/config'),
  videoDuplicates: (mediaType) => request(
    '/api/duplicates/video?' + new URLSearchParams(mediaType ? { media_type: mediaType } : {})
  ),
  deleteVideoDuplicates: (selections) => request('/api/duplicates/video/delete', {
    method: 'POST', body: { selections },
  }),
  // ---- 下载目录整理器（Ingest）----
  ingestItems: () => request('/api/ingest/items'),
  ingestConfig: () => request('/api/ingest/config'),
  ingestSaveConfig: (body) => request('/api/ingest/config', { method: 'POST', body }),
  ingestScan: () => request('/api/ingest/scan', { method: 'POST', body: {} }),
  ingestIdentify: (ids) => request('/api/ingest/identify', { method: 'POST', body: { ids: ids || [] } }),
  ingestBatchScrape: (ids) => request('/api/ingest/batch-scrape', { method: 'POST', body: { ids: ids || [] } }),
  ingestApply: (ids) => request('/api/ingest/apply', { method: 'POST', body: { ids: ids || [] } }),
  ingestUpdateItem: (id, body) => request(`/api/ingest/items/${id}`, { method: 'POST', body }),
  ingestScrapeEntry: (id) => request(`/api/ingest/items/${id}/scrape-entry`, { method: 'POST', body: {} }),
  ingestSkip: (ids) => request('/api/ingest/skip', { method: 'POST', body: { ids } }),
  ingestDeleteItem: (id) => request(`/api/ingest/items/${id}`, { method: 'DELETE' }),
  ingestSetKind: (id, kind) => request(`/api/ingest/items/${id}/kind`, { method: 'POST', body: { kind } }),
  ingestReclassify: (body = {}) => request('/api/ingest/reclassify', { method: 'POST', body }),
  ingestAutoOrganize: (body = {}) => request('/api/ingest/auto-organize', { method: 'POST', body }),
  // 整理 v2：探测 / 认片 / 计划 / 预览 / 执行
  ingestV2Inspect: (id) => request(`/api/ingest/v2/${id}/inspect`),
  ingestV2Collection: (id) => request(`/api/ingest/v2/collection/${id}`),
  ingestV2SeasonEpisodes: (tmdbId) => request(`/api/ingest/v2/season-episodes?tmdb_id=${encodeURIComponent(tmdbId || '')}`),
  ingestV2Search: (body) => request('/api/ingest/v2/search', { method: 'POST', body }),
  ingestV2Plan: (id, body) => request(`/api/ingest/v2/${id}/plan`, { method: 'POST', body }),
  ingestV2Preview: (id, body) => request(`/api/ingest/v2/${id}/preview`, { method: 'POST', body }),
  ingestV2Apply: (id, body) => request(`/api/ingest/v2/${id}/apply`, { method: 'POST', body }),
  ingestV2ApplyTask: (id, body) => request(`/api/ingest/v2/${id}/apply-task`, { method: 'POST', body }),
  ingestV2CollectionApply: (id, body) => request(`/api/ingest/v2/collection/${id}/apply`, { method: 'POST', body }),
  ingestV2CollectionApplyTask: (id, body) => request(`/api/ingest/v2/collection/${id}/apply-task`, { method: 'POST', body }),
}

// 影视重复删除的确认偏好与音乐删除分开，避免音乐端勾选后影视删除被跳过确认
const VIDEO_DUP_CONFIRM_KEY = 'emmm_video_dup_skip_confirm'
export const videoDupConfirm = {
  shouldSkip: () => {
    try { return localStorage.getItem(VIDEO_DUP_CONFIRM_KEY) === '1' } catch (_) { return false }
  },
  setSkip: (skip) => {
    try {
      if (skip) localStorage.setItem(VIDEO_DUP_CONFIRM_KEY, '1')
      else localStorage.removeItem(VIDEO_DUP_CONFIRM_KEY)
    } catch (_) {}
  },
}

// 删除确认偏好：仅保存在本机浏览器，勾选「下次不再提醒」后跳过确认弹窗
const DELETE_CONFIRM_KEY = 'emmm_delete_skip_confirm'
export const deleteConfirm = {
  shouldSkip: () => {
    try { return localStorage.getItem(DELETE_CONFIRM_KEY) === '1' } catch (_) { return false }
  },
  setSkip: (skip) => {
    try {
      if (skip) localStorage.setItem(DELETE_CONFIRM_KEY, '1')
      else localStorage.removeItem(DELETE_CONFIRM_KEY)
    } catch (_) {}
  },
}
