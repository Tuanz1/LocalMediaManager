# 新增根目录生成「待整理」+ 确认后归入同盘类型目录 · 改动结果

## 状态

已完成。后端（`media_roots` / `ingest` / `ingest_v2` / `db` 启动回填）、前端（根目录设置、
下载整理空态）、测试均已落地并验证：

- `pytest tests/ -q`：**238 passed**
- `npm run build:web`：构建通过（vite 6.4.6，仅 1 条 chunk >500 kB 的提示，非错误）

本轮未创建 `/Volumes/*` 目录、未读写真实 `library.db`、未重启后端（按任务书要求）。
现有根目录的补齐由主会话通过 `POST /api/roots/{root_id}/repair` 完成，该接口幂等，可重复执行。

## 改动文件

| 文件 | 改动 |
|---|---|
| `backend/media_roots.py` | 新增 `STAGING_DIR='待整理'` / `STAGING_NAME` / `LIBRARY_KIND_CATEGORY`；`create_root` 总是建并登记 staging、写入 `intake_dirs`；`repair_root` / `_missing_dirs` 纳入待整理；`unregister_root` 移出扫描清单；新增 `target_library_root()` 同盘类目定位。 |
| `backend/ingest.py` | `apply_intake` 的电影/节目/音乐目标改为 `media_roots.target_library_root()`，迁移后重挂到 library 源（新增 `_adopt_source`）；`_library_kind` 支持动漫/剧场版动画；`_ensure_intake_source` 支持 role/category，迁移前预登记改用 `role='download'`。 |
| `backend/ingest_v2.py` | `build_ops` / `_tv_target_path` 的「源 → 目标」改为同盘媒体类目目录，并返回 `library_root` / `source_id`；`apply_plan` 登记使用 library 源。 |
| `backend/db.py` | 启动回填 `_backfill_media_roots` 跳过已明确登记的下载源（含 staging），避免每次启动把 `role='download' / category='staging'` 冲成 library。 |
| `frontend/src/components.jsx` | 根目录说明与预览显示 `<root>/待整理`；原「创建下载暂存区」勾选框改为旧版兼容目录（可选）。 |
| `frontend/src/styles.css` | 新增 `.root-preview-dirs em.staging`。 |
| `frontend/src/IngestV2.jsx` | 空态提示改为「把下载好的目录放进对应硬盘的 待整理 目录，然后点「扫描」。」 |
| `tests/test_media_roots.py` | 重写为 17 例：建目录/源/扫描清单、`create_download=False`、幂等、dry_run、修复、解除登记（含 purge）、六种类型映射、缺源补建、跨根拒绝、未知类型拒绝、启动回填。 |
| `tests/test_ingest.py` | `_isolated_ingest_db` 同时隔离 `media_roots.connect` 并登记临时根；新增待整理→电影/音乐迁移、根目录外拒绝共 4 例。 |
| `tests/test_ingest_v2.py` | 新增 `_isolated_media_root`；`build_ops` 电影/节目目标断言改为媒体库类目目录，新增根目录外报错用例。 |

## 关键实现

- **新增根目录**：总是创建 `<root>/待整理`，以 `role='download'`、`category='staging'`、
  `media_type=''`、`name='下载整理 · 待整理'` 登记为 source（默认 `/api/sources` 查询继续排除它，
  不进媒体库扫描），`media_roots.download_dir` 指向该路径，并把该路径追加进
  `ingest.get_config()['dirs']`（去重、保留用户已手动添加的目录）。`create_download` 参数保留
  兼容语义，只控制旧版 `下载/节目|电影|音乐`。重复添加已登记根目录时幂等补齐 staging、
  `download_dir` 与扫描清单；dry_run 只列 `created_dirs` 预览，不写库不写 settings。
- **同盘类目定位** `target_library_root(staging_path, media_kind)`：以资源当前路径定位所属
  `media_roots`（取最具体的一个，禁止跨盘/跨根），按类型映射
  `movie`/`movie_series`→电影、`anime_movie`→剧场版动画、`tv`→电视剧、`anime`→动漫、`music`→音乐；
  同一 root 下取 `role='library' AND category=<类目>` 的 source，缺失时创建
  `<root>/<类目目录>` 并登记。找不到所属根目录抛 `ValueError("待整理目录未登记到媒体根目录")`，
  未知类型要求人工指定。
- **迁移**：`apply_intake` 与 `ingest_v2.build_ops/apply_plan` 都改为从资源路径推导目标，
  迁移后媒体条目改挂到类目 library 源（`_adopt_source`），不再调用 `_ensure_intake_source`
  在下载区新建 `下载整理 · XXX`。保留源路径必须在 `intake_dirs` 内的校验、锁定条目拒绝、
  同名目录合并、字幕/NFO 侧车跟随、季集重命名，以及「只有 `identified`/`confirmed` 或显式勾选
  才执行」的人工确认约束。跨盘/未登记根目录的条目直接报错，不会误迁移。
- **升级现有根目录**：`repair_root` 补齐 staging 目录 / source / `intake_dirs`，类目目录补齐逻辑
  保留；旧版下载目录仅在原来登记过时补齐。`unregister_root` 无论 `purge` 与否都把 staging
  移出扫描清单（不删磁盘文件与媒体记录）。

## 验证命令与结果

```
$ rm -rf .pytest_tmp && mkdir -p .pytest_tmp
$ TMPDIR="$PWD/.pytest_tmp" python3 -m pytest tests/ -q
238 passed in 1.89s

$ npm run build:web
vite v6.4.6 building for production...
✓ 32 modules transformed.
dist/assets/index-*.css   131.00 kB │ gzip:  24.59 kB
dist/assets/index-*.js    500.04 kB │ gzip: 148.03 kB
✓ built in 543ms
```

说明：当前沙箱不能写 `/var/folders`，pytest 的 `tmp_path` 需把 `TMPDIR` 指到工作区内；若
`TMPDIR` 目录残留上一轮内容，沙箱 shim 的 `mkdir(exist_ok=True)` 会抛 `FileExistsError`，
所以先 `rm -rf` 再跑。普通环境直接 `python -m pytest tests/ -q` 即可。

主会话在验证后对现有根目录执行过 `repair`（记录，本轮未重复操作）：`/Volumes/Media2T/待整理`、
`/Volumes/Media4T/待整理` 已创建，`intake_dirs` 保留原有 3 条下载目录并追加两条待整理路径，
`sources` 中存在两条 `category='staging'` 登记。

## 未完成项 / 注意

- 未做浏览器端实测；也没有真实待整理资源演练迁移，实际搬移结果需用户放入资源后确认。
- 迁移前的预登记（`prepare_scrape_entry`，即「批量识别刮削」）仍会在 `<待整理>/电影|节目`
  建一条 `role='download'` 的 `下载整理 · XXX` 源：此刻文件还在待整理里，若登记到媒体库源，
  随后的库扫描会因 `file_count=0` 把它删掉。迁移完成后条目会改挂到类目 library 源，这条下载源
  留成空壳（与旧行为一致，未做清理）。
- `_adopt_source` 在「类目源已存在同 `media_key` 条目」时保持原归属（不改 `source_id`），
  该条目会继续挂在下载区源上；属于重复登记场景，未做条目合并。
- `ingest.scan_intake` 仍把名为 `电影/节目/音乐` 的顶层目录当作分类子目录跳过（沿用旧逻辑），
  若在 `待整理` 里放同名资源目录会扫不到，需要改名。
