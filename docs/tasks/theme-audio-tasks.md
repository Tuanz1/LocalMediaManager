# 任务书：为节目下载 Emby 可播放的主题曲音频

工作目录：`/Users/ricklee/Documents/Workspace`

## 背景与既定结论（不要改方向）

- TMDB API **不提供可播放的主题曲音频**：它只有元数据与 `videos`（YouTube 链接，偶见 `Opening Credits` 类型），没有 mp3/m4a 音轨。所以**不要试图从 TMDB provider 拿主题曲音频**。
- Emby 官方约定：任意节目/电影目录下放 `theme.ext`（任意有效音频扩展，本项目统一用 `theme.mp3`），或建 `theme-music/` 子目录放多首；Emby 客户端会在浏览时播放。本机已有 48 个 `theme.mp3` 位于 `/Volumes/Media4T/动漫/<节目>/theme.mp3`，属于既有约定，不要改名或迁移。
- 音频来源采用 **TelevisionTunes**（Emby 自带 TV Theme Songs 插件同源，已验证可访问）：
  - 搜索：`GET https://televisiontunes.com/search?q=<标题>`，结果页里是与节目对应的 `/<Slug>.html` 链接；
  - 详情页里 `playInBar('/uploads/audio/<文件>.mp3', …)` 给出 mp3 路径，或 `href="/download.php?f=<Slug>"`；
  - 实测 `https://televisiontunes.com/uploads/audio/The%20Frankenstein%20Chronicles.mp3` 返回 `audio/mpeg`、约 1.2 MB。
  - 中文标题搜索通常无结果，必须用英文/罗马字标题：优先 TMDB `original_title` / `title`，再用 Jikan 的英文/日文标题兜底，去掉 `(年份)`、方括号等噪声。

现有基础：`backend/video_themes.py` 已经能从 Bangumi/Jikan 抓主题曲**名称**（`media_themes` 表），前端详情「主题曲」标签页已有展示和重新刮削按钮；但目前 `media_themes` 表是空的，且有一个明确 bug：`_fetch_jikan()` 引用了未定义的 `JIKAN_DETAIL_URL`，导致 Bangumi 失败时 Jikan 兜底必然抛异常。本次要在元数据基础上补上**真正可播放的音频文件**。

---

## 任务 1：修复元数据刮削 + 数据库扩展

1. `backend/video_themes.py`：定义 `JIKAN_DETAIL_URL = "https://api.jikan.moe/v4/anime"`（放在 `JIKAN_SEARCH_URL` 旁）。`_jikan_detail()` 拼接它。补一条单测：monkeypatch `_jikan_search`/`_jikan_detail`，确保 Bangumi 失败时 Jikan 路径能返回 `matched=True` 并解析出 OP/ED。
2. `backend/db.py` 的 `media_themes` 建表语句加三列：`local_path TEXT DEFAULT ''`、`audio_source TEXT DEFAULT ''`、`audio_updated_at TEXT DEFAULT ''`；同时加**幂等迁移**（建表后用 `PRAGMA table_info(media_themes)` 检查，缺列就 `ALTER TABLE ... ADD COLUMN`），保证已有库升级不报错。
3. `video_themes.load_themes()` 保持现有排序，返回的 dict 自然带上新列；`store_themes()` 整体替换时**不要**清掉仍有音频的曲目：改为按 `(kind, order_no, song)` 匹配旧行的 `local_path/audio_*` 并继承（若曲目名不变），避免重新刮元数据后音频路径丢失。若匹配不上则新行为空。

## 任务 2：新增音频下载模块 `backend/video_theme_audio.py`

对外函数：

```python
def search_audio(title_row, settings=None, force=False) -> list[dict]
def download_theme_audio(media_id, settings=None, force=False, max_songs=1) -> dict
def load_audio_status(media_id) -> dict
```

要求：

- 复用 `video_themes._provider(settings)`（内含代理/UA/退避）和 `match_score`，不要新写 HTTP 客户端。
- `search_audio`：
  - 查询词按 `original_title → title → Jikan 英文/日文标题` 顺序尝试；清洗掉 `(2019)`、`【…】`、方括号和常见发布组前缀；
  - 解析 `/search` 结果里所有 `/<Slug>.html`，从 slug 或页面 `<h1>` 得到候选名，用 `match_score` 打分，阈值 0.6；罗马字与英文大小写/长音差异要在 `_norm_title` 里归一化；
  - 缓存写 `~/.emby-media-manager/cache/video_themes/audio_<slug>.json`，TTL 7 天，与现有主题曲缓存同目录；`force=True` 跳过缓存。
