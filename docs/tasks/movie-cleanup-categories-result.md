# 电影统计卡 / 下载整理分类精简 + 陈旧历史清理 + 系列电影详情 · 改动结果

## 改动文件

| 文件 | 改动 |
|---|---|
| `frontend/src/App.jsx` | 电影统计卡删除「待刮削」（剩 4 张）、统计栅格去掉 `stat-five`；`SeriesWall` 点击海报改为打开 `Modal` 详情弹层 |
| `frontend/src/IngestV2.jsx` | 筛选 chip 改为「全部 / 节目 / 音乐 / 已完成」并默认「全部」；删除「待整理」「电影条目」统计卡；空态文案改为「没有条目」 |
| `frontend/src/styles.css` | `.ig-stats` 改 2 列；删除 `.stat-grid.stat-five` 全部规则；新增系列详情弹层样式，移除旧的内联 `series-detail` 面板样式 |
| `backend/ingest.py` | `scan_intake` 清理策略：源路径消失即删记录（含子记录）、空目录不留 `skipped` 历史、隐藏/垃圾/孤儿歌词/分类目录记录一并清理 |
| `tests/test_ingest.py` | 新增 5 个扫描清理用例；改写 2 个受新策略影响的旧用例 |

## 关键实现

### A. 电影库统计卡
- 电影分支 `statCards` 只剩 `影片 / 系列 / 已刮削 / 缺海报`，删除了 `{ label: '待刮削', ... onClick: () => setSelection({ scraped: '0' }) }`。
- 顶部栅格由 `stat-grid${mediaTab === 'movie' ? ' stat-five' : ''}` 改为静态 `stat-grid`。
- `styles.css` 删除 `.stat-grid.stat-five`（5 列）及 900px / 640px 两条针对它的响应式规则，`.stat-grid` 默认 4 列保持不动。
- 节目库、音乐库统计卡未改。

### B. 下载整理页分类
- `filter` 初始值 `useState('')`；chip 数组为 `[['', '全部'], ['tv', '节目'], ['music', '音乐'], ['done', '已完成']]`，首屏即展示全部条目。
- `filtered` 只保留 `done / tv / music` 三个筛选分支，`todo`、`movie` 分支与随之无用的 `todoCount` 一并删除。
- 顶部统计卡只保留「节目条目」「已完成」，删掉「待整理」「电影条目」。
- 空态主文案「没有待整理的条目」→「没有条目」，提示语「把下载好的目录放进下载根目录，然后点「扫描」。」原样保留。
- `.ig-stats` 默认 4 列改 2 列；`@media (max-width: 900px)` 的 2 列规则保留。

### C. 后端陈旧历史清理（只动 `intake_items`）
- 新增 `_delete_intake_item(conn, item_id)`：先 `DELETE FROM intake_items WHERE parent_id=?` 再删自身，父记录被删时子记录同步清理。
- 新增 `_is_hidden_entry(path)`：按条目名判断 `.` 开头，避免把「下载根目录本身在隐藏路径下」误判为隐藏条目。
- 扫描入口新增 `entry.name.startswith('.')` 跳过，隐藏目录/文件不参与扫描。
- 原「空目录或只有非媒体文件」分支不再写 `status='skipped'`：命中该情况时若已有旧记录直接删除并 `continue`；该判断移到「已处理且 mtime 未变则跳过」之前，保证空壳目录的旧记录一定会被清掉。
- 收尾清理重写：遍历本轮未出现在扫描结果里的记录，只要
  - `path` 为空、或条目名以 `.` 开头、或是垃圾文件（`is_junk_file_name`）、或是孤儿 `.lrc`、或指向分类子目录、或 `path` 已不存在，
  
  就删除该记录（子记录随父记录删除）。仍然存在的媒体文件/目录记录原样保留；`moved` / `scraped` 等状态不再作为保留理由。
- 扫描主流程（`_unit_files`、`classify_unit`、人工标题保护、自动刮削、迁移）未改动，未删除任何媒体文件或下载目录。

