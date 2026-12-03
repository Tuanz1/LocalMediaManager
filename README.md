# Emby Media Manager

本地媒体库管理工作台：面向 **Emby / Jellyfin** 用户，在本地对音乐、电影、电视剧做扫描、刮削、编辑、整理与同步。

后端 FastAPI + SQLite，前端 React + Vite，单进程即可运行，浏览器访问。所有数据留在本机，刮削只读取元数据、写盘操作走系统废纸篓并可回滚。

> 仅支持 macOS 完整功能（"添加目录"依赖系统原生文件选择框）；Windows / Linux 可运行但需手动输入目录路径。

---

## 功能特性

### 音乐库
- 目录增量扫描，按标题 / 艺术家 / 专辑 / 年份 / 格式筛选与排序，分页条数可调（默认 50，支持全部）
- 内嵌标签查看与编辑（mutagen 读写，覆盖 MP3 / FLAC / APE / WAV / DSF 等 19 种格式）
- 多 Provider 刮削：网易云（支持 Cookie 登录态）、QQ 音乐、咪咕
- 自动刮削：只处理未刮削过的条目，批量补全缺失字段
- 歌词下载、封面下载、艺人头像补全
- 重复曲目检测，按音频质量（码率 / 采样率 / 位深）排序保留最佳版本
- 整理重命名：模板默认 `{album_artist}/{album}/{track:02d} - {title}`（Emby 推荐结构），支持预览、冲突策略、空目录清理
- 播放与歌单：内置播放器、歌单组织、一键同步到 Emby
- 操作记录与回滚：所有写盘操作可追溯、可撤销

### 电影 / 电视剧
- 视频扫描：按 `Movie (2024)/Movie.2024.1080p.mkv` 与 `剧名 (2024)/Season 01/S01E01.mkv` 结构自动归类
- 剧集树形浏览：剧集 → 季 → 分集；支持"重新归类"修复历史误判
- 视频技术信息：ffprobe 读取分辨率、编码、HDR、帧率、码率、位深、时长；音轨与字幕轨逐条列出编码 / 声道 / 码率 / 语言，内置字幕显示轨道名
- 外挂字幕：递归匹配子目录（如 `外挂字幕/`）与裸集号命名，识别简体中文 / 繁体中文 / 日语 / 英语等语言
- 刮削 Provider：TMDB（主）、IMDb / OMDb（补 ID 与评分）、内置 mock（无 Key 时离线演示）
- 100 分制匹配评分（标题 45 / 年份 20 / 地区语言 15 / ID 10 / 类型结构 10），≥80 分自动采用，低分留待人工
- 差异预览写入：13 项字段逐项对比，可勾选后写入
- 字段锁定 `field_locks`：手动编辑过的字段不被后续刮削覆盖（可强制覆盖）
- 图片生成：`poster.jpg` / `fanart.jpg` / `season01.poster.jpg` / `S01E01-thumb.jpg` 等 Emby 规范命名
- NFO 生成：movie / tvshow / season，默认不覆盖已有 NFO
- 自动刮削：批量处理未刮削条目，低分自动跳过并记录

### 整理下载目录（v2 工作台）
- 扫描下载目录，按电影 / 节目 / 音乐分流入库；同类条目进入对应工作台，不再共用一套表单
- 电影：单文件、多版本、系列合集（如合集文件夹内多部影片）分别识别；合集可一次批量确认后逐个迁移
- 节目：先按文件名建立清单再判类型，公共前缀截取连续集号；季目录支持 `S1` / `Season 2` / `第3季` / 裸数字，季缺失时按 TMDB 季集结构自动切分并换算季内集号
- 音乐：解析本地标签，标签为空时按 `Artist - Title` 文件名兜底；迁移到 `音乐/歌手/专辑/` 并写入标签，完成后自动入库刮削
- 执行前一定先给「源 → 目标」逐条 diff，人工确认后才移动；无全局一键整理，删除需手输「删除」二次确认
- 外挂字幕与同名 `.lrc` 歌词随主文件迁移并规范化命名
- 迁移确认时顺带生成 NFO、图片与季集元数据，不必回到媒体库再刮一遍
- 目标路径统一做数据源边界校验（`path_guard`），不会把文件或图片写到数据源目录之外
- 音乐与视频均支持在下载整理页或左栏 `+` 直接添加下载目录，添加后自动扫描