- `download_theme_audio`：
  - 用 `video_artwork._media_root(media_type, media_id)` 得到节目根目录（该函数已处理 Season 子目录上溯）；
  - 第一首 OP（没有 OP 则第一首 ED/theme）保存为根目录下 `theme.mp3`；其余最多 `max_songs-1` 首保存到 `theme-music/` 下，文件名用「序号-曲名.mp3」并做文件系统安全化（去掉 `/\:*?"<>|`）；
  - 已存在目标文件且 `force=False` → 跳过，不重复下载；`force=True` → 原子替换（先写 `.tmp` 再 `os.replace`）；
  - 校验响应：HTTP 200、`content-type` 含 `audio` 或文件头含 `ID3`/MPEG 帧同步、字节数 ≥ 50 KB，否则视为失败并继续下一个候选；
  - 下载成功后把绝对路径写入对应 `media_themes.local_path`，`audio_source='televisiontunes'`，`audio_updated_at=now()`；按 `kind/order_no/song` 匹配行，匹不到就新增一条 `kind='op'`、`song` 用候选标题的记录；
  - 返回 `{"downloaded": n, "skipped": n, "items": [...], "message": str}`，任何网络/解析异常都要收敛成返回结构，**不能让失败影响主刮削**，且不得抛到 API 层。
- 所有 SQL 参数化；`theme.mp3` 不要被 `video_scanner` 当成剧集文件（先检查现有扩展名白名单，若已忽略则不用改）。

## 任务 3：接口与设置

1. `backend/app.py`：
   - 新增 `POST /api/media/{media_id}/themes/audio`，请求体 `{"force": bool = False, "max_songs": int = 1}`，调用 `download_theme_audio`；
   - 新增 `GET /api/media/{media_id}/theme-audio/{theme_id}`：只从该条目的 `local_path` 读文件，校验路径在媒体根目录内（防目录穿越），用 `FileResponse` 播放；
   - 扩展已有 `POST /api/themes/scrape` 的批量任务，或新增 `POST /api/themes/audio`，body `{"media_type": "tv", "only_missing": True, "limit": 0, "force": False}`，通过现有 `manager.run` 做成后台任务（与现有批量主题曲任务风格一致），`only_missing` 判断 `local_path` 是否为空或文件不存在；
   - `GET /api/media/{id}/themes` 返回值新增 `audio_count`（有 `local_path` 的条数）。
2. `backend/config.py` 新增默认设置 `video_theme_audio_auto = "0"`（默认关闭；开启后在 `video_write.apply_scrape` 主题曲元数据写入成功之后 best-effort 调一次 `download_theme_audio(media_id, force=False)`，失败只写 note，不影响刮削结果）。设置页文案：「刮削后自动下载主题曲音频（Emby 可播放）」。

## 任务 4：前端

1. `frontend/src/api.js` 加 `downloadThemeAudio(id, body)`、`batchThemeAudio(body)`、`themeAudioUrl(mediaId, themeId)`。
2. 节目详情「主题曲」标签页（`frontend/src/App.jsx` 的 `scrapeThemes` 附近）：
   - 每首曲目后加音频状态：有 `local_path` 显示可点播按钮（用 `<audio controls preload="none">` 指向 `themeAudioUrl`，或点击调用播放），没有则显示「未下载」；
   - 顶部加按钮「下载主题曲（Emby 可播放）」，调 `downloadThemeAudio`，完成后刷新主题曲列表；
   - 弹一个小提示说明保存位置：首次下载到节目根目录 `theme.mp3`，Emby 浏览时自动播放；多首要放在 `theme-music/`。
3. 设置页（`frontend/src/components.jsx` 的主题曲设置区）加上述 `video_theme_audio_auto` 复选框，以及一个「批量下载缺失主题曲」按钮，调 `batchThemeAudio({media_type:'tv', only_missing:true})` 并用现有 `startTask` 显示进度。

## 验收标准

- 在仓库根目录执行：`PYTHONPATH=backend python -m pytest tests -q`（必须全通过）、`python -m py_compile`（涉及的后端文件）、`npm run build:web`（必须通过）。
- 新增至少 4 条离线单测：Jikan 兜底、搜索词清洗与候选打分、下载结果校验（字节数/文件头）、`theme.mp3` 路径选择与不覆盖已有文件；网络调用一律 monkeypatch。
- **代码改完后先重启后端**（当前 8000 端口是旧进程，不重启新路由不存在）：停掉现有 uvicorn 后用 `bash start.sh > /tmp/mm-server.log 2>&1` 重新拉起，并用 `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/sources` 确认返回 200。
- 用现有真实节目做一次端到端验证（例如 TMDB ID 209867 葬送的芙莉莲，目录 `/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)`）：
  - 调 `POST /api/media/<id>/themes/scrape` 确认能拿到曲目名；
  - 调 `POST /api/media/<id>/themes/audio` 确认 `theme.mp3` 生成且 `file` 命令识别为音频、`media_themes.local_path` 已写入；
  - 若该站确实没有对应曲目，允许返回 `downloaded=0` 并在摘要里写明具体失败原因，但**必须**用一个站内确认存在的标题（如 `Frieren` 或 `The Frankenstein Chronicles`）额外验证下载链路本身可用。
- 结果摘要写到 `docs/tasks/theme-audio-result.md`，列出改动文件、验证命令输出、端到端结论与未完成项。
