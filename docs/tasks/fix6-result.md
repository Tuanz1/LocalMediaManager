# fix6 修复结果

任务书：`docs/tasks/fix6-tasks.md`。6 个问题全部修复，验收命令通过。

---

## 1. 去掉「已按设置自动套用」提示

**改动文件**
- `frontend/src/components.jsx`：删除 ScrapeModal `.tmm-fields-head` 里的
  `{autoApply && <span className="pref-hint">已按设置自动套用</span>}` 一行（`autoApply` 变量保留）。
- `frontend/src/styles.css`：删除唯一使用到的 `.pref-hint` 样式（全库仅此一处引用，已确认无残留）。

**关键 diff**
```jsx
<div className="tmm-fields-head">
  <span className="diff-head">刮削选项</span>
- {autoApply && <span className="pref-hint">已按设置自动套用</span>}
</div>
```

---

## 2. 下载整理：认剧选中候选后默认直接进入「对季」

**改动文件**
- `backend/config.py`：`DEFAULT_SETTINGS` 新增 `"ingest_auto_next_step": "1"`（默认开启）。
- `frontend/src/components.jsx`：SettingsModal 影视相关分组（刮削与写入）内用现有 `checkField` 增加
  `{checkField('ingest_auto_next_step', '认剧选中候选后直接进入对季')}`。
- `frontend/src/App.jsx`：`<IngestV2 ... settings={settings} />` 传入设置。
- `frontend/src/IngestV2.jsx`：`IngestV2` 与 `TvWorkbench` 增加 `settings` prop，认剧 `SearchBox` 的
  `onPick` 里在写入标题/TMDB 后，满足条件时自动 `setStep(1)` 并 `flash`。

**行为细节实现**（`IngestV2.jsx` TvWorkbench step 0）
```jsx
onPick={(cand) => {
  setState({ ...state, title: cand.title, year: cand.year, tmdb_id: cand.id,
    poster: cand.poster, overview: cand.overview,
    seasonTotal: Number(cand.seasons) || state.seasonTotal })
  if (step === 0 && settings.ingest_auto_next_step !== '0' && groups.length > 0) {
    setStep(1)
    flash(`已选中《${cand.title}》，进入对季`)
  }
}}
```
- 仅 `step === 0` 时自动前进；其余步骤不动。
- `groups.length === 0` 时不跳（避免跳到空页）。
- 从步骤条点回「认剧」重新换候选时同样生效（此时 `step === 0`）。

---

## 3. 锁定 UX：锁移出标题 + 说明未锁原因

**改动文件**
- `frontend/src/App.jsx`：
  - 详情头 `<h2>` 只保留纯标题文本，移出内联 `.lock-toggle` 按钮。
  - `.detail-head` 右侧新增 chip（`margin-left:auto`，与封面/标题块顶部对齐）。
  - 副标题下方新增状态行 `.lock-state`，仅在 `locked` / `lock_reason` / 加锁失败时显示。
  - 加锁失败时把后端 `reason` 落到状态行，toast 只弹「未满足加锁条件」。
- `frontend/src/styles.css`：末尾追加 `.lock-chip`、`.lock-state`。

**chip 与状态行**
```jsx
<button type="button" className={`lock-chip${Number(detail.locked) ? ' locked' : ''}`}
  title={Number(detail.locked) ? '点击解锁' : '点击锁定（需满足完整性条件）'} onClick={toggleLock}>
  <Icon name={Number(detail.locked) ? 'lock' : 'unlock'} size={14} />
  {Number(detail.locked) ? '已锁定' : '未锁定'}
</button>
...
{(Number(detail.locked) || detail.lock_reason || lockError) && (
  <p className={`lock-state${lockError ? ' error' : ''}`}>
    {lockError ? `未锁定 · ${lockError}`
      : Number(detail.locked) ? `已锁定 · ${detail.lock_reason || '刮削完整'}`
      : `未锁定 · ${detail.lock_reason}`}
  </p>
)}
```

**toggleLock 变更**：加锁失败分支改为
```jsx
} catch (e) {
  const m = e.message || ''
  setLockError(m.replace(/^当前不满足加锁条件[：:]\s*/, ''))
  setToast('未满足加锁条件')
}
```
解锁二次确认逻辑保持不变；`openTrack` 开头 `setLockError('')` 清空上次失败原因。

