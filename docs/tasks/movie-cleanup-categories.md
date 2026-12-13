# 任务书：电影统计卡 / 下载整理分类精简 + 陈旧历史清理 + 系列电影详情

## 背景与用户原话
> “电影删除掉待刮削这个选项（5个栏目之一），下载整理中，待整理 电影这些分类是没有意义的，删掉，而且我文件夹里面一斤没有文件了，但是还是有历史记录没有清除”
> “加入需求系列电影海报点击后要能在详细界面查看一些信息，比如系列电影列表等，一并修改”

（“一斤”是“已经”的输入笔误。）

当前状态：
- 电影库顶部有 5 张统计卡：`影片 / 系列 / 已刮削 / 待刮削 / 缺海报`（`frontend/src/App.jsx:1421-1431`，容器 `stat-grid stat-five`）。
- 下载整理页 `frontend/src/IngestV2.jsx` 顶部有 4 张统计卡：`待整理 / 电影条目 / 节目条目 / 已完成`（:555-572）；筛选 chip 有 5 个：`待整理 / 电影 / 节目 / 音乐 / 已完成`（:589），默认选中 `todo`（:112）。
- `backend/ingest.py::scan_intake` 收尾清理（:473-480）刻意保留 `moved/skipped` 记录用于追溯，即使下载目录里的源文件已不存在；实测 DB 里 89 条 `intake_items` 中 83 条源路径已消失（70 moved + 13 skipped），下载整理页因此仍能看见早已没有文件的历史记录。
- 系列电影海报墙 `SeriesWall`（`App.jsx:172-263`）点击卡片目前只在网格下方展开一个内联成员列表，不醒目、信息少；后端 `/api/media/franchises` 已返回 `id / name / original_name / tmdb_collection_id / poster_url / movie_count / years / movie_ids / movies[{id,title,year,poster_url}]`，无需新增接口即可做详情。

## 目标
只做以下四类改动，不做无关重构；**不要删除或修改任何媒体文件**，历史清理只动 SQLite 记录。

### A. 电影库：删除「待刮削」统计卡
1. `frontend/src/App.jsx`
   - 从电影分支 `statCards` 中整项删除 `{ label: '待刮削', ..., onClick: () => setSelection({ scraped: '0' }) }`，保留 `影片 / 系列 / 已刮削 / 缺海报` 4 张卡。
   - 电影库顶部栅格容器不再加 `stat-five`（`stat-grid${mediaTab === 'movie' ? ' stat-five' : ''}` 改为普通 `stat-grid`）。
   - 节目库、音乐库统计卡保持原样。
2. `frontend/src/styles.css`
   - `.stat-grid.stat-five` 相关规则若无其他引用可删除；保留 `.stat-grid` 默认 4 列。不要影响其他页面栅格。

### B. 下载整理页：删除无意义分类
1. `frontend/src/IngestV2.jsx`
   - 筛选 chip 改为 `[['', '全部'], ['tv', '节目'], ['music', '音乐'], ['done', '已完成']]`，默认 `useState('')`，确保首屏能看到所有条目。
   - `filtered`（:156-167）删除 `filter === 'todo'` 与 `filter === 'movie'` 两个分支。
   - 顶部统计卡删除 `待整理` 与 `电影条目` 两张，保留 `节目条目` 与 `已完成`。
   - 空态文案从“没有待整理的条目”改为中性的“没有条目”；提示语保留“把下载好的目录放进下载根目录，然后点「扫描」。”。
2. `frontend/src/styles.css`
   - `.ig-stats` 默认从 4 列改为 2 列，与剩下 2 张卡匹配；`@media (max-width: 900px)` 下的 2 列规则保留。

### C. 后端：源文件已消失的历史记录自动清理
1. `backend/ingest.py::scan_intake`
   - 收尾清理（:473-480）改为：**只要 `intake_items.path` 指向的源文件/目录已不存在，就删除该记录；不再因 `status in ('moved','skipped')` 保留历史**。删除父记录时同时删除 `parent_id` 指向它的子记录。
   - 扫描过程中遇到“空目录或只有非媒体文件”的条目（:405-417 分支），不再写一条 `status='skipped'` 的记录；如果该路径已有旧记录，直接删掉。隐藏目录（以 `.` 开头，例如 `.subtitle-backups`）不参与扫描，也不保留历史。
   - 仍然存在的媒体文件/目录对应记录照常保留，扫描主流程（`classify_unit`、自动刮削、迁移）不变。
   - 只操作 `intake_items` 表，**不得删除媒体库文件、下载目录或 Emby 数据**。
2. `backend/tests/` 增补测试（沿用现有 pytest 风格）：
   - 源路径已消失的 `moved` / `skipped` 记录被清理；
   - 源路径仍存在的记录保留；
   - 空目录不再生成 `skipped` 记录，旧记录会被清掉；
   - 删除父记录时子记录一并清理。

### D. 系列电影海报点击打开详情界面
1. `frontend/src/App.jsx::SeriesWall`
   - 点击系列海报卡片（当前是 `setActiveId(...)` 的切换）改为打开**详情弹层**：使用项目已有的 `Modal`（`frontend/src/components.jsx` 导出，`wide` 模式），不要新造一套弹窗组件。
   - 详情内容至少包含：
     - 系列海报（大图，缺失时显示占位图标）、系列名称、原名 `original_name`（有值时）、年份区间 `years`、影片数 `movie_count`；
     - `tmdb_collection_id` 有值时给出 TMDB 合集链接（`https://www.themoviedb.org/collection/<id>`，新标签打开）；
     - **系列电影列表**：逐部显示海报、片名、年份，点击某部调用现有 `onOpenMovie(m.id)` 打开该电影详情，并关闭系列弹层。
   - 弹层关闭后回到海报墙，保留原来的选中高亮可选，但不要保留原来网格下方的内联 `series-detail` 面板（避免重复两套详情）。
   - 加载中 / 错误 / 空态 / 重试按钮的行为保持当前逻辑不变。
   - 若列表较长，详情内成员列表限高滚动；海报用 `assetUrl()` 处理相对路径，和海报墙保持一致。
2. 不需要新增后端接口；直接使用 `/api/media/franchises` 已返回的字段。若发现字段不足，优先在现有 `backend/video_franchises.py::list_franchises` 中补齐，并更新对应测试，不要改接口路径。
3. `frontend/src/styles.css` 为详情弹层补充少量样式（海报头图、信息区、成员网格/滚动），沿用现有 CSS 变量与 `.series-*` 命名，避免硬编码主题色。

## 验收标准
- 电影库统计卡只剩 4 张，无「待刮削」，点击「系列」仍进入海报墙。
- 下载整理页筛选 chip 为 `全部 / 节目 / 音乐 / 已完成`，默认全部；不再出现「待整理」「电影」分类和对应统计卡。
- `scan_intake` 跑完后，源路径不存在的 `intake_items` 全部消失；空目录不再产生历史；媒体文件零改动。
- 点击系列海报弹出详情，能看到系列信息和完整成员电影列表，点成员能进入电影详情；关闭弹层后海报墙正常。
- `pytest` 相关用例通过；`npm run build:web` 构建通过；不要留下半成品 JSX / 未闭合标签。

## 交付要求
- 修改完后在 `docs/tasks/movie-cleanup-categories-result.md` 写一份简短结果：改动文件、关键实现、验证命令与结果、未完成项。
- **不要自行执行数据库清理或重启后端服务**；数据清理由主会话在验证代码后通过 API 扫描完成。
