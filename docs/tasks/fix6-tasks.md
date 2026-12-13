# 任务：六个 bug / 体验修复（刮削选项提示、下载整理认剧步进、锁定 UX、评分满分、右键菜单、任务中心详情跳转）

项目：`/Users/ricklee/Documents/Workspace`（FastAPI + SQLite + React18/Vite）
涉及文件（自行搜索确认，行号可能偏移）：
- 前端：`frontend/src/components.jsx`（ScrapeModal / SettingsModal）、`frontend/src/App.jsx`（详情头、右键菜单、任务完成刷新）、`frontend/src/IngestV2.jsx`（TvWorkbench 认剧步骤）、`frontend/src/styles.css`
- 后端：`backend/video_scrape.py`（`score_candidate`）、`backend/config.py`（默认设置）

---

## 1. 去掉「已按设置自动套用」提示

`components.jsx` ScrapeModal 的 `.tmm-fields-head` 里有：

```jsx
{autoApply && <span className="pref-hint">已按设置自动套用</span>}
```

- 删除这一行（`autoApply` 变量本身保留，它还控制默认勾选逻辑）。
- `.pref-hint` 若仅此一处使用，一并去掉对应样式；若别处仍在用则保留。

## 2. 下载整理：认剧环节选中候选后默认直接进入「对季」

`IngestV2.jsx` → `TvWorkbench`，步骤为 `认剧 → 对季 → …`（`steps` 变量）。
现在 step 0 里 `<SearchBox ... onPick={(cand) => setState({...})} />` 只写入标题/TMDB，用户还得手动点「下一步」。

- 选中候选 = 已确认剧集，默认自动前进到 step 1（对季）。
- 新增设置项控制这个默认行为：
  - `backend/config.py` 的 DEFAULTS 增加 `"ingest_auto_next_step": "1"`（默认开启即默认跳过）。
  - `components.jsx` SettingsModal 里用现有 `checkField` 增加一项：`{checkField('ingest_auto_next_step', '认剧选中候选后直接进入对季')}`，放在影视相关设置分组内。
  - `App.jsx` 渲染 `<IngestV2 ... settings={settings} />` 传下去；`IngestV2` 内部用 `settings.ingest_auto_next_step !== '0'` 判断。
- 行为细节：
  - 仅在 `step === 0`、且选中候选后自动 `setStep(1)`；其余步骤手选候选不动步骤。
  - 若当前条目没有本地季组（`groups.length === 0`），不自动跳（避免跳到空页）。
  - 用户从步骤条点回「认剧」重新换候选时，同样按该设置自动进入对季。
  - 自动跳转时给一行轻提示 `flash('已选中《标题》，进入对季')`。

## 3. 锁定 UX：把锁从标题里挪出来，并说明为什么没锁上

现状：`App.jsx` 详情头 `<h2>` 内联了 `.lock-toggle` 图标按钮，夹在标题前面，基线不齐；未锁时的原因只在 `title` 悬浮里。

- 把锁控件从 `<h2>` 里移出，放到 `.detail-head` 的右侧（`margin-left:auto`，与封面/标题块顶部对齐），做成 chip：
  - 已锁：`🔒 已锁定`，主题色
  - 未锁：`🔓 未锁定`，次要色
- 标题 `<h2>` 只留纯标题文本，不再含按钮，保证标题左缘对齐。
- 在副标题（年份 · 类型）下方加一行状态文案，仅在 `detail.locked` 或 `detail.lock_reason` 有值时显示：
  - 已锁：`已锁定 · ${lock_reason || '刮削完整'}`
  - 未锁：`未锁定 · ${lock_reason}`（例如「缺 3 集；分集剧照/NFO 覆盖率不足 90%」）
- 点击 chip 加锁失败时，不再只用 toast 弹错误：把后端返回的 `reason` 展示在这行状态文案里（红色/警示色），toast 只保留一句「未满足加锁条件」。
- 保持 `toggleLock` 的解锁二次确认逻辑不变。
- 新增样式：`.lock-chip`、`.lock-state`（在 `styles.css` 末尾追加，避免污染旧规则）。

## 4. 自动刮削评分「满分只有 75」的根因修复

`backend/video_scrape.py::score_candidate` 的权重是：标题 45 + 年份 20 + 地区 15 + IMDb ID 10 + 季数/合集 10 = 100。
但其中「IMDb ID 10」要求本地已有 imdb_id 且与候选一致，「季数 10」要求本地 season_count 已知；
本地新条目通常两者都没有，于是最高只能拿到 `45+20+15 = 80`，年份缺失时按 70/65 折算又会出现 75、78.6 这类诡异上限。

