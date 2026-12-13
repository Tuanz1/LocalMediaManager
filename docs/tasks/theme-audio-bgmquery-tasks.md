# 任务书：主题曲音频下载补 Bangumi 别名查询兜底

工作目录：`/Users/ricklee/Documents/Workspace`

## 背景（已实测确认）

代理已恢复：系统代理 `http://127.0.0.1:7897`（mihomo），配置项 `settings.video_proxy` 已设为该地址。
实测各源经代理可达：Bangumi / TMDB / TelevisionTunes 均 200；**Jikan 仍不可达**（连接超时）。

真实节目验证结果（id=1981 葬送的芙莉莲，TMDB 209867）：
- 元数据刮削 `POST /api/media/1981/themes/scrape?force=true`：**成功**，Bangumi 匹配 3 首（勇者/YOASOBI、晴る/ヨルシカ、Anytime Anywhere/milet）。
- 音频下载 `POST /api/media/1981/themes/audio`：**失败**，`downloaded=0`、`TelevisionTunes 未找到匹配的主题曲`。

根因：`backend/video_theme_audio.py` 的查询词只有两条路径——`_tmdb_queries()`（本地 title / original_title，是中文「葬送的芙莉莲」和日文「葬送のフリーレン」）与 `_jikan_queries()`（依赖 Jikan，当前不通）。TelevisionTunes 只认罗马字标题，实测：
- `Sousou no Frieren` → 2 个结果（含 `Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html`）
- `Frieren` → 2 个结果
- `葬送のフリーレン` / `葬送的芙莉莲` → 0 个结果

而 Bangumi subject（id 400602）的 infobox「别名」字段里正好有可用查询词：
```
别名 = ["Frieren: Beyond Journey's End", "Sousou no Frieren", "葬送のフリーレン"]
```
Bangumi 详情接口（`GET https://api.bgm.tv/v0/subjects/400602`，带 UA）实测可达且返回上述别名。主题曲刮削时 `media_themes` 已存下 Bangumi 的 `external_id`（subject id），可据此取别名。

## 需求

在音频下载的查询词生成链路中，增加 **Bangumi 别名兜底**，使中文标题节目在 Jikan 不可达时也能下载主题曲。

### 1. 新增 `_bangumi_queries(title_row, settings)`

放在 `backend/video_theme_audio.py`，参考 `_jikan_queries()` 的写法：
- 找到该媒体已落库的 Bangumi 主题曲记录（`media_themes` 中 `title_id = 媒体id` 且 `source` 含 `bangumi`），取 `external_id` 作为 subject id；若无记录，退一步用 `video_themes` 的 Bangumi 搜索（keyword 用 title / original_title，filter type=[2]）找第一条匹配的 subject id。
- 调用 `GET {BGM_SUBJECTS_URL}/{subject_id}`（从 `video_themes` 导入该常量，或在此模块定义同值常量），带与 `video_themes` 一致的 UA（`provider._client()` 已带 UA）。
- 从返回的 `infobox` 中找 `key == "别名"` 的项，其 `value` 可能是字符串或 `[{"v": "..."}, ...]` 列表，两种都要兼容；逐个用 `_query_variants()` 清洗生成查询词。
- 用 `_query_variants()` 对 `name` / `name_cn` 也各生成一次（name_cn 是中文，通常搜不到，无害）。
- 去重、过滤空值；缓存到与主题曲相同的 `video_themes.CACHE_DIR`（key 形如 `audio_bgm_<subject_id>.json`，TTL 复用 `CACHE_TTL`），避免每次下载都请求 Bangumi。
- 任何异常（网络失败、字段缺失、无记录）一律返回空列表，不得抛出。

### 2. 调整查询词顺序

当前下载主流程（约 300 行）是：
```python
candidates = _search_queries(provider, _tmdb_queries(title_row), title_row)
if not candidates:
    candidates = _search_queries(provider, _jikan_queries(title_row, settings), title_row)
```
改为三段兜底（顺序）：
1. `_tmdb_queries(title_row)`（本地原标题，可能命中罗马字）
2. `_bangumi_queries(title_row, settings)`（**新增**，Bangumi 别名，最可靠的罗马字来源）
3. `_jikan_queries(title_row, settings)`（Jikan，网络不通时自动跳过）

注意：Jikan 不可达时 `_jikan_queries()` 目前会等待超时（实测约 20 秒）。为改善体验，把 Jikan 兜底放到最后，并在 Bangumi 已命中时直接跳过 Jikan（现有 `if not candidates` 逻辑天然满足）。

### 3. 单元测试

在 `tests/test_video_theme_audio.py` 增加至少 2 条离线测试（monkeypatch 网络函数，不依赖真实网络）：
- `_bangumi_queries()` 能从 infobox 的「别名」列表里提取 `Sousou no Frieren` 与 `Frieren: Beyond Journey's End`，并生成 `Frieren` 短名变体。
- 别名 value 为纯字符串、以及无别名/网络异常时返回空列表，不抛异常。
- 主流程在 TMDB 查询无结果时确实调用了 `_bangumi_queries()`（可 monkeypatch `_search_queries` 记录调用顺序）。

### 4. 验收标准（必须逐项执行并写入结果文件）

1. `PYTHONPATH=backend python3.14 -m pytest tests -q` 全通过（当前基线 168 passed）。
2. `python3.14 -m py_compile backend/video_theme_audio.py` 通过。
3. `npm run build:web` 通过（本任务未改前端，确认无回归即可）。
4. **端到端真实验证**（代理已就绪，必须做）：
   ```
   curl -s -m 120 -X POST http://127.0.0.1:8000/api/media/1981/themes/audio \
     -H 'Content-Type: application/json' -d '{"force":true,"max_songs":1}'
   ```
   期望：`downloaded=1`，`items[0].path` 指向
   `/Volumes/Media4T/动漫/葬送的芙莉莲 (2023)/theme.mp3`，文件存在且 >50KB。
   再用 `GET /api/media/1981/theme-audio/<theme_id>` 验证返回 200 `audio/mpeg`。
   **注意**：若八字路径含空格需正确引用；以上路径是示例，实际以媒体目录为准（可先查 `SELECT sample_path FROM media_titles WHERE id=1981`）。
5. 不需要重启后端（provider/settings 都是每次请求读取）；若重启须在结果中说明。
6. 结果写入 `docs/tasks/theme-audio-bgmquery-result.md`，含改动文件、验证命令与输出、端到端结果。

## 约束

- 只改 `backend/video_theme_audio.py` 和 `tests/test_video_theme_audio.py`（如确需共享常量可从 `video_themes` 导入，不要改 `video_themes.py` 的逻辑）。
- 任何网络失败都 best-effort 收敛，不影响主刮削。
- 不要删除或改写现有 `_tmdb_queries` / `_jikan_queries` / `_score_candidate` 的行为。