### D. 系列电影详情弹层
- `SeriesWall` 复用 `components.jsx` 的 `Modal`（`wide` 模式，`className="series-modal"`），点击海报 `setActiveId(f.id)` 打开。
- 弹层内容：大图海报（缺失时 `series-poster-empty` 图标占位）、系列名、`original_name`（有值时）、`movie_count` 部影片、`years`、TMDB 合集编号；`tmdb_collection_id` 有值时给出 `https://www.themoviedb.org/collection/<id>` 新标签链接。
- 成员列表复用 `.series-members` / `.series-member` 网格，逐部展示海报、片名、年份；点击调用现有 `onOpenMovie(m.id)` 并先关闭弹层。列表较长时 `.series-member-scroll` 限高 320px 滚动。
- 海报统一走 `assetUrl()`；旧的网格下方内联 `series-detail` 面板与「收起」按钮已删除，只保留一套详情。
- 加载中骨架、错误重试、空态与刷新按钮逻辑保持原样。
- 后端 `/api/media/franchises` 字段已满足需要，`backend/video_franchises.py` 未改动。

## 测试与构建

```
pytest tests/test_ingest.py -q --basetemp=.pytest-tmp
# 31 passed

npm run build:web
# vite v6.4.6 ... ✓ built in 550ms
# dist/assets/index-*.js 499.60 kB (gzip 147.90 kB)
# dist/assets/index-*.css 130.91 kB (gzip 24.58 kB)
```

新增用例（`tests/test_ingest.py`）：

- `test_scan_removes_records_for_missing_sources`：源路径消失的 `moved` / `skipped` 记录被清空。
- `test_scan_keeps_records_for_existing_sources`：源文件仍存在的记录保留。
- `test_scan_drops_empty_shell_directory_record`：空目录不再产生 `skipped`，旧记录被清掉。
- `test_scan_removes_children_with_missing_parent_source`：删除父记录时子记录一并清理。
- `test_scan_ignores_hidden_directories`：`.subtitle-backups` 这类隐藏目录不扫描、不留历史。

按新策略改写的旧用例：

- `test_scan_skips_empty_shell_directory` → `test_scan_drops_empty_shell_directory_record`（断言由「状态为 skipped」改为「记录被删除」）。
- `test_scan_repairs_legacy_mp4_audio_stats`：把记录源路径放到分类子目录 `节目/旧下载源/...` 并真实创建，避免被「源路径消失即删除」提前清掉，仍验证 mp4 统计修正逻辑。

## 未完成项 / 注意事项

- **未执行任何数据库清理，也未重启后端服务**（按任务约束由主会话验证后通过 API 扫描完成）。所有本地测试都跑在 `tmp_path` 隔离库上，未触碰真实 `emby.db`。
- 全量 `pytest -q --basetemp=.pytest-tmp` 结果为 `217 passed, 1 failed`。失败项是 `tests/test_core.py::test_apply_media_merges_into_existing_folder`（`assert not src.exists()`：搬空后的源目录未被清理），属于 `backend/video_naming.py` 的合并清理逻辑，与本次改动无关：本次只改了 `backend/ingest.py`、前端三个文件与 `tests/test_ingest.py`，而 `video_naming.py` 既未被本次修改，也不导入 `ingest`。已在干净的 `HEAD` 检出（`git worktree add .head-check HEAD`）上单独复跑该用例，同样失败，确认是既有问题。
- 沙箱禁止写 `/private/var` 下的 pytest 默认临时目录，因此测试需带 `--basetemp` 指向工作区内目录；这是运行环境限制，与代码无关。
- 前端未做浏览器实测（本轮只做构建校验）；弹层视觉沿用现有 `.series-*` 与 CSS 变量，窄屏（≤640px）下头图改为上下堆叠。
- 「已完成」统计卡仍取 `counts.moved`（沿用原实现）；`skipped` 记录现在会被扫描清理，页面上的「已跳过」标签只在执行「跳过」动作后短期存在。
