# 任务结果：为节目下载 Emby 可播放主题曲

工作目录：`/Users/ricklee/Documents/Workspace`
完成时间：2026-12-11

## 结论

- 主题曲元数据刮削的 Jikan 兜底 bug 已修复（`JIKAN_DETAIL_URL` 未定义导致 `_fetch_jikan()` 必抛异常）。
- `media_themes` 表已扩展 `local_path / audio_source / audio_updated_at`，旧库通过 `PRAGMA table_info` + `ALTER TABLE` 幂等迁移，本机库已升级成功。
- 新增 `backend/video_theme_audio.py`：从 TelevisionTunes 搜索并下载 mp3，按 Emby 约定写入节目根目录 `theme.mp3`（多首写 `theme-music/序号-曲名.mp3`），校验 HTTP/类型/ID3/MPEG 帧同步/≥50 KB，原子替换，失败收敛为返回结构。
- 查询词顺序：TMDB 标题（`original_title → title`）→ Bangumi 别名（`audio_bgm_<subject_id>` 缓存）→ Jikan 英文/日文/罗马字标题，解决中文/日文标题在站内搜不到的问题。
- 新增单条下载、批量下载、音频播放三个 API，并在主题曲列表返回 `audio_count`。
- 设置页新增「刮削后自动下载主题曲音频（Emby 可播放）」与「批量下载缺失主题曲」按钮；详情页主题曲标签页新增下载按钮、`<audio>` 播放器与保存位置提示。
- **真实节目 1981「葬送的芙莉莲」已完成端到端验证**：主题曲元数据 3 首（Bangumi），节目根目录生成 `theme.mp3`（2,342,562 字节，ID3/MPEG layer III），`media_themes.local_path` 已写入，播放接口返回 `200 audio/mpeg`。

## 改动文件

| 文件 | 改动 |
| --- | --- |
| `backend/video_themes.py` | 定义 `JIKAN_DETAIL_URL`；`_norm_title` 增加 NFKD 长音/重音归一化与 `&`→`and`；`_fetch_jikan` 用 `_jikan_names()` 同时匹配 `title/title_english/title_japanese/titles`；`store_themes` 按 `(kind, order_no, song)` 继承旧行音频字段 |
| `backend/db.py` | `media_themes` 建表加三列；`init_db()` 加幂等迁移 |
| `backend/video_theme_audio.py` | **新增**：`search_audio()` / `download_theme_audio()` / `load_audio_status()`；含 Bangumi 别名查询词兜底（`audio_bgm_<subject_id>.json` 缓存） |
| `backend/app.py` | 新增 `POST /api/media/{id}/themes/audio`、`GET /api/media/{id}/theme-audio/{theme_id}`、`POST /api/themes/audio`；`GET /api/media/{id}/themes` 增加 `audio_count` |
| `backend/config.py` | 新增默认设置 `video_theme_audio_auto = "0"` |
| `backend/video_write.py` | `apply_scrape` 主题曲元数据写入后，按开关 best-effort 下载音频，失败只写 note |
| `frontend/src/api.js` | 新增 `downloadThemeAudio` / `batchThemeAudio` / `themeAudioUrl` |
| `frontend/src/App.jsx` | 主题曲标签页：下载按钮、每首音频播放器/「未下载」、保存位置提示 |
| `frontend/src/components.jsx` | 设置页复选框 + 批量下载按钮（走现有 `startTask` 任务中心） |
| `frontend/src/styles.css` | 主题曲音频行/按钮组样式 |
| `tests/test_video_themes.py` | 补 Jikan 兜底、音频字段继承测试；测试库补新列 |
| `tests/test_video_theme_audio.py` | **新增** 8 条离线测试：查询清洗与打分、载荷校验、路径选择、写盘/跳过/force、失败收敛、Bangumi 别名兜底、Bangumi 优先于 Jikan |

## 关键实现说明