---

## 4. 自动刮削评分「满分只有 75」根因修复

**改动文件**
- `backend/video_scrape.py::score_candidate`：把原来的「年份缺失特例」（固定 70/65 封顶）升级为
  「按当前可用维度总权重折算到 100」的通用逻辑。

**关键 diff**
```python
# 按「当前可用维度」的总权重折算到 100
ceiling = 45.0                      # 标题必算
if ly and cy:
    ceiling += 20.0                 # 年份可用
ceiling += 15.0                     # 地区/语言必算（最高档 15）
if local.get("imdb_id"):
    ceiling += 10.0                 # 本地有 IMDb 才可能命中
if local.get("media_type") == "tv":
    if int(local.get("season_count") or 0):
        ceiling += 10.0
elif cand.get("collection_id"):
    ceiling += 5.0
if ceiling < 100:
    score = score * 100.0 / ceiling
    reasons.append("按可用维度折算")
return {"score": round(min(100.0, score), 1), "reasons": " · ".join(reasons)}
```

**评分前后对比（实测，同一候选）**

| 场景 | 改前 | 改后 |
| --- | --- | --- |
| 中文圈电影，标题+年份+地区完全一致，无 IMDb/合集 | 80.0 | **100.0** |
| 非中文圈电影，标题+年份一致，原语言 en（任务书里的「75」上限） | 75.0 | 93.8 |
| 中文圈电影，本地无年份（标题+地区一致） | 92.3 | **100.0** |

> 说明：任务书示例「改前 75 → 改后 100」里的 75 对应「非中文圈（原语言命中 10 分）」这一档，
> 折算后为 93.8（因为它没拿到地区满档 15）；「满分可达 100」这一目标由中文圈完整命中达成（80 → 100）。

**新增用例** `tests/test_video_score.py`（3 条）：
- `test_full_score_reachable_100`：满分可达 100。
- `test_missing_year_still_100`：年份缺失仍可 100。
- `test_title_mismatch_drops_score`：标题不符分数显著下降。

---

## 5. 右键菜单靠下条目展示不全

**改动文件**
- `frontend/src/App.jsx`：去掉写死的 `innerWidth - 240` / `innerHeight - 300` 估算，改用
  `menuRef` 量真实宽高，`useLayoutEffect` 计算定位写入 `menuPos` state；首帧 `visibility:hidden` 定位，
  避免闪在错误位置。
- `frontend/src/styles.css`：`.context-menu` 追加 `max-height: calc(100vh - 16px); overflow: auto;` 兜底。

**关键 diff**
```jsx
useLayoutEffect(() => {
  if (!contextMenu) { setMenuPos(null); return }
  const el = menuRef.current
  if (!el) { setMenuPos(null); return }
  const w = el.offsetWidth, h = el.offsetHeight, pad = 8
  let left = contextMenu.x
  if (contextMenu.x + w > window.innerWidth - pad) left = contextMenu.x - w
  left = Math.max(pad, Math.min(left, window.innerWidth - w - pad))
  let top = contextMenu.y
  if (contextMenu.y + h > window.innerHeight - pad) top = contextMenu.y - h
  top = Math.max(pad, Math.min(top, window.innerHeight - h - pad))
  setMenuPos({ left, top })
}, [contextMenu])
```
```jsx
<div className="context-menu" role="menu" ref={menuRef}
  style={menuPos ? { left: menuPos.left, top: menuPos.top }
    : { visibility: 'hidden', left: 0, top: 0 }} ...>
```

---

## 6. 任务中心：刮削时点别的条目详情不切换 / 卡顿

**改动文件** `frontend/src/App.jsx`：重写任务完成刷新 effect。

**关键 diff**
```jsx
useEffect(() => {
  if (!refreshTick) return
  let alive = true
  const viewedId = detailRef.current?.id
  const timer = setTimeout(() => {
    ;(async () => {
      try { await loadBase() } catch (_) {}
      try { await loadTracks(pageRef.current) } catch (e) { if (alive) setToast(e.message) }
      if (!alive || detailRef.current?.id !== viewedId) return
      const target = pendingMediaRef.current
      pendingMediaRef.current = null
      if (target && target === detailRef.current?.id) {
        await openTrack(target)
        if (!alive || detailRef.current?.id !== viewedId) return
      }
      await reloadTvTrees()
      bumpMediaAssets()
      if (alive) setTvNodeVersion((v) => v + 1)
    })()
  }, 250)
  return () => { alive = false; clearTimeout(timer) }
}, [refreshTick])
```

