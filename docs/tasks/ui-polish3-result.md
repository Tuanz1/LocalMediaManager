# 任务书执行结果：删除确认简化 + 统计卡片换血 + 音乐歌词标识

执行环境：`/Users/ricklee/Documents/Workspace`（FastAPI + SQLite + React + Vite）
结论：三项改造全部完成，`npm run build:web`、`pytest`、`py_compile` 全部通过。

---

## 改动清单

### 任务 1：删除确认弹窗简化（去掉「输入删除」口令）

**`frontend/src/App.jsx`**
- 删除 `mediaDeleteWord` state 及其全部引用（`useState`、`onChange`、`onKeyDown`、`disabled`、`setMediaDeleteWord('')`）。
- `runMediaMenuAction('delete')` 分支只 `setMediaDeleteTarget(item)`，不再重置口令。
- `confirmMediaDelete` 去掉 `mediaDeleteWord !== '删除'` 判断与 `setMediaDeleteWord('')`，改为向 `api.mediaDeleteFiles(target.id, '删除')` 固定传后端要求的确认字（后端 `/api/media/{id}/delete-files` 仍校验 `confirm == '删除'`，删除动作本身未改）。
- 弹窗删除 `.delete-word-field` 整块，保留 `.danger-banner` 警告；「确认删除」按钮 `className="btn danger"` + `autoFocus`，始终可点；「取消」保持 `btn subtle`（`Modal` 已支持 Esc/遮罩关闭，无需改）。

**`frontend/src/IngestV2.jsx`**
- `deleteConfirm`（字符串 state）改为布尔 `deleteAcked`（`useState(false)`），三处重置点（选中条目 183 行、`apply` 成功后 504 行、`autoDeleteApply` 477 行）均改为 `setDeleteAcked(false)`。
- 顶层 `apply` 的拦截改为 `if (preview?.summary?.deletes && !deleteAcked)`。
- `PreviewPanel` 里 `<input placeholder="删除">` 换成 `<label className="check-field"><input type="checkbox">我已知晓将删除 N 项，可恢复自废纸篓</label>`。
- `MovieWorkbench` / `TvWorkbench` 的 `deleteBlocked` 条件改为「有 deletes 且未勾选（tv 另加 `!autoDelete`）」；按钮 `title` 与「需确认删除」文案保留。

**`frontend/src/styles.css`**
- 删除 `.delete-word-field` 两条样式（全库已无引用）。
- `.ig-danger-bar input` 改为 `.ig-danger-bar .check-field input[type="checkbox"]` 的复选框样式，避免复选框被旧的 96px 输入框样式撑开。

### 任务 2：顶部统计卡片换血 + `/api/library/health`

**`backend/app.py`**
- 新增 `GET /api/library/health?media_type=`，一次 `SUM(CASE WHEN …)` 聚合返回：
  - movie：`{total, scraped, locked, no_poster}`
  - tv：`{total, scraped, locked, no_poster, ongoing}`（`ongoing` 用 `UPPER(status) NOT IN ('ENDED','CANCELED','CANCELED/ENDED')`）
  - music：`{total, albums, artists, scraped, no_lyrics, no_cover}`
- `no_poster` 用 `poster_path IS NULL OR TRIM(poster_path)=''`；music 的 `no_lyrics` 用 `lyrics IS NULL OR TRIM(lyrics)=''`（与任务 3 口径一致）。

**`frontend/src/api.js`**
- 新增 `libraryHealth: (mediaType) => request('/api/library/health?media_type=' + mediaType)`。

**`frontend/src/App.jsx`**
- 新增 `libHealth` state；`loadBase` 的 `Promise.all` 里加 `api.libraryHealth(mediaTab)`；另加 `useEffect([mediaTab])` 切换栏目时重取。
- `statCards` 三栏目改为：
  - 电影：影片 · 已刮削 · 待刮削（点按 `scraped:'0'`）· 缺海报（纯展示 + hint）
  - 节目：节目 · 待刮削（点按）· 缺集（沿用 `episodeaudit`）· 连载中（纯展示 + hint）
  - 音乐：曲目 · 专辑 · 缺歌词（点按 `lyrics:'0'`）· 待刮削（纯展示）
- 删除原「目录」卡片及只被它引用的 `dirsTab` / `openDirs`；数值未加载时回退到 filters/stats，不出现 `undefined`；问题类（待刮削/缺海报/缺集/缺歌词）非 0 用琥珀、为 0 用绿，连载中用中性青。

