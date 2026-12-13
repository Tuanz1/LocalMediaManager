# 任务书：节目主题曲刮削（Bangumi 主源 + Jikan 兜底）

执行环境：`/Users/ricklee/Documents/Workspace`（FastAPI + SQLite + React）
交付要求：三项全部完成；改完必须跑 `npm run build:web`、`PYTHONPATH=backend python -m pytest tests -q`、`python -m py_compile`（改到的后端文件），并把结果摘要写入 `docs/tasks/themes-result.md`。

## 背景与数据源结论（务必先读）

- **TMDB 没有主题曲数据**：`videos` 只有 Trailer/Teaser/Clip/Featurette/Opening Credits，没有曲名与歌手，不要试图从 TMDB 拿。
- 主源选 **Bangumi（api.bgm.tv）**：动漫条目的关联条目里有「片头曲 / 片尾曲 / 主题歌 / 插入曲」音乐条目，免费无需 Key，中文名齐全。本机库 91 部节目里 88 部是动漫，覆盖最合适。
- 兜底源 **Jikan（api.jikan.moe）**：`GET /v4/anime/{mal_id}` 的 `theme.openings / theme.endings` 是字符串数组，形如 `OP1: "勇者" by YOASOBI`。
- **开工第一步先测网络**：在本机跑
  `python3 -c "import httpx;print(httpx.get('https://api.bgm.tv/v0/subjects/400602', headers={'User-Agent':'emby-media-manager/1.0'}, timeout=15, trust_env=False).status_code)"`
  对 `https://api.jikan.moe/v4/anime?q=frieren&limit=1` 同样测一次。把两个结果写进 `docs/tasks/themes-result.md` 顶部。
  - 若 Bangumi 不通而 Jikan 通 → 把 Jikan 设为默认源、Bangumi 作兜底；
  - 两个都不通 → 代码照做（含离线解析单测），并在摘要里明确写「当前网络不可达，功能待网络恢复后可用」。
  - 注意：**必须 `trust_env=False` 并且显式带 User-Agent**，Bangumi 会拒绝无 UA 请求。

---

## 任务 1：后端主题曲模块

### 1.1 新建 `backend/video_themes.py`

职责：给定 `media_title` 行，抓取主题曲列表并落库。

```python
DEFAULT_PROVIDER_ORDER = ("bangumi", "jikan")   # 可按上面网络实测结果调整

def fetch_themes(title_row, settings=None, force=False) -> dict:
    """返回 {"items": [...], "source": "bangumi"|"jikan", "matched": bool, "message": str}"""
```

要点：
- 复用 `video_providers.base.VideoProvider` 的 `_client()` / `_get_json()`（已处理 `video_proxy` 设置、UA、429/5xx 退避、`trust_env=False`），不要自己裸写 httpx。
- **匹配 Bangumi 条目**：`POST https://api.bgm.tv/v0/search/subjects?limit=10`，body `{"keyword": <original_title or title>, "filter": {"type": [2]}}`。打分规则：`name` / `name_cn` 与本地 `title`、`original_title` 的归一化相似度（去掉空白与标点、转小写）+ 年份一致加分（`date` 前四位），取最高分；低于 0.6 视为未匹配，**不要乱写别人的主题曲**。
- **取关联曲目**：`GET https://api.bgm.tv/v0/subjects/{id}/subjects`，遍历 `relation` 含「片头/OP」→ kind=`op`，含「片尾/ED」→ `ed`，含「插入/IN」→ `in`，含「主题歌」→ `theme`。其余关系忽略。
  - 每个关联条目再取 `GET /v0/subjects/{music_id}` 拿 `infobox`，从中取出「艺术家」（也可能叫「艺术家/歌手」）作为 `artist`；取不到就留空。
  - 同一 kind 内按 Bangumi 返回顺序编号 `order_no` 从 1 开始。