改法：**按「当前可用维度」的总权重折算到 100**（把现有的 `if not (ly and cy)` 特例升级为通用逻辑）：

```python
ceiling = 45.0                      # 标题必算
if ly and cy: ceiling += 20.0       # 年份可用
ceiling += 15.0                     # 地区/语言必算（最高档 15）
if local.get("imdb_id"): ceiling += 10.0    # 本地有 IMDb 才可能命中
if local.get("media_type") == "tv":
    if int(local.get("season_count") or 0): ceiling += 10.0
else:
    if cand.get("collection_id"): ceiling += 5.0
score = score * 100.0 / ceiling
```

- 结果 `min(100.0, score)`，保留一位小数。
- reasons 里把「年份缺失，按可用项折算」改成通用一句 `按可用维度折算`（仅当 ceiling < 100 时追加）。
- 目标：标题完全一致 + 年份一致 + 中文圈地区 且无 IMDb/季数信息时，分数为 **100**。
- 同步更新 `tests/` 里与评分相关的断言（若无相关用例，新增 3 条：满分可达 100、年份缺失仍可 100、标题不符分数显著下降）。运行 `python -m pytest tests -q` 必须全绿。

## 5. 右键菜单靠下条目展示不全

`App.jsx` 渲染 `.context-menu` 时用的是写死的估算：

```jsx
left: Math.max(8, Math.min(contextMenu.x, window.innerWidth - 240)),
top: Math.max(8, Math.min(contextMenu.y, window.innerHeight - 300)),
```

菜单实际有 10 项 + 2 条分隔线，高度超过 300px，靠下点击时下半截被裁掉。

- 用 `ref` 量真实宽高，`useLayoutEffect` 里计算位置后写入 state：
  - 水平：`x + w > innerWidth - 8` 时右对齐到 `x - w`，再夹到 `[8, innerWidth - w - 8]`
  - 垂直：`y + h > innerHeight - 8` 时翻到光标上方 `y - h`；放不下时夹到 `[8, innerHeight - h - 8]`
- 渲染前先 `visibility:hidden` 定位一次（避免第一帧闪在错误位置）。
- `.context-menu` 加 `max-height: calc(100vh - 16px); overflow: auto;` 兜底。

## 6. 任务中心：刮削时点别的条目，详情不跟着切换 / 有卡顿

根因在 `App.jsx` 的任务完成刷新 effect：

```jsx
const targetId = pendingMediaRef.current || detailRef.current?.id
...
if (targetId) await openTrack(targetId)
```

`afterTask` 会把刚刮削完的条目 id 塞进 `pendingMediaRef`。如果用户在任务结束那一刻已经点了别的条目，
这个 effect 会把详情**改回**刚刮削的那条；而 `loadBase()/loadTracks()` 的 await 又拖慢了切换，表现为「卡顿 + 跳不过去」。

- effect 开头记录 `const viewedId = detailRef.current?.id`。
- 只刷新「用户当前正在看的那一条」：
  - `const target = pendingMediaRef.current`
  - 若 `target && target === detailRef.current?.id` → 刷新该条详情；
  - 若 `target` 与当前查看的条目不同 → **不要** `openTrack(target)`，只刷新列表；
  - 若当前没有打开任何条目（`!detailRef.current`）→ 不打开详情。
- 每个 await 之后再校验一次 `detailRef.current?.id === viewedId`，用户已切走就立即 return，不再继续覆盖。
- 降低卡顿：把 `reloadTvTrees()` 与 `bumpMediaAssets()` 放到 `openTrack` 之后，并在任务完成刷新上加 250ms 防抖；
  连续多个任务完成只跑一次刷新。

---

## 验收标准（必须自己跑并在摘要里贴输出）

1. `cd /Users/ricklee/Documents/Workspace && npm run build:web` 通过。
2. `cd backend && python -m pytest tests -q` 全部通过（评分改动必须有对应用例）。
3. `python -m py_compile backend/video_scrape.py backend/config.py` 通过。
4. 残留检查：
   - `grep -n "已按设置自动套用" frontend/src/components.jsx` 无结果
   - `grep -n "innerHeight - 300" frontend/src/App.jsx` 无结果
   - `grep -n "ingest_auto_next_step" backend/config.py frontend/src/components.jsx frontend/src/IngestV2.jsx` 三处都有
5. 不新增前端依赖；不改数据库结构（本次不需要迁移）。

## 完成后写结果摘要

写入 `/Users/ricklee/Documents/Workspace/docs/tasks/fix6-result.md`：
- 每个需求改了哪些文件、关键 diff 片段
- 上述 5 项验收命令的实际输出
- 评分前后对比举例（同一个候选：改前 75 → 改后 100）
- 未完成项要明确写出来