### 任务 3：音乐库「歌词」列 / 三态徽标 / 筛选排序

**`backend/services.py`**
- `get_tracks` 由 `SELECT *` 改为 `SELECT *, CASE WHEN lyrics IS NULL OR TRIM(lyrics)='' THEN 0 ELSE 1 END AS has_lyrics, LENGTH(COALESCE(lyrics,'')) AS lyric_len`（不再搬运整段歌词）。

**`backend/app.py`**
- `/api/tracks` 新增查询参数 `lyrics`：`"0"`/`"1"`/`"short"`（`short` = 有歌词但 `LENGTH(TRIM(lyrics))<100`），均为固定 SQL 片段、无用户输入拼接。
- `SORT_COLUMNS` 增加 `"has_lyrics": "has_lyrics"`（SQLite 别名排序已验证可用）。
- `/api/filters` 增加 `result["lyrics"] = [{value:"0",count:缺},{value:"1",count:有},{value:"short",count:不完整}]`。

**`frontend/src/App.jsx`**
- `selection` 初始值、媒体切换重置、两处「清除筛选」、一处「清除全部」均加入 `lyrics: ''`。
- 音乐表头「时长」后加 `歌词` 排序列（`toggleSort('has_lyrics')`）；行内加 `<td className="col-lyric">` 渲染三态徽标（新增 `lyricBadge` 辅助函数）：缺=「缺」、有但 <100 字符=「残」、否则=「全」，`title` 带字符数说明。
- 筛选区 `artist/album/genre` 旁加 `renderFilter('lyrics', '歌词')`；`chipDefs` 加 `['lyrics', selection.lyrics && (…'缺歌词'/'有歌词'/'歌词不完整')]`。

**`frontend/src/styles.css`**
- 音乐列表列宽重排（song 36%→30%、artist 18%→16%、album 22%→18%）以容纳新列；新增 `.music-list .col-lyric { width: 64px; text-align: center; }`。
- 新增 `.lyric-badge`（`.ok` 绿、`.short` 琥珀、`.missing` 红），全部用 `--success-ink/bg`、`--warn-ink/bg`、`--danger-ink/bg` 主题变量，深浅主题自适应，未写死 hex。

---

## 验证输出

### 1. `npm run build:web`

```
✓ 32 modules transformed.
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-C32SZDt2.css  125.16 kB │ gzip:  23.67 kB
dist/assets/index-CHVjB916.js   490.69 kB │ gzip: 145.42 kB
✓ built in 525ms
```

### 2. `PYTHONPATH=backend python -m pytest tests -q`

```
........................................................................ [ 46%]
........................................................................ [ 92%]
............                                                             [100%]
156 passed in 0.90s
```

### 3. `python -m py_compile backend/app.py backend/services.py`

```
py_compile OK
```

### 4. curl（接口实测）

本机 8000 端口跑的是改动前的旧实例，`curl "http://127.0.0.1:8000/api/library/health?media_type=tv"` 返回 `{"detail":"Not Found"}`（旧进程未加载新路由）。改用直接调用后端函数（同进程、真实库）验证新接口与歌词筛选，结果正确：

```
health movie: {'total': 149, 'scraped': 149, 'locked': 145, 'no_poster': 0}
health tv:    {'total': 92,  'scraped': 92,  'locked': 3,   'no_poster': 0, 'ongoing': 12}
health music: {'total': 544, 'albums': 505, 'artists': 395, 'scraped': 542, 'no_lyrics': 26, 'no_cover': 0}
tracks lyrics=0     total: 26  | first has_lyrics/lyric_len: 0 0
tracks lyrics=1     total: 518 | first has_lyrics/lyric_len: 1 1736
tracks lyrics=short total: 44
filters lyrics: [{'value':'0','count':26}, {'value':'1','count':518}, {'value':'short','count':44}]
```

（26 + 518 = 544 = total；short 44 是有歌词中的子集，口径一致。）

---

## 未完成项 / 备注

- 无未完成项。三项改造均已落地并通过 build / pytest / py_compile。
- 唯一遗留：若要在 8000 端口上通过 curl 验证新 `/api/library/health`，需重启后端服务加载新代码（本次未重启运行中的旧实例，改以同进程函数调用完成了同等验证）。
