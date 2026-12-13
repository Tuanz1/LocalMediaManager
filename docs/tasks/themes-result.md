# 节目主题曲刮削 —— 交付结果

## 1. 网络连通性实测（开工第一步）

按要求先测两个源（`trust_env=False` + 显式 `User-Agent`）：

```text
$ python3 -c "import httpx;print(httpx.get('https://api.bgm.tv/v0/subjects/400602', headers={'User-Agent':'emby-media-manager/1.0'}, timeout=15, trust_env=False).status_code)"
httpx.ConnectTimeout: timed out

$ python3 -c "import httpx;print(httpx.get('https://api.jikan.moe/v4/anime?q=frieren&limit=1', headers={'User-Agent':'emby-media-manager/1.0'}, timeout=15, trust_env=False).status_code)"
httpx.ConnectTimeout: timed out
```

curl 复测：

```text
$ curl -m 15 -H "User-Agent: emby-media-manager/1.0" https://api.bgm.tv/v0/subjects/400602
curl: (56) CONNECT tunnel failed, response 502
$ curl -m 15 --noproxy '*' -H "User-Agent: emby-media-manager/1.0" https://api.bgm.tv/v0/subjects/400602
curl: (28) Connection timed out after 15002 milliseconds
```

**结论：当前环境网络不可达（api.bgm.tv 与 api.jikan.moe 均不通，直连超时、代理返回 502），功能待网络恢复后可用。** 按任务书约定：代码照做（含离线解析单测），并在本摘要明确标注。

---

## 2. 改动文件清单

| 文件 | 改动 |
| --- | --- |
| `backend/video_themes.py`（新增） | 主题曲刮削模块：Bangumi 主源 + Jikan 兜底、7 天磁盘缓存、`fetch_themes`/`store_themes`/`load_themes`、失败收敛 |
| `backend/db.py` | 新增 `media_themes` 表 + `idx_media_themes_title` 索引 |
| `backend/config.py` | `DEFAULT_SETTINGS` 增加 `video_theme_scrape: "1"` |
| `backend/video_write.py` | `apply_scrape` 末尾追加 best-effort 主题曲步骤，结果增加 `notes` |
| `backend/app.py` | 新增 3 个 API、`overwrite_themes=True`、删除级联补 `media_themes` |
| `backend/media_actions.py` | 删除条目时级联删除主题曲 |
| `backend/video_duplicates.py` | 删除重复条目时级联删除主题曲 |
| `backend/media_roots.py` | 删除根目录（purge）时级联删除主题曲 |
| `tests/test_video_themes.py`（新增） | 5 个离线单测 |
| `frontend/src/api.js` | 增加 `mediaThemes` / `scrapeMediaThemes` |
| `frontend/src/App.jsx` | 详情页「主题曲」标签页 + 右键菜单项 + 状态与 useEffect |
| `frontend/src/components.jsx` | 视频刮削设置组新增「刮削时一并获取主题曲」开关 |
| `frontend/src/styles.css` | 新增 `.theme-list/.theme-group-title/.theme-item/.theme-tag` 等样式 |

---

## 3. 后端实现要点

### 3.1 `video_themes.py`

- `fetch_themes(title_row, settings=None, force=False)` 返回
  `{"items": [...], "source": "bangumi"|"jikan"|"", "external_id": str, "matched": bool, "message": str}`。
- 复用 `video_providers.base.VideoProvider` 的 `_client()`/`_get_json()`（代理、UA、429/5xx 退避、`trust_env=False`）。
- Bangumi 匹配：`POST /v0/search/subjects?limit=10`，body `{"keyword": original_title|title, "filter": {"type": [2]}}`；归一化相似度 + 年份一致加分，阈值 0.6；取关联 `/v0/subjects/{id}/subjects` 按 relation 映射 op/ed/in/theme，逐个 `/v0/subjects/{music_id}` 取 infobox 的「艺术家/歌手」。
- Jikan 兜底：`/v4/anime?q=...&limit=5` 匹配 `mal_id`，再 `/v4/anime/{mal_id}` 读 `theme.openings/endings`，正则解析 `OP1: "勇者" by YOASOBI`。
- 缓存：`~/.emby-media-manager/cache/video_themes/<source>_<external_id>.json`，TTL 7 天；`force=True` 跳过。
- 失败收敛：所有异常 `matched=False + message`，不抛出；请求数上限 20，单请求超时 15s。
- `store_themes`（先 DELETE 后批量 INSERT 同事务）、`load_themes`（op→ed→in→theme、同组按 order_no）。

### 3.2 建表与删除级联

`media_themes` 表按任务书 SQL 新增；`media_titles` 被删除的 4 处（`media_actions.delete_title_media`、`video_duplicates.delete_titles`、`media_roots.unregister_root`、`app.py delete_source`）均补上 `DELETE FROM media_themes WHERE title_id=?`。

### 3.3 `apply_scrape` 接入

字段/图片/NFO 写完后、`refresh_lock` 之后追加：条件 `media_type in ('tv','movie')` 且 `video_theme_scrape=="1"`；已有主题曲且非 `overwrite_themes` 则跳过；成功往 `notes` 追加「主题曲 N 首」，失败只记 notes，不改变整体成功状态。手动刮削入口 `POST /api/scrape/video/apply` 固定传 `overwrite_themes=True`。

### 3.4 API

- `GET /api/media/{media_id}/themes` → `{"items":[...], "source":..., "updated_at":...}`
- `POST /api/media/{media_id}/themes/scrape`（body `{"force": true}`，同步执行）
- `POST /api/themes/scrape`（body `{"media_type":"tv","only_missing":true,"limit":0}`，后台任务，返回 `{"task_id": ...}`）

---

## 4. 验证输出

### 4.1 前端构建

```text
$ npm run build:web
✓ 32 modules transformed.
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-hg0SthG4.css  126.18 kB │ gzip:  23.83 kB
dist/assets/index-tYykyyka.js   493.32 kB │ gzip: 146.24 kB
✓ built in 693ms
```

### 4.2 后端单测

```text
$ PYTHONPATH=backend python -m pytest tests -q
161 passed in 1.00s
```

新增 `tests/test_video_themes.py` 单独跑：

```text
$ PYTHONPATH=backend python -m pytest tests/test_video_themes.py -q
5 passed in 0.11s
```

### 4.3 py_compile

```text
$ python -m py_compile backend/video_themes.py backend/db.py backend/app.py backend/video_write.py
（无输出，退出码 0）
```

### 4.4 真实条目实测（《葬送的芙莉莲》 id=1981）

```text
title: 葬送的芙莉莲 | original: 葬送のフリーレン | year: 2023
matched: False
source:
items: 0
message: jikan: themes 请求失败：timed out
```

网络不可达，`fetch_themes` 正确收敛为 `matched=False`，未抛出、未影响其它流程。

---

## 5. 未完成项 / 风险

- **网络不可达**：当前环境 api.bgm.tv / api.jikan.moe 均无法直连（代理 502、直连超时），主题曲抓取目前无法真实验证成功路径，待网络恢复后可用。离线解析与匹配/落库逻辑已由单测覆盖。
- 真实抓取成功路径（Bangumi 关联条目、Jikan theme 字段）仅依据任务书约定的 API 结构实现，未能在真机上抓取样本核对字段名，恢复网络后建议跑一次 `fetch_themes` 复核。
- `match_score` 的年份加分幅度（+0.15）为自行设定，阈值 0.6 按任务书执行。