- **Jikan 兜底**：`GET /v4/anime?q=<original_title>&limit=5` 选 `mal_id`（比对 `title` / `title_english` / `title_japanese` + `year`），再 `GET /v4/anime/{mal_id}` 读 `theme.openings/endings`。用正则从 `OP1: "勇者" by YOASOBI` 解析出 `order_no`、`song`、`artist`；解析不到就整条塞进 `song`、artist 留空。
- **缓存**：命中结果写 `~/.emby-media-manager/cache/video_themes/<source>_<external_id>.json`（带 `_cached_at`，TTL 7 天，参照 `video_providers/cache.py` 的写法即可，不必复用它的 key 规则）。`force=True` 时跳过缓存直连。
- **失败必须收敛**：任何异常都捕获，返回 `matched=False` + `message`，**绝不能抛出**打断主刮削流程；超时统一 15s，总请求数上限 20。
- 另提供：
  - `store_themes(title_id, items, source, external_id)`：整体替换该 title 的主题曲（先 `DELETE` 再批量 `INSERT`，同事务）。
  - `load_themes(title_id)`：按 `kind`（op→ed→in→theme）与 `order_no` 排序返回。

### 1.2 建表（`backend/db.py`）

新增，`CREATE TABLE IF NOT EXISTS`，跟现有建表语句放在一起：

```sql
CREATE TABLE IF NOT EXISTS media_themes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id INTEGER NOT NULL,
    kind TEXT NOT NULL,              -- op / ed / in / theme
    order_no INTEGER NOT NULL DEFAULT 1,
    song TEXT NOT NULL DEFAULT '',
    artist TEXT NOT NULL DEFAULT '',
    source TEXT DEFAULT '',          -- bangumi / jikan / manual
    external_id TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_themes_title ON media_themes(title_id);
```
删除 `media_titles` 条目时要级联删掉对应主题曲（找到现有删除条目的 SQL 一并加 `DELETE FROM media_themes WHERE title_id=?`；若删除走的是目录回收函数，也补上）。

### 1.3 接入刮削流程（`backend/video_write.py::apply_scrape`）

- 在字段/图片/NFO 都写完之后（函数末尾、`refresh_lock` 前后均可）追加 best-effort 主题曲步骤：
  - 条件：`media_type in ('tv','movie')` 且 `settings.get("video_theme_scrape","1") == "1"`；
  - 已有主题曲且 `options.get("overwrite_themes")` 不为真时跳过（避免每次刮削都重打网络）；
  - 调用 `video_themes.fetch_themes(...)` + `store_themes(...)`，成功则往返回结果的 `notes`/`message` 里追加一句「主题曲 N 首」，失败只记一条 notes，**不改变整体成功状态**。
- 手动刮削入口（`app.py` 的 `POST /api/scrape/video/apply`）传 `overwrite_themes=True`：用户点「重新刮削」就应该重取。

### 1.4 API（`backend/app.py`）

```python
@app.get("/api/media/{media_id}/themes")        # -> {"items":[...], "source":..., "updated_at":...}
@app.post("/api/media/{media_id}/themes/scrape") # body {"force": true}，同步执行，返回同上 + message
@app.post("/api/themes/scrape")                  # body {"media_type":"tv","only_missing":true,"limit":0}
```
第三个是批量：用现有的 `manager.run(...)` 起后台任务，逐个 title 调用 `fetch_themes` + `store_themes`，`report(done=…, total=…, message=…)` 汇报进度，返回 `{"task_id": …}`。`only_missing=True` 时跳过已有主题曲的条目；单条失败不中断（累计 failed 数，最后在 message 里说明）。

### 1.5 设置项（`backend/config.py`）

`DEFAULT_SETTINGS` 增加：
```python
# 刮削影视时顺带抓主题曲（Bangumi/Jikan），失败不影响主刮削
"video_theme_scrape": "1",
```

---

## 任务 2：前端主题曲标签页

`frontend/src/api.js` 增加：
```js
mediaThemes: (id) => request(`/api/media/${id}/themes`),
scrapeMediaThemes: (id, body) => request(`/api/media/${id}/themes/scrape`, { method: 'POST', body }),
```