### 通用
- 顶部媒体类型切换：音乐 / 电影 / 电视
- 设置中心：左侧树形导航，任务统计、操作记录内嵌
- 主题：亮色 / 暗色 / 随系统
- 玻璃拟态 UI，触屏设备自动降级（关闭模糊与光斑动画，避免 Safari 掉帧）
- 后台任务：扫描、刮削、整理均带进度与取消
- 局域网访问：默认监听 `0.0.0.0`，同网段设备可直接打开

---

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.10+、FastAPI、Uvicorn、SQLite |
| 元数据 | mutagen（音频标签）、ffprobe（视频技术信息） |
| 网络 | httpx（刮削请求，含限流与退避） |
| 前端 | React 19、Vite 6、原生 CSS |
| 写盘 | send2trash + 操作记录 + 回滚 |

---

## 目录结构

```
.
├── backend/
│   ├── app.py                 # FastAPI 应用与全部 HTTP 接口
│   ├── config.py              # 路径、扩展名白名单、默认设置
│   ├── db.py                  # SQLite 建表、迁移、索引
│   ├── scanner.py             # 音乐扫描
│   ├── metadata.py            # 音频标签读写
│   ├── services.py            # 音乐业务逻辑（刮削/整理/去重/歌单）
│   ├── organizer.py           # 整理重命名与空目录清理
│   ├── emby.py                # Emby 同步
│   ├── playlists.py           # 歌单
│   ├── dialog.py              # macOS 原生目录选择
│   ├── scrapers/              # 音乐刮削：netease / qq / migu
│   ├── tasks.py               # 后台任务进度
│   ├── video_scanner.py       # 视频扫描、路径解析、剧集重聚合
│   ├── video_scrape.py        # 匹配评分、查询构造、差异对比
│   ├── video_write.py         # 字段写入、字段锁、系列回填
│   ├── video_artwork.py       # 图片下载与 Emby 命名
│   ├── video_auto.py          # 自动刮削编排
│   ├── video_naming.py        # 影视命名计划、重命名、目录整理
│   ├── video_audit.py         # 缺集审计与快照
│   ├── media_actions.py       # 单条刷新、补图、安全删除
│   ├── ingest.py              # 下载目录扫描与 v1 迁移（含音乐入库刮削）
│   ├── ingest_v2.py           # 下载整理 v2：类型判定、季集切分、diff 计划
│   ├── path_guard.py          # 数据源边界校验
│   ├── video_providers/       # 影视 Provider：tmdb / imdb / mock / cache
│   ├── nfo.py                 # NFO 生成
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── App.jsx            # 主界面与列表/详情逻辑
│   │   ├── IngestV2.jsx       # 下载整理工作台（电影/节目/音乐）
│   │   ├── components.jsx     # 设置中心、刮削弹窗、工具栏等
│   │   ├── player.jsx         # 播放器与歌单
│   │   ├── icons.jsx          # 内置图标集
│   │   ├── api.js             # 接口封装（GET 自动重试）
│   │   └── styles.css         # 主题令牌与全部样式
│   ├── index.html
│   └── package.json
├── docs/
│   ├── 影视模块需求规格说明书.md
│   └── M2-影视刮削与编辑-详细设计.md
├── start.sh
└── README.md
```

---

## 快速开始

### 1. 环境要求

- macOS 12+（其他系统可用，功能受限）
- Python 3.10+
- Node.js 18+
- 可选：`ffprobe`（视频技术信息读取；未安装时该字段留空，不影响扫描与刮削）

```bash
# ffprobe 缺失时可安装
brew install ffmpeg
```

### 2. 安装依赖

```bash
# 后端
pip3 install -r backend/requirements.txt

# 前端
npm --prefix frontend install
```

### 3. 构建前端

```bash
npm --prefix frontend run build
```

后端会把 `frontend/dist` 作为静态目录挂载，构建完成后无需单独起前端服务。

### 4. 启动

```bash
./start.sh
```

打开 <http://127.0.0.1:8000/>。

`start.sh` 实际执行：

```bash
python3 -m uvicorn app:app --host 0.0.0.0 --port 8000 --timeout-keep-alive 75
```

- `--host 0.0.0.0`：允许局域网访问，同网段设备用 `http://<本机IP>:8000/` 打开
- `--timeout-keep-alive 75`：延长连接复用时间，避免移动端停留后复用失效连接导致 `Failed to fetch`

### 5. 前端开发模式（可选）

```bash
npm --prefix frontend run dev   # http://127.0.0.1:5173，接口走 Vite 代理
```

---

## 配置说明

所有配置在页面「设置」中修改，保存在 `~/.emby-media-manager/library.db`，不入库、不入仓库。

