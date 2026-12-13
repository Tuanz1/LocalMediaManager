# 任务结果：主题曲音频下载补 Bangumi 别名查询兜底

工作目录：`/Users/ricklee/Documents/Workspace`
完成时间：2026-12-11

## 结论

- `backend/video_theme_audio.py` 新增 `_bangumi_queries(title_row, settings)`：先取 `media_themes` 里已落库的 Bangumi `external_id`（本机为 `400602`），失败再退回 `video_themes._bangumi_search()`；读取 Bangumi subject 的 infobox「别名」生成查询词，按 subject 缓存到 `video_themes.CACHE_DIR/audio_bgm_<subject_id>.json`。
- 查询词顺序改为三段兜底：`_tmdb_queries` → `_bangumi_queries` → `_jikan_queries`，Bangumi 命中后不再等 Jikan 超时。
- 真实节目 1981「葬送的芙莉莲」端到端**成功**：`downloaded=1`，`/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3` 落盘 2,342,562 字节（MPEG layer III, 192 kbps），`GET /api/media/1981/theme-audio/4` 返回 200 `audio/mpeg`。
- 请求耗时从失败时的 **19.3 秒**（Jikan 超时）降到 **3.9 秒**（其中搜索 2.6 秒、别名取回 1.1 秒）。
- `pytest tests` 全通过（**171 passed**，基线 168 + 新增 3 条），`py_compile` 与 `npm run build:web` 均通过。

## 改动文件

| 文件 | 改动 |
| --- | --- |
| `backend/video_theme_audio.py` | 从 `video_themes` 导入 `BGM_SUBJECTS_URL`；新增 `BGM_CACHE_PREFIX = "audio_bgm"`；新增 `_alias_values()` / `_stored_bangumi_id()` / `_searched_bangumi_id()` / `_bangumi_queries()`；`search_audio()` 改为 TMDB → Bangumi 别名 → Jikan 三段兜底 |
| `tests/test_video_theme_audio.py` | `FakeProvider` 增加 `_get_json`；新增 `BGM_SUBJECT` 样例；新增 3 条离线测试（别名列表提取 + 短名变体、字符串别名/无别名/网络异常、主流程兜底顺序） |

未改 `_tmdb_queries` / `_jikan_queries` / `_score_candidate` / `video_themes.py`。

## 关键实现说明

- **subject id 来源**：`SELECT external_id FROM media_themes WHERE title_id=? AND lower(source) LIKE '%bangumi%' AND external_id<>'' ORDER BY id LIMIT 1`。本机 1981 的 3 条主题曲记录 source 均为 `bangumi`、external_id 均为 `400602`。
- **无记录时的退路**：用 `title` / `original_title` 作为 keyword 调 `video_themes._bangumi_search()`（`filter.type=[2]`），取 `match_score` 最高且 ≥ 0.6 的候选 id。
- **别名解析**：infobox 里 key 含「别名」的条目，value 同时兼容 `"Sousou no Frieren"` 字符串与 `[{"v": "..."}, ...]` 列表；再用 `_query_variants()` 清洗（去发布组前缀/年份括号，冒号或 ` - ` 副标题剥成短名）。`name` / `name_cn` 也各生成一次（中文/日文搜不到但无害）。
- **实测生成的查询词**：`["Frieren: Beyond Journey's End", "Frieren", "Sousou no Frieren", "葬送的芙莉蓮", "葬送のフリーレン", "葬送的芙莉莲"]`。首个查询即命中，短名 `Frieren` 作为第二个候选词备用。
- **缓存**：`audio_bgm_<subject_id>.json`（复用 `video_themes._cache_get/_cache_set`，TTL 7 天）。缓存命中直接返回查询词，不再请求 Bangumi。
- **异常收敛**：`_bangumi_queries()` 整体 try/except，网络失败、字段缺失、无 subject 记录一律返回 `[]`，不抛异常、不影响主刮削；`_stored_bangumi_id()` 单独 try/except，库不可用时退回搜索路径。

## 验证命令与输出

### pytest（全量）

```
$ PYTHONPATH=backend python3.14 -m pytest tests -q
........................................................................ [ 42%]
........................................................................ [ 84%]
...........................                                              [100%]
171 passed in 0.87s
```

新增的 3 条测试单跑：

```
$ PYTHONPATH=backend python3.14 -m pytest tests/test_video_theme_audio.py -q
........                                                                 [100%]
8 passed in 0.14s
```

覆盖点：

