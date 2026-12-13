# 系列电影海报墙 · 改动结果

## 改动文件

| 文件 | 改动 |
|---|---|
| `backend/video_franchises.py` | 新增：系列聚合、海报兜底、排序分页、`movie` / `movie_series` 归类切换 |
| `backend/app.py` | 新增 3 个接口；电影库 `library/health` 增加 `series_count` / `series_movie_count` |
| `frontend/src/App.jsx` | 新增 `SeriesWall` 组件、列表/系列视图切换、电影库统计卡「系列」、按需加载 |
| `frontend/src/api.js` | 新增 `mediaFranchises()` / `mediaKind()` |
| `frontend/src/styles.css` | 新增视图切换、海报墙卡片、成员展开、骨架屏、5 列统计卡及响应式样式 |
| `tests/test_video_franchises.py` | 新增 8 个用例，覆盖空数据、海报兜底、排序分页、归类切换与非法输入 |

## 新增 / 修改接口

### `GET /api/media/franchises`

参数：`page`（默认 1）、`size`（默认 0，`<=0` 返回全部）、`sort`（`name` / `year` / `count`）、`order`（`asc` / `desc`）。

返回：

```json
{
  "items": [{
    "id": 1,
    "name": "加勒比海盗",
    "original_name": "",
    "tmdb_collection_id": "...",
    "poster_url": "/api/media/12/poster",
    "movie_count": 3,
    "years": "2003-2007",
    "movie_ids": [12, 13, 14],
    "movies": [{"id": 12, "title": "黑珍珠号的诅咒", "year": "2003", "poster_url": "/api/media/12/poster"}]
  }],
  "total": 8
}
```

- 海报兜底：`movie_franchises.poster_path` 文件存在时返回 `/api/media/franchises/{id}/poster`；否则按 `franchise_order → year → id` 取第一部 `poster_path` 有值且 `_poster_ready` 为真的成员电影，返回 `/api/media/{movie_id}/poster`；都没有则返回空串。
- 没有成员电影的系列会被跳过；全库无系列时返回 `{"items": [], "total": 0}`。
- 列表不返回 `overview` 长文本，成员只带 `id/title/year/poster_url`。
- 该路由注册在 `/api/media/{media_id}` 之前，避免 `franchises` 被当作整数 id。

### `GET /api/media/franchises/{franchise_id}/poster`

返回系列自身落盘海报；文件缺失时回退到第一部成员电影的海报，再缺失则返回内置占位 PNG。

### `POST /api/media/{media_id}/kind`

请求 `{"kind": "movie" | "movie_series"}`。只允许在 `movie` / `movie_series` 间切换，`tv` 会返回 400；条目不存在返回 404。写入 `media_titles.media_type` 并更新 `updated_at`，同时清空 `media_list_cache`，返回 `{"id": ..., "media_type": ...}`。

### `GET /api/library/health?media_type=movie`

新增字段（原有字段语义不变）：

- `series_count`：挂了成员电影的系列数。
- `series_movie_count`：归属于系列的影片数（`media_type` 为 `movie` 或 `movie_series`）。

## 前端改动

- 电影库工具栏新增「列表 / 系列电影」切换；切到系列时按需请求 `mediaFranchises()`，列表数据仍走原有 `loadTracks`，互不替换。
- 海报墙使用 `repeat(auto-fill, minmax(160px, 1fr))` 网格：海报缺失显示图标占位，名称两行截断，展示「N 部 · 年份区段」。
- 点击卡片在网格下方展开该系列成员；点击成员打开右侧详情面板。
- 加载中显示同尺寸骨架；接口失败/空库显示可重试的提示，不白屏。
- 电影库统计卡新增「系列」指标（点击直接切到海报墙），统计网格在电影栏目为 5 列，窄屏回落 3 / 2 列。

## 测试结果

- `python3 -m py_compile backend/app.py backend/video_franchises.py`：通过。
- `pytest tests/test_video_franchises.py -q`：8 passed。
- `pytest tests/ -q`：214 passed。
  - 说明：当前沙箱无法访问 `/private/var` 下的 pytest 默认临时目录，需把 `TMPDIR` 指向工作区内目录再运行；这是运行环境限制，与代码无关。
- `npm run build:web`：通过，产物 `dist/assets/index-*.js 499.67 kB (gzip 147.83 kB)`、`index-*.css 130.64 kB (gzip 24.50 kB)`。
- 接口实测（临时 HOME + 8 个系列种子数据，TestClient）：
  - 列表返回 1 个系列 / `movie_count=2` / `years=2001-2010`，成员顺序与 `movie_ids` 正确。
  - 海报兜底为 `/api/media/<member_id>/poster`；`/api/media/franchises/<id>/poster` 返回 200。
  - `movie → movie_series → movie` 可逆；非法 kind 400；`health` 的 `series_count=1`、`series_movie_count=2`。
- 浏览器预览实测（8 个系列）：海报墙渲染 8 张卡片、无海报系列显示占位、点击展开 3 部成员、点击成员打开详情、切回列表恢复 25 行；控制台无 error/warn。

## 未完成项

- 归类切换目前只提供 `POST /api/media/{id}/kind` 接口，未加入界面入口（任务约束为「能力通过接口提供」）。切换为 `movie_series` 后，该条目会按现有 `media_type=?` 精确过滤规则离开普通电影列表，系列海报墙仍会展示其所属系列。
- 海报墙暂未接入搜索/筛选条件，工具栏搜索与筛选仍只作用于列表视图。