| 配置项 | 说明 |
|---|---|
| `netease_cookie` | 网易云 Cookie，填写后可获取高音质封面与更完整元数据；留空走公开接口 |
| `scraper_provider` | 音乐刮削源：`netease` / `qq` / `migu` |
| `organize_template` | 整理模板，默认 `{album_artist}/{album}/{track:02d} - {title}` |
| `collision_policy` | 重名策略：`skip` / `overwrite` / `rename` |
| `backup_enabled` | 整理前是否备份（刮削不再整文件备份） |
| `cover_download` / `lyrics_download` | 刮削时是否下载封面 / 歌词 |
| `emby_url` / `emby_api_key` / `emby_user_id` | Emby 服务器地址与凭据，用于测试连接与歌单同步 |
| `tmdb_api_key` | TMDB API Key，**留空时自动降级为内置 mock Provider**（仅用于走通流程，数据为示例） |
| `tmdb_language` / `tmdb_region` | 刮削语言与地区，默认 `zh-CN` / `CN` |
| `video_provider_order` | Provider 优先级，默认 `tmdb,imdb` |
| `omdb_api_key` | 可选，按 `imdb_id` 补评分与简介 |
| `generate_nfo` | 是否生成 NFO，默认开启 |
| `overwrite_artwork` | 是否允许覆盖已有图片 / NFO，默认关闭 |

### 获取 TMDB API Key

1. 注册 <https://www.themoviedb.org/> 账号
2. 进入 Settings → API，申请 Developer API Key
3. 填入设置中心「影视刮削」中的 TMDB API Key

---

## 数据存储

| 内容 | 位置 |
|---|---|
| 数据库 | `~/.emby-media-manager/library.db` |
| 备份 | `~/.emby-media-manager/backups/` |
| 封面缓存 | `~/.emby-media-manager/covers/` |
| 日志 | `~/.emby-media-manager/logs/` |
| ffprobe（可选） | `~/.emby-media-manager/bin/ffprobe` |

全部在用户目录下，删除仓库目录不会影响已建立的媒体库数据。

---

## 接口概览

完整接口见 `backend/app.py`，共 60+ 个端点。主要分组：

| 前缀 | 用途 |
|---|---|
| `GET /api/stats` `GET /api/sources` | 统计、数据源管理 |
| `GET /api/tracks` `PUT /api/tracks/*` | 曲目列表、播放、封面、批量修改、删除 |
| `POST /api/scrape/*` | 音乐刮削：搜索、详情、写入、批量、自动 |
| `POST /api/organize/*` | 整理预览、执行、空目录清理 |
| `GET /api/duplicates` | 重复曲目检测 |
| `GET/POST /api/playlists*` | 歌单与 Emby 同步 |
| `GET /api/movies` `GET /api/tv/shows` `GET /api/tv/shows/{id}/tree` | 影视列表与剧集树 |
| `GET /api/media/{id}` `PUT /api/media/{id}` | 影视详情与手动编辑 |
| `POST /api/media/{id}/refresh` `.../artwork/fill` `.../delete-files` | 单条刷新、补图、安全删除 |
| `GET /api/media/{id}/naming` `POST .../naming/apply` `.../naming/organize` | 命名预览、执行改名与目录整理 |
| `POST /api/scrape/video/*` | 影视刮削：搜索、详情、写入、自动 |
| `POST /api/ingest/v2/{id}/plan` `.../preview` `.../apply` | 下载整理 v2：生成计划、diff 预览、执行迁移 |
| `POST /api/tv/regroup` | 剧集重新归类 |
| `GET/PUT /api/settings` | 设置读写（密钥返回时脱敏） |

---

## 已知限制

- **下载整理按人工确认执行**：不做整库一键整理，逐个条目给出「源 → 目标」diff 后由你确认；首次使用建议先在少量文件上试跑，重要目录先备份
- **不做 DRM 解密**：不支持解锁 NCM / QMC 等加密音频，本项目只管理明文媒体文件
- **macOS 专属**：目录选择框通过 AppleScript 调用系统对话框，其他系统需手输路径
- **无认证**：应用面向可信局域网，开放到网络后同网段设备可调用全部接口（含删除、改设置）。如需公网访问请自行加反向代理与鉴权
- **刮削合规**：请遵守各数据源的服务条款与当地法律，仅用于个人媒体库整理

---

## 开发文档

- [影视模块需求规格说明书](docs/影视模块需求规格说明书.md) — 需求、范围、验收标准
- [M2 影视刮削与编辑详细设计](docs/M2-影视刮削与编辑-详细设计.md) — 架构、评分算法、字段映射、接口设计

---

## License

未指定许可证。如需开源请补充 `LICENSE`（如 MIT / Apache-2.0）。
