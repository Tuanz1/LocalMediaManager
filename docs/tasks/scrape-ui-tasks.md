# 任务：刮削弹窗（ScrapeModal）界面改造

项目：/Users/ricklee/Documents/Workspace （FastAPI + React18/Vite + Electron）
只改前端：`frontend/src/components.jsx`、`frontend/src/styles.css`。**不要动 backend。**

相关代码位置（可自行搜索确认，行号可能有少量偏移）：
- 组件：`components.jsx` 中 `ScrapeModal`（搜索节目/电影弹窗），大约 2500-2700 行
- 样式：`styles.css` 中 `.tmm-*` 规则，大约 1017-1140 行、以及 1280 行附近的移动端媒体查询

## 需求 1：删除「搜索节目」下面的节目名称
弹窗标题现在是 `` `搜索${media_type === 'tv' ? '节目' : '电影'} · ${media.title}` ``，
下方还有一个 `<div className="tmm-source">` 显示 `sample_path / media_key`。
- 标题只保留 `搜索节目` / `搜索电影`，去掉 ` · 标题`。
- 删除 `.tmm-source` 那一行（连同其残留样式规则），搜索栏紧跟标题下方。

## 需求 2：「刮削以下内容」改为「刮削选项」，且默认全部展示
现状：`diff`（字段差异）要等选中候选、请求返回后才渲染，标签块会突然跳出来。
- 标题文字改为「刮削选项」。
- 打开弹窗时就渲染**全部**字段与图片选项（固定清单 `VIDEO_SCRAPE_FIELDS` + `VIDEO_SCRAPE_IMAGES`），
  不再依赖 `diff?.fields / diff?.images` 的到达。
- 未选中候选 / 差异未返回时：选项可见但 `disabled`，样式半透明（不可点击）；
  差异返回后：用 `diff.fields` 按 key 回填 `当前值 → 新值` 的 `title` 提示与 `locked` 状态，并解除 disabled。
- 选中状态（`fieldSel` / `imageSel`）仍按 key 管理，逻辑不变。

## 需求 3：「剧集目录已就绪」改成独立的「剧集情况」行
现状：`compareReady[selected.external_id] && <span className="pref-ready">剧集目录已就绪</span>` 混在 `tmm-tvinfo` 那一行里。
- 从 `tmm-tvinfo` 中移除该 span（以及 `pref-ready` 相关样式）。
- 新增独立一行 `.tmm-epstatus`（位于详情头部之下、操作区之上），格式：
  `剧集情况：<文案>` + 同一行右侧「比较」按钮。
- 文案三态：
  - 获取中（请求未回）：`获取中...`
  - 已获取：直接给匹配结论，例如 `本地 38 集 · 在线 38 集 · 已匹配 38 集`，若 `stats.remote_only` / `stats.local_only` 非空再追加 `· 本地缺失 N 集` / `· 在线缺失 N 集`
  - 失败：`获取失败，重新选择候选可重试`
- 「比较」按钮：只有已获取（ready）时可点，其余状态 `disabled`，`title` 说明原因。
- 需要把当前的预取逻辑改成有状态的三态（建议 `compareState[key] = 'idle'|'loading'|'ready'|'error'`，
  数据仍缓存在 `compareCacheRef`），切换候选时不互相覆盖。
- 注意：`stats` 字段名以 `backend/video_scrape.py::tv_compare` 返回为准（`local` / `remote` / `matched` / `remote_only` / `local_only`），**只读不改**。

## 需求 4：整体布局重排
目标：搜索栏一行里的「语言」下拉更小，搜索按钮与下方搜索结果列表**右缘对齐（同宽）**；
搜索结果面板从搜索栏那一行下方开始、纵向拉满；详情面板与搜索栏同一行起始、更高、能展示更多内容。

建议实现（用 CSS Grid 区域，避免嵌套 div 改变宽度）：
```
.tmm-main {
  display: grid; gap: 8px;
  grid-template-columns: minmax(0, .95fr) minmax(0, 1.05fr);
  grid-template-rows: auto minmax(0, 1fr);
  grid-template-areas: "search detail" "results detail";
  height: min(440px, 54vh);
}
.tmm-searchbar { grid-area: search; display: flex; gap: 6px; min-width: 0; }
.tmm-results  { grid-area: results; min-height: 0; }
.tmm-detail   { grid-area: detail; }
```
- `tmm-searchbar` 内：语言下拉（select）宽度缩到 ~86px、字号 11px、padding 收窄；搜索输入框 `flex:1; min-width:0`；
  搜索按钮 `flex:none`。因为 searchbar 与 results 同列，按钮右缘自然与列表右缘对齐。
- `.tmm-results` 保持 `overflow:auto` + 表格 sticky 表头；高度吃掉剩余空间（`minmax(0,1fr)`）。
- `.tmm-detail` 保持 `display:flex; flex-direction:column; overflow:hidden`，内部详情区可滚动。
- 移动端媒体查询（<=980px 附近）改成单列：`grid-template-columns: minmax(0,1fr); height:auto;`
  `grid-template-rows: auto auto auto; grid-template-areas: "search" "results" "detail";`

## 验收标准（必须自己跑）
1. `cd /Users/ricklee/Documents/Workspace && npm run build:web` 通过，无 JSX/语法错误。
2. `grep -n "tmm-source\|pref-ready\|剧集目录已就绪\|刮削以下内容" frontend/src/components.jsx` 应无残留（或仅注释）。
3. 弹窗打开即可见完整「刮削选项」标签行，不会因详情返回而跳变。
4. 剧集情况行：获取中 → 结论，比较按钮同排且仅 ready 可点。
5. 不改动 backend 任何文件；不引入新的依赖。

## 完成后请写一份结果摘要
写到 `/Users/ricklee/Documents/Workspace/docs/tasks/scrape-ui-result.md`，内容包含：
- 改了哪些文件、每处改动的要点
- `npm run build:web` 的实际输出尾部
- 残留检查命令的输出
- 如有未完成项，明确写出来
