# 任务书：新增媒体目录生成「待整理」目录 + 人工确认后归入同盘类型目录

## 背景与用户原话
> “在增加媒体目录后生成待整理目录，然后资源在人工确认后直接移动到对应硬盘的对应类型资源目录下。更新代码”

当前实现：
- `backend/media_roots.py::create_root` 在新增根目录（如 `/Volumes/Media4T`）时生成 5 个类目目录 `电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐`，以及旧版 `下载/节目|电影|音乐` 暂存子目录；下载目录清单单独放在 settings `intake_dirs`（`backend/ingest.py::get_config`），新增根目录不会自动把暂存目录写入它。
- `backend/ingest.py::apply_intake` 与 `backend/ingest_v2.py::build_ops` / `_tv_target_path` 目前把资源移到 `Path(row["download_dir"]) / 分类子目录`，也就是**仍在下载目录内部搬动**，并未进入媒体库类目目录；登记时还会把该分类子目录新建成一条 `下载整理 · XXX` 数据源（`_ensure_intake_source`）。

目标流程：
1. 添加媒体根目录 → 自动生成 `<根目录>/待整理`，并自动纳入下载整理扫描目录；
2. 用户把下载资源放进这个 `待整理` 目录 → 扫描、识别、人工确认；
3. 确认执行后，资源直接移动到**同一块硬盘**上对应的媒体类目目录（`电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐`），并登记进该类目已有的媒体源，而不是在下载区里再建一份。

## 要求

### A. 新增根目录时生成并登记「待整理」目录
1. `backend/media_roots.py`
   - 新增常量 `STAGING_DIR = "待整理"`， staging 源使用 `role='download'`、`category='staging'`、`media_type=''`、`name='下载整理 · 待整理'`（沿用 role='download' 以便现有 `/api/sources` 默认查询继续排除它，不进入媒体库扫描）。
   - `create_root(path, name, create_download, dry_run)`：
     - **总是**创建 `<root>/待整理` 并登记为 source；`media_roots.download_dir` 字段指向该 staging 路径。
     - 5 个 `CATEGORY_DIRS` 照旧创建/登记；`create_download` 参数保留兼容语义，仅控制是否**额外**创建旧版 `下载/节目|电影|音乐`，不再控制 staging 目录的有无。
     - 非 dry_run 时，把 staging 路径追加到 `ingest.get_config()["dirs"]`（用 `ingest.save_config(dirs=...)`，去重、保留用户已手动添加的目录）。通过函数内延迟 import 避免循环依赖；dry_run 只把它列进 `created_dirs`/预览，不写 DB 与 settings。
     - 已登记根目录重复添加时返回 `existing=True`，但仍要确保 staging 目录和 `intake_dirs` 存在（幂等）。
   - `repair_root(root_id)`：补齐 staging 目录、source 登记、`intake_dirs`；同时保留原有类目目录补齐逻辑。这样现有 Media2T / Media4T 根目录可以通过修复接口升级。
   - `_missing_dirs(...)` 把 staging 目录纳入缺失检查。
   - `unregister_root(...)`：无论 `purge` 与否，都从 `intake_dirs` 中移除该根目录的 staging 路径（不删除磁盘文件和媒体记录）。
   - 新增共享 helper（建议名 `target_library_root(staging_path, media_kind)`）：
     - 以资源当前路径（通常位于 `<root>/待整理`）定位其所属 `media_roots`，**只能取同一根目录**，禁止跨盘/跨根；找不到时抛 `ValueError("待整理目录未登记到媒体根目录")`。
     - 按 `media_kind` 映射类目：`movie` / `movie_series` → `movie`（电影）；`anime_movie` → `anime_movie`（剧场版动画）；`tv` → `tv`（电视剧）；`anime` → `anime`（动漫）；`music` → `music`（音乐）。未知类型抛错，要求人工指定。
     - 在同一 root 下找 `sources.role='library' AND category=<目标类目>` 的记录；若不存在，则创建 `<root>/<CATEGORY_DIRS 中该类目的目录名>` 并按 `CATEGORY_DIRS` 的 media_type/category 登记为 library source。返回目标根目录 `Path` 和 source id。