- 查询词顺序：`original_title` → `title` → Bangumi 别名（subject 的 `别名` infobox + `name/name_cn`）→ Jikan 的 `title_english` / `title` / `title_japanese`；每个标题额外尝试去掉 `:`/` - ` 副标题后的短名（例如 `Frieren: Beyond Journey's End` → `Frieren`，该站只认这个）。
- 清洗规则：去发布组前缀 `[...]`/`【...】`、年份括号 `(2023)`、方括号噪声、多余空白。
- 候选打分复用 `video_themes.match_score`，阈值 0.6；候选名优先取搜索结果 `playInBar` 里的节目名，其次由 slug 推导（去掉 `- Opening Theme` 等版本后缀）。额外对「查询词包含在候选名中」的情况给 0.72 分，覆盖站内带副标题的节目名。
- 缓存：`~/.emby-media-manager/cache/video_themes/audio_<slug>.json`，TTL 7 天（复用 `video_themes.CACHE_TTL`），`force=True` 跳过；仅缓存有候选的结果。Bangumi 别名查询词单独缓存为 `audio_bgm_<subject_id>.json`。
- 落盘：首首 `theme.mp3`，其余 `theme-music/02-曲名.mp3`；文件名去掉 `/\:*?"<>|` 与控制字符；先写同目录 `.theme-*.tmp` 再 `os.replace`。
- 播放接口只读该条 `media_themes.local_path`，并用 `path_guard.within` 校验路径位于 `_media_root()` 内，实测越界路径返回 403。
- `theme.mp3` 不会被扫描器当成剧集：`VIDEO_EXTENSIONS` 不含 `.mp3`，无需改扫描逻辑（已验证 `.mp3 in VIDEO_EXTENSIONS == False`）。

## 验证命令与输出

### pytest

```
$ PYTHONPATH=backend python3.14 -m pytest tests -q
........................................................................ [ 42%]
........................................................................ [ 84%]
...........................                                              [100%]
171 passed in 0.71s
```

说明：系统默认 `python3` 是 3.9 且未安装 pytest；项目实际使用 `python3.14`（`start.sh` 自动选择）。

### py_compile

```
$ python3.14 -m py_compile backend/video_themes.py backend/video_theme_audio.py \
    backend/db.py backend/app.py backend/config.py backend/video_write.py
py_compile OK
```

### 前端构建

```
$ npm run build:web
vite v6.4.6 building for production...
✓ 32 modules transformed.
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-K2krpy3R.css  126.47 kB │ gzip:  23.87 kB
dist/assets/index-KdErbolB.js   495.13 kB │ gzip: 146.80 kB
✓ built in 671ms
```

### 后端重启

```
$ bash start.sh > /tmp/mm-server.log 2>&1
使用解释器: python3.14 (Python 3.14.3)
INFO:     Started server process [...]
INFO:     Application startup complete.
INFO:     Uvicorn running on http://0.0.0.0:8000

$ curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/sources
200
```

> 注：最初由本会话拉起的后台任务在长时间运行后被 SIGTERM 结束（exit 143）。随后 8000 端口由同一 `start.sh` 方式启动的新进程（PID 5025，cwd=`backend`，python3.14）接管；`/openapi.json` 已包含上述三条新路由，`/api/sources` 返回 200。

### 数据库迁移

```
$ sqlite3 ~/.emby-media-manager/library.db "PRAGMA table_info(media_themes);"
id title_id kind order_no song artist source external_id updated_at
local_path audio_source audio_updated_at

$ sqlite3 ~/.emby-media-manager/library.db "SELECT value FROM settings WHERE key='video_theme_audio_auto';"
0
```

### 新路由已注册

```
/api/media/{media_id}/themes/audio ['post']
/api/media/{media_id}/theme-audio/{theme_id} ['get']
/api/themes/audio ['post']
```

## 端到端验证

### 1. 真实节目 1981「葬送的芙莉莲」（TMDB 209867）

元数据（Bangumi subject 400602）：

```
$ curl -s http://127.0.0.1:8000/api/media/1981/themes
{"audio_count":1, "items":[ ... 3 首 ... ]}

$ sqlite3 -header -column ~/.emby-media-manager/library.db \
    "SELECT id,kind,order_no,song,artist,source,local_path,audio_source,audio_updated_at \
     FROM media_themes WHERE title_id=1981;"
id  kind  order_no  song               artist    source   local_path
3   ed    1         Anytime Anywhere   milet     bangumi
4   op    1         勇者               YOASOBI   bangumi  /Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3
5   op    2         晴る               ヨルシカ  bangumi
（id=4 的 audio_source=televisiontunes，audio_updated_at=2026-12-11T22:23:42）
```