1. `test_bangumi_queries_uses_stored_subject_aliases`：从 infobox「别名」列表提取 `Sousou no Frieren`、`Frieren: Beyond Journey's End`，并生成短名 `Frieren`；断言只请求 `/v0/subjects/400602`，且归一化后无重复。
2. `test_bangumi_queries_handles_string_alias_and_failures`：别名 value 为纯字符串时正常提取（`["Sousou no Frieren", "葬送のフリーレン"]`）；无别名 → `[]`；provider 抛异常 → `[]`；无记录且 Bangumi 搜索失败 → `[]`，均不抛异常。
3. `test_search_audio_tries_bangumi_before_jikan`：`_search_queries` 记录调用顺序，验证先 TMDB 查询词、后 Bangumi 查询词，Bangumi 命中后 `_jikan_queries` 完全未被调用。

### py_compile

```
$ python3.14 -m py_compile backend/video_theme_audio.py && echo COMPILE_OK
COMPILE_OK
```

### 前端构建（未改前端，确认无回归）

```
$ npm run build:web
vite v6.4.6 building for production...
✓ 32 modules transformed.
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-K2krpy3R.css  126.47 kB │ gzip:  23.87 kB
dist/assets/index-KdErbolB.js   495.13 kB │ gzip: 146.80 kB
✓ built in 655ms
```

### 后端重启（本次需要）

`start.sh` 用 `uvicorn app:app` 启动且**没有 `--reload`**，代码改动不会自动生效，故重启了一次（PID 94652 → 新进程）：

```
$ kill -TERM 94652
$ bash start.sh > /tmp/codebuddy-backend.log 2>&1
INFO:     Application startup complete.
INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)
$ curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/media/1981/themes
200
```

代理与 provider 每次请求都从 `get_settings()` 读取，无需改配置；`settings.video_proxy = http://127.0.0.1:7897` 保持原值。

重启过程有一波折，最终状态与复验如下（重要）：

- 第一次后台启动的实例在会话结束时被运行时以 SIGTERM 收掉（exit 143），端口 8000 短暂空窗，日志末尾可见 `Finished server process`。
- 随后重新执行 `./start.sh`，当前实例 PID 73685 正常监听 8000，`GET /api/media/1981/themes` 返回 200。
- 在新实例上复跑验收请求，确认运行的是修复后代码（命中了 `audio_bgm_400602.json` 缓存，未走 Jikan 超时路径）：

```
$ time curl -s -m 120 -X POST http://127.0.0.1:8000/api/media/1981/themes/audio \
    -H 'Content-Type: application/json' -d '{"force":true,"max_songs":1}'
HTTP 200
downloaded 1 skipped 0
[{'song': '勇者', 'path': '/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3',
  'status': 'downloaded', 'source': 'Sousou_no_Frieren_no_Mahou_-_Opening_Theme', 'score': 0.72}]
已下载 1 首；保存位置 /Volumes/Media4T/动漫/葬送的芙莉莲 (2023)
0.00s user 0.00s system 0% cpu 3.665 total
```

若该实例之后被环境回收，在项目根目录手动执行 `./start.sh` 即可恢复（无需再改代码）。日志：`/tmp/codebuddy-backend.log`。

补充：端口 8000 已被占用时重复执行 `./start.sh` 会以 exit 3 退出，日志里是 `[Errno 48] error while attempting to bind on address ('0.0.0.0', 8000)`，属正常现象，不影响已在跑的实例（本次即如此，PID 73685 一直在服务）。

## 端到端验证（真实网络 + 真实媒体目录）

环境：代理 `http://127.0.0.1:7897`；Bangumi / TMDB / TelevisionTunes 可达，Jikan 仍不通。
媒体：`media_titles.id=1981`，`title=葬送的芙莉莲`、`original_title=葬送のフリーレン`、`year=2023`、`media_type=tv`。

### 0. 改动前基线（复现问题）

```
$ time curl -s -m 180 -X POST http://127.0.0.1:8000/api/media/1981/themes/audio \
    -H 'Content-Type: application/json' -d '{"force":true,"max_songs":1}'
{"downloaded":0,"skipped":0,"items":[],
 "message":"TelevisionTunes 未找到匹配的主题曲",
 "status":{"media_id":1981,"count":0,"items":[...全部 exists:false]}}
0.00s user 0.02s system 21% cpu 19.347 total
```

19.3 秒里绝大部分是 `_jikan_queries()` 的连接超时。

### 1. Bangumi 别名可达性确认

```
$ curl -s --proxy http://127.0.0.1:7897 -H 'User-Agent: Mozilla/5.0 ...' \
    https://api.bgm.tv/v0/subjects/400602
name: 葬送のフリーレン
infobox 别名: [{"v":"Frieren: Beyond Journey's End"}, {"v":"Sousou no Frieren"}, {"v":"葬送的芙莉蓮"}]
```