2. `frontend/src/components.jsx::MediaRootsSettings`
   - 根目录说明与预览明确显示「待整理」目录（`<root>/待整理`）；原 `创建下载暂存区` 勾选框改为控制旧版 `下载/节目|电影|音乐` 兼容目录，标注“可选/兼容”。
   - 根卡片「下载区」列表继续展示 role='download' 的 sources，staging 路径会自然出现。
3. `frontend/src/IngestV2.jsx`
   - 空态提示改为「把下载好的目录放进对应硬盘的 待整理 目录，然后点「扫描」。」。

### B. 人工确认后移动到同盘媒体类目目录
1. `backend/ingest.py::apply_intake`
   - 电影/节目/音乐三条分支的目标根目录改为调用 `media_roots.target_library_root(row["path"], kind)`（音乐 kind='music'），不再用 `Path(row["download_dir"]) / categories[kind]`。
   - 保留现有源路径必须在 `get_config()["dirs"]` 内的安全校验、锁定条目拒绝移动、碰撞合并、字幕/NFO 侧车跟随、季集重命名等逻辑。
   - 迁移完成后的媒体登记改用 helper 返回的 **library source id**，不要再调用 `_ensure_intake_source` 在下载区新建 `下载整理 · XXX` 数据源；`relink` 的 source_root 也改为该 library 根目录。
   - 仍只允许 `status in ('identified','confirmed')` 或用户显式勾选的条目执行；不得新增不经人工确认的自动迁移。
2. `backend/ingest_v2.py`
   - `build_ops`、`_tv_target_path` 的目标根目录同样改为从 `item["path"]`（或 `plan["download_dir"]` 记录的源路径）经 `target_library_root(...)` 得到，确保「源 → 目标」预览显示的是媒体类目目录。
   - `apply` 完成后的媒体登记改用同一 helper 的 library source id，替换 `_ensure_intake_source(target_root.parent, ...)`。
   - 保留预览、人工点执行、删除/跳过选项和错误汇总行为。
3. 跨盘防护：若资源路径不属于任何已登记根目录（例如用户手动添加了一个与媒体根目录无关的下载目录），迁移应失败并给出明确提示，不允许搬到别的根目录下。旧下载目录仍可继续扫描，但只有能定位到媒体根目录的条目才可迁移。

### C. 测试
- `tests/test_media_roots.py`（或既有同类测试文件）：
  - `create_root` 生成 `<root>/待整理`、登记 staging source、并把路径写入 `intake_dirs`；重复添加幂等。
  - `repair_root` 为旧根目录补 staging 与 `intake_dirs`；`unregister_root` 移除 `intake_dirs` 中的 staging 路径。
  - `target_library_root` 对 movie / tv / music / anime / anime_movie 返回同根下正确类目目录；缺失类目源时自动创建并登记；路径不在任何根目录下时抛错。
- 更新受影响的 `tests/test_ingest*.py`：目标路径断言从下载目录下的分类子目录改为媒体库类目目录；确认后登记使用的 source role 应为 `library`。
- 不得在测试中操作真实磁盘 `/Volumes/*` 或真实 `~/.emby-media-manager/library.db`，全部用 `tmp_path` 隔离。

## 验收标准
- 新增一个媒体根目录后，磁盘上出现 `<root>/待整理`，下载整理页扫描配置自动包含该路径；界面显示该目录。
- 把资源放入 `待整理` → 扫描/识别 → 人工点执行后，资源出现在同盘的 `电影 / 电视剧 / 动漫 / 剧场版动画 / 音乐` 对应目录下，且不在下载区残留。
- 不会跨硬盘移动；未登记根目录的下载目录会明确报错而不是误迁移。
- `pytest` 通过；`npm run build:web` 构建通过。

## 交付要求
- 实现摘要写入 `docs/tasks/staging-to-library-move-result.md`：改动文件、关键实现、验证命令与结果、未完成项。
- **不要自行执行真实数据库清理、创建 `/Volumes/*` 目录或重启后端**；现有根目录的补齐由主会话在验证后通过 API 完成。