`frontend/src/App.jsx`：
1. 标签页数组增加 `['themes', '主题曲']`（仅 `!isMusic` 时出现，位置放在「演员」之后）。
2. 切到该标签时按 `detail.id` 拉 `/api/media/{id}/themes`（用 `useEffect` 依赖 `[videoDetailTab, detail?.id]`，只在 `videoDetailTab === 'themes'` 时请求），state 存 `themes` / `themesLoading`。
3. 渲染：
   - 顶部一行：左侧说明当前来源（`来源 Bangumi` / `来源 MAL` / `暂无数据`），右侧「刮削主题曲」按钮（有数据时文案为「重新刮削」）。点击调用 `scrapeMediaThemes(detail.id, {force: true})`，按钮转「刮削中…」，完成后刷新列表并 toast 结果。
   - 列表按 kind 分组渲染，每组一行小标题（`片头曲 / 片尾曲 / 插入曲 / 主题歌`），每条显示 `OP1`、`ED2` 这类序号徽标 + 歌名（主文案）+ 歌手（次文案）。
   - 空态：`暂无主题曲。动漫类节目可点「刮削主题曲」获取；真人剧暂无公开数据源。`
4. 右键菜单（约 2050 行）在「补齐艺术图」之后加一项「刮削主题曲」，走 `runMediaMenuAction`，行为：调用 `scrapeMediaThemes` 后 toast 结果（不弹窗）。

`frontend/src/styles.css`：新增 `.theme-list / .theme-group-title / .theme-item / .theme-tag`，配色只用现有主题变量（`--line / --field-bg / --text-2 / --muted` + 一个强调色），深浅主题都要可读；`.theme-tag` 是小圆角徽标（OP/ED 两色区分即可）。

---

## 任务 3：设置页开关

`frontend/src/components.jsx` 视频刮削设置分组（`checkField('lyrics_download', …)` 那一带属于音乐组，影视组在 `video_scrape_auto_apply` / `overwrite_artwork` 附近）增加一行：
```jsx
{checkField('video_theme_scrape', '刮削时一并获取主题曲')}
<span className="muted small">主题曲来自 Bangumi（动漫优先）/ MAL 兜底；抓取失败不会影响刮削结果。</span>
```

---

## 单元测试（`tests/test_video_themes.py`，新建）

全部离线，不要真联网：把 Bangumi 的 `subjects` 关联响应和 Jikan 的 `theme` 字段做成 fixture dict，用 monkeypatch 替换 `fetch` 层，断言：
1. Bangumi 关系文案「片头曲」「片尾曲」「插入曲」映射到 `op/ed/in`，顺序编号正确；
2. Jikan `OP1: "勇者" by YOASOBI` 能解析出 song=`勇者`、artist=`YOASOBI`、order=1；
3. 匹配分不足 0.6 时返回 `matched=False` 且不写库；
4. `store_themes` 重复写入是整体替换而非累加；
5. `load_themes` 排序为 op→ed→in→theme、同组按 order_no。

---

## 全局约束

- 只改上述文件（新增 `backend/video_themes.py`、`tests/test_video_themes.py`，修改 `db.py`、`app.py`、`config.py`、`video_write.py`、`api.js`、`App.jsx`、`components.jsx`、`styles.css`）。
- 主题曲抓取**永远是 best-effort**：不能因为网络失败让刮削任务失败、不能让加锁判定把它当必需项。
- 所有 SQL 参数化；外部 JSON 字段访问一律用 `.get()` 兜底。
- 完成后按顺序执行并把输出贴进 `docs/tasks/themes-result.md`：
  1. `curl` 网络实测（见开头）
  2. `cd /Users/ricklee/Documents/Workspace && npm run build:web`
  3. `cd /Users/ricklee/Documents/Workspace && PYTHONPATH=backend python -m pytest tests -q`
  4. `cd /Users/ricklee/Documents/Workspace && python -m py_compile backend/video_themes.py backend/db.py backend/app.py backend/video_write.py`
  5. 用库里真实条目跑一次 `fetch_themes`（例如任意一部动漫节目），把返回的曲目条数与前 3 条内容贴出来；若网络不通就贴异常原因。
- 摘要里必须写清：改了哪些文件、每处改了什么、验证输出、未完成项/风险。