### 2. `_bangumi_queries()` 真实网络输出

```
$ PYTHONPATH=. python3.14 -c "... m._bangumi_queries({'id':1981,...}, {'video_proxy':'http://127.0.0.1:7897'})"
["Frieren: Beyond Journey's End", "Frieren", "Sousou no Frieren", "葬送的芙莉蓮", "葬送のフリーレン", "葬送的芙莉莲"]
```

### 3. `search_audio()` 真实网络输出

```
$ PYTHONPATH=. python3.14 -c "... m.search_audio(row, {'video_proxy':...}, force=True)"
elapsed 2.6
0.72  Sousou no Frieren: ●● no Mahou | Opening Theme | https://televisiontunes.com/uploads/audio/Sousou_no_Frieren_no_Mahou_-_Opening_T...
0.72  Sousou no Frieren: ●● no Mahou | Opening - Extended | https://televisiontunes.com/uploads/audio/Sousou_no_Frieren_no_Mahou_-_Opening_-...
```

### 4. 下载接口（验收项）

```
$ time curl -s -m 180 -X POST http://127.0.0.1:8000/api/media/1981/themes/audio \
    -H 'Content-Type: application/json' -d '{"force":true,"max_songs":1}'
HTTP 200
0.00s user 0.00s system 1% cpu 3.863 total

{
  "downloaded": 1,
  "skipped": 0,
  "items": [{
    "song": "勇者",
    "path": "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3",
    "status": "downloaded",
    "source": "Sousou_no_Frieren_no_Mahou_-_Opening_Theme",
    "score": 0.72
  }],
  "message": "已下载 1 首；保存位置 /Volumes/Media4T/动漫/葬送的芙莉莲 (2023)",
  "status": {
    "media_id": 1981, "count": 1,
    "items": [{"id": 4, "kind": "op", "order_no": 1, "song": "勇者",
               "local_path": "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3",
               "audio_source": "televisiontunes",
               "audio_updated_at": "2026-12-11T22:23:42", "exists": true},
              {"id": 5, "kind": "op", "order_no": 2, "song": "晴る", "exists": false},
              {"id": 3, "kind": "ed", "order_no": 1, "song": "Anytime Anywhere", "exists": false}]
  }
}
```

### 5. 落盘文件校验

```
$ ls -l "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3"
-rw------- 1 ricklee staff 2342562 2026-12-11 22:23 .../theme.mp3
$ file "/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3"
...: Audio file with ID3 version 2.3.0, contains: MPEG ADTS, layer III, v1, 192 kbps, 44.1 kHz, Stereo
```

2,342,562 字节（> 50 KB 校验线），ID3v2.3 + MPEG layer III，可被 Emby 识别为播放音轨。

### 6. 播放接口校验（theme_id=4）

```
$ curl -s -o /tmp/theme_stream.mp3 -w 'HTTP %{http_code} type=%{content_type} size=%{size_download}\n' \
    http://127.0.0.1:8000/api/media/1981/theme-audio/4
HTTP 200 type=audio/mpeg size=2342562
```

### 7. 别名查询词缓存

```
$ ls -l ~/.emby-media-manager/cache/video_themes/audio_bgm_400602.json
-rw-r--r--  180  ...  audio_bgm_400602.json
$ cat .../audio_bgm_400602.json
{"_cached_at": 1796998982.98, "data": ["Frieren: Beyond Journey's End", "Frieren", "Sousou no Frieren", "葬送的芙莉蓮", "葬送のフリーレン", "葬送的芙莉莲"]}
```

后续下载同一节目直接命中缓存，不再请求 Bangumi。

## 未完成项 / 注意事项

1. **Jikan 仍不通**：`_jikan_queries()` 保留为第三段兜底，Bangumi 命中时不会触发；若某节目 Bangumi 也无别名，仍会耗约 19 秒等 Jikan 超时后返回空候选。需要根治得给 Jikan 加短超时或可关闭开关，超出本任务范围（任务书要求保持 `_jikan_queries` 行为不变）。
2. **只验证了 `max_songs=1`**：`theme-music/` 多首落盘仅由既有路径单测覆盖，未做真实多首下载验证。
3. **后端重启过**：因 `start.sh` 无 `--reload`，代码生效需重启；当前实例 PID 73685 运行的是修复后代码。若进程被环境回收，手动 `./start.sh` 即可，日志在 `/tmp/codebuddy-backend.log`。
4. 媒体目录写入 `theme.mp3` 后，`media_themes.id=4` 的 `local_path/audio_source/audio_updated_at` 已同步更新；其余两首（晴る / Anytime Anywhere）仍为未下载状态，符合 `max_songs=1` 预期。
