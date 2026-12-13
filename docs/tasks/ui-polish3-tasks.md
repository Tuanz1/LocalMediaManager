# 任务书：删除确认简化 + 统计卡片换血 + 音乐歌词标识

执行环境：`/Users/ricklee/Documents/Workspace`（FastAPI + SQLite + React + Vite）
交付要求：三项全部完成；改完必须跑 `npm run build:web`、`PYTHONPATH=backend python -m pytest tests -q`、`python -m py_compile`（涉及的后端文件），并把结果摘要写入 `docs/tasks/ui-polish3-result.md`。

---

## 任务 1：删除节目/电影时的确认弹窗简化（去掉「输入删除」口令）

现状：`frontend/src/App.jsx:2062-2079` 的媒体删除弹窗要求在输入框里手打「删除」二字才能点确认按钮，交互重且没必要。

要求：

1. 删除 `mediaDeleteWord` 这个 state 以及它的所有引用（`useState`、`onChange`、`onKeyDown`、`disabled={mediaDeleteWord !== '删除'}`）。
2. 弹窗保留 `.danger-banner` 警告块（说明「目录/索引文件会移入系统废纸篓，数据库条目同步删除，废纸篓可恢复」），去掉 `.delete-word-field` 整块。
3. 「确认删除」按钮**始终可点**，`className="btn danger"`，加 `autoFocus`；点它或按 Enter 都执行 `confirmMediaDelete`。
4. 「取消」按钮保持 `btn subtle`；若 `Modal` 组件已支持 Esc 关闭则不用动，否则点击遮罩/Esc 关闭沿用现有行为。
5. 删除动作本身的逻辑（`confirmMediaDelete`、`runMediaMenuAction('delete')`、`deleteConfirm.shouldSkip()`）**不要改**，本次只改确认交互。
6. 若 `.delete-word-field` 样式在全库不再被引用，则从 `frontend/src/styles.css` 一并删除；若其它地方仍在用（先 grep 确认）则保留。

补充（同源问题，一并处理）：`frontend/src/IngestV2.jsx` 的「下载整理执行前确认删除」也是同一套输入口令逻辑（`deleteConfirm !== '删除'`，见 122、495、794、888、1135 行附近）。把文本输入换成**一个复选框**「我已知晓将删除 N 项，可恢复自废纸篓」：
- `deleteConfirm` 改为布尔 `deleteAcked`（或保留字段名但改语义，二者取清晰者）；
- `deleteBlocked` 条件改为「有 deletes 且未勾选且未开 autoDelete」；
- `PreviewPanel` 里把 `<input placeholder="删除">` 换成 `<label class="check-field"><input type="checkbox">…</label>`；
- 相关按钮文案 `需确认删除` 保留。

验收：右键「删除选定节目」→ 弹窗只有一个警告 + 两个按钮，点确认即删；仓库内 `mediaDeleteWord`、`placeholder="删除"` 无残留。

---

## 任务 2：顶部 4 张统计卡片换成更有信息量的指标

现状：`frontend/src/App.jsx:1226-1243` 的 `statCards`。当前 4 张是「节目/待刮削/缺集/目录」，其中「目录」与左侧栏重复，「节目」总数意义也不大。

### 2.1 后端新增聚合接口

在 `backend/app.py` 新增：

```python
@app.get("/api/library/health")
def library_health(media_type: str = "movie"):
```
返回（缺的维度给 0，不要报错）：

- `media_type=movie`：`{"total", "scraped", "locked", "no_poster"}`
- `media_type=tv`：`{"total", "scraped", "locked", "no_poster", "ongoing"}`
  - `ongoing` = `status` 非空且不在 `('Ended','Canceled','Canceled/Ended')` 的节目数（大小写不敏感，用 `UPPER()` 比较）
- `media_type=music`：`{"total", "albums", "artists", "scraped", "no_lyrics", "no_cover"}`（来自 `tracks` 表）

一次 SQL 用 `SUM(CASE WHEN … THEN 1 ELSE 0 END)` 出全部字段，别发多次查询。

### 2.2 前端换卡片

`frontend/src/App.jsx` 里新增 `libHealth` state，在已有的并行加载处（`api.stats()` / `api.ingestConfig()` 那批 `Promise.all` 附近，约 405-415 行）加上 `api.libraryHealth(mediaTab)`，切栏目时重新取；`frontend/src/api.js` 加 `libraryHealth: (mediaType) => request('/api/library/health?media_type=' + mediaType)`。

卡片改成（图标沿用现有 `Icon` 名称，颜色语义保持：正常绿、需要注意琥珀、中性紫/青）：

- 电影：`影片`(total) · `已刮削`(scraped) · `待刮削`(scrapedTodo) · `缺海报`(no_poster)
- 节目：`节目`(total) · `待刮削`(scrapedTodo) · `缺集`(missingShowCount) · `连载中`(ongoing)
- 音乐：`曲目`(total) · `专辑`(albums) · `缺歌词`(no_lyrics) · `待刮削`(musicTodo)