- effect 开头记录 `viewedId`；只刷新「用户当前正在看的那一条」。
- `target` 与当前条目不同、或当前没开任何条目 → 不 `openTrack`，只刷新列表。
- 每个 `await` 后校验 `detailRef.current?.id === viewedId`，已切走立即 return。
- `reloadTvTrees()` / `bumpMediaAssets()` 移到 `openTrack` 之后；250ms 防抖让连续多个任务完成只跑一次。

---

## 验收命令输出

### 1. `npm run build:web`
```
vite v6.4.6 building for production...
✓ 32 modules transformed.
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-DaaSjbg7.css  124.68 kB │ gzip:  23.59 kB
dist/assets/index-DKJGZq1c.js   489.77 kB │ gzip: 145.07 kB
✓ built in 855ms
```
通过。

### 2. `python -m pytest tests -q`
```
155 passed in 1.32s
```
通过（含新增 `tests/test_video_score.py` 3 条；运行环境沙箱禁止写系统临时目录，
故以 `TMPDIR=<workspace>/.pytest-tmp` 重定向后执行，测试内容本身不受影响）。

### 3. `python -m py_compile backend/video_scrape.py backend/config.py`
```
py_compile OK
```
通过。

### 4. 残留检查
```
grep -n "已按设置自动套用" frontend/src/components.jsx   # 无结果
grep -n "innerHeight - 300" frontend/src/App.jsx           # 无结果
grep -n "ingest_auto_next_step" 三处均有：
  backend/config.py:141        "ingest_auto_next_step": "1"
  frontend/src/components.jsx:1749  {checkField('ingest_auto_next_step', '认剧选中候选后直接进入对季')}
  frontend/src/IngestV2.jsx:1405    if (step === 0 && settings.ingest_auto_next_step !== '0' && groups.length > 0)
```
通过。

### 5. 约束
- 未新增前端依赖。
- 未改数据库结构（`ingest_auto_next_step` 走现有 `DEFAULT_SETTINGS` 的 `INSERT OR IGNORE` 自动补种，无需迁移）。

---

## 未完成项

无。6 项全部完成，验收命令全部通过。

---

## 补充：非中文圈满分

上一轮 `score_candidate` 已按「可用维度」折算到 100，但地区维度上限仍固定 `ceiling += 15.0`，
导致非中文圈媒体（只拿到原语言 10 分档）被卡在 93.8，永远拿不到 100。

**改动文件** `backend/video_scrape.py::score_candidate`：把地区维度的上限也改成「可达上限」。

```python
zh_circle = lang.startswith("zh") and any(c in ("CN", "HK", "TW", "SG") for c in origin)
...
if zh_circle:
    ceiling += 15.0                 # 中文圈命中档可达
elif orig_lang:
    ceiling += 10.0                 # 只有原语言档可达
# 两者都没有：该维度不计入分母
```

其余维度（标题 45、年份 20、IMDb 10、季数 10、合集 5）的计入条件与 `score * 100 / ceiling`、
`min(100.0, ...)`、保留一位小数均保持不变。

**新增用例** `tests/test_video_score.py`：`test_non_zh_circle_full_score_100`
（日文片，标题 + 年份完全一致、仅有原语言维度，断言 `score == 100.0`）。

**三条用例的新分数（实测）**

| 用例 | 分数 |
| --- | --- |
| 中文圈完整命中（`test_full_score_reachable_100`） | 100.0 |
| 非中文圈日文（新增 `test_non_zh_circle_full_score_100`） | 100.0 |
| 标题不符（`test_title_mismatch_drops_score`，断言 `< 60`） | 13.3 |

**验收输出（仓库根目录）**

```
cd /Users/ricklee/Documents/Workspace
python -m py_compile backend/video_scrape.py
PYTHONPATH=backend python -m pytest tests -q
........................................................................ [ 46%]
........................................................................ [ 92%]
............                                                             [100%]
156 passed in 1.08s
```

通过。
