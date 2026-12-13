# 刮削弹窗（ScrapeModal）界面改造结果摘要

## 改动文件

仅改动以下两个前端文件，未触碰 backend 任何文件，也未引入新依赖：

- `frontend/src/components.jsx`
- `frontend/src/styles.css`

## 每处改动要点

### 需求 1：删除标题节目名与 `.tmm-source` 行
- 弹窗标题由 `搜索节目/电影 · 标题` 改为 `搜索节目` / `搜索电影`。
- 删除 `<div className="tmm-source">`（原显示 `sample_path / media_key`）。
- `styles.css` 删除 `.tmm-source` 规则，搜索栏现在紧跟标题下方。

### 需求 2：`刮削以下内容` → `刮削选项`，默认全部展示
- 标题文字改为「刮削选项」。
- 标签区改为始终按固定清单 `VIDEO_SCRAPE_FIELDS` + `VIDEO_SCRAPE_IMAGES` 渲染全部字段与图片选项，不再依赖 `diff?.fields / diff?.images` 到达。
- 差异未返回时选项 `disabled`（`opacity:.45`、`cursor:not-allowed`，半透明不可点）；差异返回后用 `diffFieldMap` 按 key 回填 `当前值 → 新值` 的 `title` 与 `locked` 态，并解除禁用。
- 选中状态 `fieldSel` / `imageSel` 仍按 key 管理，初始化逻辑不变（仍由 `pickCandidate` 详情返回后回填）。

### 需求 3：`剧集目录已就绪` → 独立「剧集情况」行
- 从 `tmm-tvinfo` 移除 `pref-ready` span（及 `.tmm-tvinfo .pref-ready` 样式）。
- 新增独立一行 `.tmm-epstatus`（位于详情头部/剧集信息之下、演员表之前），格式 `剧集情况：<文案>` + 同一行右侧「比较」按钮。
- 文案三态：获取中 `获取中...`；已获取给出匹配结论（`本地 N 集 · 在线 N 集 · 已匹配 N 集`，`remote_only` 非空追加 `· 本地缺失 N 集`，`local_only` 非空追加 `· 在线缺失 N 集`）；失败 `获取失败，重新选择候选可重试`。
- 比较按钮仅 `ready` 时可点，其余状态 `disabled` 并用 `title` 说明原因。
- 预取逻辑改为有状态三态 `compareState[key] = 'idle'|'loading'|'ready'|'error'`，数据仍缓存于 `compareCacheRef`，切换候选互不覆盖；失败后重选候选可重试。

### 需求 4：整体布局重排
- `.tmm-searchbar` 移入 `.tmm-main`，采用 CSS Grid 区域布局（`search / results / detail`）。
- `.tmm-main` 两列 `minmax(0,.95fr) minmax(0,1.05fr)`、行 `auto minmax(0,1fr)`、`height: min(440px, 54vh)`，详情面板跨两行更高。
- 语言下拉缩到 86px、字号 11px、padding 收窄；搜索输入框 `flex:1;min-width:0`；搜索按钮 `flex:none`（与结果列表右缘同列对齐）。
- `.tmm-results` 保持 `overflow:auto` + sticky 表头，吃满剩余高度（`minmax(0,1fr)`）。
- `.tmm-detail` 保持 `flex` 纵向 + `overflow:hidden`，内部详情区可滚动。
- 移动端（`max-width:720px`）改单列：`grid-template-columns: minmax(0,1fr); grid-template-rows: auto auto auto; grid-template-areas: "search" "results" "detail"; height:auto`。

## `npm run build:web` 实际输出尾部

```
vite v6.4.6 building for production...
transforming...
✓ 32 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   2.71 kB │ gzip:   1.28 kB
dist/assets/index-CGlawT6p.css  124.17 kB │ gzip:  23.50 kB
dist/assets/index-CNTLtOa6.js   488.59 kB │ gzip: 144.53 kB
✓ built in 694ms
```

构建通过，无 JSX / 语法错误（Exit Code: 0）。

## 残留检查命令输出

```bash
grep -n "tmm-source\|pref-ready\|剧集目录已就绪\|刮削以下内容" frontend/src/components.jsx
```

输出为空（grep exit=1，无任何匹配），无残留。

## 未完成项

无。