可点击性（有现成落地入口的才加 `onClick`，没有的留纯展示 + `hint`）：
- 电影/节目 `待刮削` → `setSelection(s => ({ ...s, scraped: '0' }))`
- 节目 `缺集` → 沿用现有 `setModal('episodeaudit')`
- 电影 `缺海报` → 纯展示，`hint="缺少 poster 的条目数"`
- 节目 `连载中` → 纯展示，`hint="未完结节目不会被自动加锁"`
- 音乐 `缺歌词` → `setSelection(s => ({ ...s, lyrics: '0' }))`（依赖任务 3 的筛选参数）

数值为 0 时颜色用绿，非 0 且属于「问题类」（待刮削/缺海报/缺集/缺歌词）用琥珀。删掉原来的「目录」卡片。

验收：三个栏目顶部都是 4 张有意义的卡；点「待刮削」列表即时变空/只剩未刮削；切栏目数字跟着变，不出现 `undefined`。

---

## 任务 3：音乐库增加「歌词」列 / 标识

### 3.1 后端

`backend/services.py:49` 的 `get_tracks` 目前是 `SELECT *`，改成同时给出歌词状态（**不要**把整段歌词在列表里重复搬运两次）：

```python
sql = (f"SELECT *, CASE WHEN lyrics IS NULL OR TRIM(lyrics)='' THEN 0 ELSE 1 END AS has_lyrics, "
       f"LENGTH(COALESCE(lyrics,'')) AS lyric_len FROM tracks {where} ORDER BY {order} LIMIT ? OFFSET ?")
```

`backend/app.py:497` 的 `/api/tracks`：
- 新增查询参数 `lyrics: str = ""`，取值语义：
  - `"0"` → `(lyrics IS NULL OR TRIM(lyrics)='')`
  - `"1"` → `(lyrics IS NOT NULL AND TRIM(lyrics)!='')`
  - `"short"` → 有歌词但 `LENGTH(TRIM(lyrics)) < 100`（判为不完整）
- `SORT_COLUMNS`（490 行）加 `"has_lyrics": "has_lyrics"`；注意排序时别名可用，若 SQLite 报错则改成 `LENGTH(COALESCE(lyrics,''))`。

`backend/app.py:576` 的 `/api/filters` 增加：
```python
result["lyrics"] = [{"value": "0", "count": 缺}, {"value": "1", "count": 有}, {"value": "short", "count": 不完整}]
```

### 3.2 前端

`frontend/src/App.jsx`：
1. `selection` 初始值（332 行）与「清除全部」按钮（1549 行）都要包含 `lyrics: ''`。
2. 表头（1558-1567）在「时长」后加一列：`<th className="sortable col-lyric" onClick={() => toggleSort('has_lyrics')}>歌词{sortMark('has_lyrics')}</th>`。
3. 行（1587-1607）对应加 `<td className="col-lyric">`，渲染三态徽标：
   - `has_lyrics` 为 0 → `<span className="lyric-badge missing" title="未内嵌歌词（.lrc 未随音频写入标签）">缺</span>`
   - 有歌词且 `lyric_len < 100` → `.short`，文案 `残`
   - 否则 → `.ok`，文案 `全`
   徽标文字用「全 / 残 / 缺」三字，`title` 里给完整说明（含字符数）。
4. 筛选：`renderFilter('lyrics', '歌词')` 放在艺术家/专辑筛选旁边（约 1433 行区域）；`chipDefs`（1533 行附近）加 `['lyrics', selection.lyrics === '0' ? '缺歌词' : selection.lyrics === '1' ? '有歌词' : '歌词不完整']`。
5. CSS（`frontend/src/styles.css`）：`.col-lyric { width: 64px; text-align: center; }`；`.lyric-badge` 用主题变量做小圆角徽标，`.lyric-badge.ok` 绿、`.short` 琥珀、`.missing` 红/灰，必须同时适配深浅主题（用 `--ok/--warn/--danger` 一类现有变量或 `color-mix`，不要写死 hex）。

验收：音乐列表出现「歌词」列，三态显示正确；点表头能按有无歌词排序；顶部「缺歌词」卡片点进去列表只剩缺歌词的曲目；三种主题下徽标可读。

---

## 全局约束

- 只改上述文件；不要动刮削、加锁、扫描等既有逻辑。
- 所有新 SQL 走参数化，不要拼接用户输入。
- 完成后按顺序执行并贴结果到 `docs/tasks/ui-polish3-result.md`：
  1. `cd /Users/ricklee/Documents/Workspace && npm run build:web`
  2. `cd /Users/ricklee/Documents/Workspace && PYTHONPATH=backend python -m pytest tests -q`
  3. `cd /Users/ricklee/Documents/Workspace && python -m py_compile backend/app.py backend/services.py`
  4. `curl -s "http://127.0.0.1:8000/api/library/health?media_type=tv"` 和 `curl -s "http://127.0.0.1:8000/api/tracks?size=3&lyrics=0" | head -c 400`（服务若未启动可跳过并注明）
- 摘要里必须列出：每个文件改了什么、build/test 的实际输出末尾几行、是否有未完成项。