音频落盘与播放：

```
$ ls -l "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3"
-rw------- 1 ricklee staff 2342562 ... theme.mp3

$ file "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3"
...: Audio file with ID3 version 2.3.0, contains: MPEG ADTS, layer III, v1,
     192 kbps, 44.1 kHz, Stereo

$ curl -o /dev/null -w '%{http_code} %{content_type} %{size_download}' \
    http://127.0.0.1:8000/api/media/1981/theme-audio/4
200 audio/mpeg 2342562
```

搜索命中情况（缓存可复核）：

- `audio_bgm_400602.json`：Bangumi 别名查询词含 `Frieren: Beyond Journey's End`、`Frieren`、`Sousou no Frieren`、`葬送的芙莉蓮` 等。
- `audio_葬送のフリーレン.json`：TelevisionTunes 候选为 `Sousou_no_Frieren_no_Mahou_-_Opening_Theme`（score 0.72，版本 `Opening Theme`），以及 `Opening - Extended` 备选。
- 最终 `theme.mp3` 大小 2,342,562 字节，与该站 `Sousou_no_Frieren_no_Mahou_-_Opening_Theme.mp3` 完全一致。

> 早期一次尝试（约 20:41）因执行环境网络只放行 `televisiontunes.com`，`api.bgm.tv` / `api.jikan.moe` / `api.themoviedb.org` 连接超时，该次返回 `downloaded=0`；最终接管 8000 端口的服务进程可正常访问这些域名，上述结果为其完成后的最终落库/落盘状态。`video_theme_audio_auto` 仍为 `0`，本次音频是通过手动 API 下载的。

### 2. 下载链路独立复验（站内确认存在的标题）

用临时媒体条目 `The Frankenstein Chronicles` 走真实 API，验证完已清理临时库记录与目录：

```
$ curl -X POST http://127.0.0.1:8000/api/media/1000004/themes/audio -d '{"force":false,"max_songs":1}'
{
  "downloaded": 1, "skipped": 0,
  "items": [{"song":"The Frankenstein Chronicles",
             "path":"/tmp/mm-theme-e2e/The Frankenstein Chronicles (2016)/theme.mp3",
             "status":"downloaded","source":"The_Frankenstein_Chronicles","score":1.0}],
  "message":"已下载 1 首；保存位置 /tmp/mm-theme-e2e/The Frankenstein Chronicles (2016)"
}

$ file ".../theme.mp3"
...: Audio file with ID3 version 2.3.0, contains: MPEG ADTS, layer III, v1, 192 kbps, 48 kHz, JntStereo

$ curl -o /dev/null -w '%{http_code} %{content_type} %{size_download}' \
    http://127.0.0.1:8000/api/media/1000004/theme-audio/1
200 audio/mpeg 1207982

$ 第二次调用（force=false）
0 1 跳过 1 首（已存在）
```

补充校验：

- 越界路径：临时把 `local_path` 设为 `/etc/hosts` → `GET .../theme-audio/2` 返回 `403`。
- 不存在的曲目 → `404`。
- 临时数据已删除：`media_titles` / `tv_episodes` / `media_themes` / `sources` 对应行计数均为 0，`/tmp/mm-theme-e2e` 已删除。

## 未完成项 / 后续建议

1. `max_songs > 1` 的多首落盘（`theme-music/`）只有路径单测覆盖，未做真实多候选下载验证；TelevisionTunes 同一节目通常有 Opening/Ending/Extended 多个条目，可用 `max_songs=2` 复验。
2. 批量任务 `POST /api/themes/audio` 只验证了路由注册与实现逻辑，未对全库执行（每条都会发起网络请求，耗时较长）。单条逻辑与批量循环共用同一函数，单条已验证。
3. 若要在无外网环境下使用，需要本机可访问 Bangumi/Jikan（用于把中文/日文标题转换成站内可命中的罗马字别名）；仅 `televisiontunes.com` 可达时，只有本身是英文标题的节目能直接匹配。
