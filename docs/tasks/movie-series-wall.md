# 任务：电影库「系列电影」海报墙展示能力

## 目标
在电影库页面新增「系列电影」海报墙：把系列电影从普通电影中区分归类，以海报卡片形式展示所有系列电影；并提供配套的基础数据与接口能力（列表、海报与名称字段、归类状态更新、无数据处理）。

## 现状（我已核查，直接采用，不要重复摸索）
- 数据库 `~/.emby-media-manager/library.db`：
  - `media_titles` 有列 `media_type`（现有值 movie / tv）、`franchise_id`、`tmdb_collection_id`、`collection_name`、`franchise_order`、`poster_path`、`scraped`。当前 148 部 movie，其中 **80 部有 franchise_id**，分布在 **30 个系列**；`scraped` 目前均为 1。
  - `movie_franchises` 表（31 行）列：`id, name, original_name, tmdb_collection_id, overview, first_release_year, poster_path, fanart_path, sort_mode, created_at`。**注意：franchise 的 poster_path 目前全为空**，但成员电影 `media_titles.poster_path` 148 部都有值 → 系列海报需从成员电影兜底。
  - `intake_items` 表（下载整理区）有 `media_kind` / `user_kind`，当前 84 条为空、4 条 unknown、1 条 movie。前端 `IngestV2.jsx` 已有 `movie_series`（系列电影）标签展示；`ingest.py` 的 `_KIND_VALUES` 已含 `movie_series`，`POST /api/ingest/items/{id}/kind` 已支持标记。
  - 前端 `components.jsx:3172` 已有映射 `movie_series:'系列电影'`；`App.jsx` 的 MEDIA_LABELS 及类型下拉已含 movie_series。但目前**没有任何电影被标记为 movie_series**，电影库列表接口 `_media_list` 只按 `media_type=?` 精确过滤。
- 前端电影库 `App.jsx` 目前是表格列表（`mediaTab==='movie'` 分支），无海报墙。统计卡在约 1302 行（`mediaTab==='movie'` 的 4 个指标卡）。无现成海报墙 CSS 类。
- 海报取图接口已有 `GET /api/media/{id}/poster`（app.py:1247）；前端用 `assetUrl()` 拼 URL。

## 需要你实现的内容

### A. 后端接口（backend/app.py，必要时新建小模块）
1. `GET /api/media/franchises`（系列电影列表）：返回所有系列电影，每项至少含：
   - `id`（franchise id）、`name`（系列名称）、`poster_url`（系列海报）、`movie_count`（成员电影数）、`years`（首末年份）、`movie_ids`（成员电影 id 列表）。
   - **海报兜底规则**：`movie_franchises.poster_path` 为空时，取该系列成员电影中 `media_titles.poster_path` 非空的第一部（按 franchise_order / year 排序），返回可被前端直接用的海报 URL（复用 `/api/media/{id}/poster` 形式，返回 `poster_url` 字符串，如 `/api/media/<movie_id>/poster`）。
   - **无数据处理**：没有任何系列（franchise 与 movie 都无关联）时返回 `{"items": [], "total": 0}`，不报错；某个系列无海报时 `poster_url` 返回空串，前端显示占位图。
   - 支持分页参数 `page` / `size`（size<=0 表示全部）与排序（按名称/年份/电影数）。
2. `GET /api/library/health` 或新增统计字段：为电影库统计卡提供 `series_count`（系列电影数量），前端展示用。若改动 health 响应，保持向后兼容（新增字段，不改现有字段语义）。
3. 归类状态更新：`POST /api/media/{id}/kind`（或复用现有 `PUT /api/media/{id}`），支持把某个 movie 条目的 `media_type` 在 `movie` / `movie_series` 之间切换；写入 `media_titles.media_type`。要求：
   - 校验 kind 只允许 `movie` / `movie_series`；
   - 更新后清掉 `media_list_cache` 中相关缓存（或依赖现有 fingerprint 机制，确认 updated_at 会变更使缓存失效）；
   - 返回更新后的 `{"id", "media_type"}`。
   - 说明：`intake_items` 的 `set_item_kind` 已支持 movie_series，本次是补齐**媒体库 media_titles** 侧的归类更新能力。
4. 系列电影列表返回字段保持精简，避免把 overview 长文本塞进海报墙卡片列表（可保留但前端不用）。

### B. 前端海报墙（frontend/src/App.jsx + styles.css）
1. 电影库页面（`mediaTab==='movie'`）新增视图切换：「列表」/「系列电影」海报墙。切换控件放在电影库工具栏合适位置（筛选/排序附近），用现有按钮样式。
2. 系列电影海报墙：
   - 调 `GET /api/media/franchises` 拉取数据；
   - 以响应式网格卡片展示：海报（有 poster_url 则 img，无则占位块）、系列名称、电影数/年份；
   - 点击卡片展开该系列成员电影列表（或跳转到筛选该系列成员），交互从简但要可用；
   - 无数据时显示友好空态（如「还没有系列电影，刮削带系列信息的电影后会自动归类」），不要白屏或报错；
   - 加载中显示骨架/loading，避免闪烁。
3. api 封装（App.jsx 顶部的 api 对象或对应 api 模块）新增 `mediaFranchises()` 方法。
4. 复用现有 CSS 变量与卡片风格，新增必要样式类；海报墙网格用 `repeat(auto-fill, minmax(160px, 1fr))` 之类响应式布局。

## 约束与不要改动
- 不要改动字幕相关代码（subtitle_lang.py 等刚修复过）。
- 不要改动 Emby 数据库（`~/.config/emby-server/data/library.db`），本次只涉及本项目的 `~/.emby-media-manager/library.db`。
- 不要直接改数据库数据做"归类"（归类能力通过接口提供，由用户在界面操作或后续任务触发）；如需要，可在接口里提供批量归类，但默认不做全库自动改写。
- 保持现有电影列表、筛选、详情功能不受影响；海报墙是新增视图，不是替换。
- 后端改动需通过 `python -m py_compile` 与 `python -m pytest tests/ -q`；前端需通过 `npm run build:web`。

## 交付
- 把改动摘要写到 `docs/tasks/movie-series-wall-result.md`，列出：改动文件、新增/修改的接口、前端改动、测试结果（pytest / build:web 摘要）、未完成项。
