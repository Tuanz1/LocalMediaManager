# 任务结果：字幕语言识别增强与核查

## 状态

已完成。改动集中在 `backend/` 与 `tests/`，未动前端、未动 Emby 数据库。全量测试 206 passed。

## 改动文件

### 1. `backend/subtitle_lang.py`

- **文件名容错（`_FILENAME_LANG`）**
  - 新增 `_SEP` 分隔符：`.`、`_`、`-`、空格、`[`、`(`、`【`、`（`、`「` 都算语言标记的起点，`xx[CHS].ass`、`xx zh-CN.ass`、`xx（简中）.ass` 均能识别。
  - 补齐 ISO 两字母码（原正则只有 `jpn?`/`kor?`/`eng?`）：`ja`、`zh`、`ko`、`en`。`xxx.ja.ass` 现在返回「日语」。
  - 简中补 `zh-SG`、`scjp`、`simplified`；繁中补 `zh-MO`、`tcjp`、`traditional`、`繁體`、`繁體中文`；泛中文补 `zho`/`cmn`/`chn`/`中文字幕`；另补 `英語`/`韓語`/`韓文`/`韩国语`。
  - 优先级不变：`zh-Hans` 仍先于泛化的 `zh`，`zh-Hant` 先于 `zh`；`defalut` 不当作语言标记。
- **ASS 绘图指令过滤**
  - 新增 `_DRAWING_PREFIX_RE` 与 `_clean_body()`：剥掉 `{\p1}m 0 -250 b -9 -180 …` 这类矢量绘图前缀，只保留同一行里真正的对白。此前绘图行里的 `m/l/b/s` 等字母会被算成拉丁票，中文歌词字幕被判成「英语」。
- **编码识别修正**
  - UTF-16 只在「带 BOM」或「NUL 字节分布明显」时才采用。旧逻辑无条件先试 `utf-16`，字节数为偶数的 GB18030/GBK 字幕会被解码成乱码，`ensure_utf8` 随后把文件写成乱码 UTF-8（数据损坏）。
  - `from_content` 只读文件头，截断处可能切在汉字中间；改用增量解码 `final=False`，不再把截断的 UTF-8 误判成 UTF-16/GB18030。
  - `.sup`（PGS 图形字幕）没有文本，内容识别直接返回空串。
- **简繁字表**补充高频差异字（个/個、应/應、从/從、机/機、题/題 等），提升 GB18030 与 Big5 的区分度。
- `_DEFAULT_FLAGS` 增加 `defalut`/`defualt` → 统一为 `.default`。

### 2. `backend/video_scanner.py`（扫描接入点补齐）

- `_dir_artifacts` 的外挂字幕扩展名补 `.sup`。
- 新增 `_SUBTITLE_DIR_HINT` 与 `_folder_has_subtitle`：`外挂字幕/`、`Subs/` 等子目录里的字幕也计入 `has_subtitle`（只向下看一层，沿用目录缓存）。此前字幕放子目录时界面显示「无字幕」。

### 3. `backend/video_naming.py`（整理/改名接入点补齐）

- `SIDECAR_TAIL_RE` 允许 2–4 位语言码与多个标记段，支持 `forced/default/defalut/sdh` 及 `简体/繁体/繁體/简中/繁中/中文/中字`。旧正则只允许 `[A-Za-z]{2,3}`，**`.zh-Hans.ass` 这种 Emby 标准后缀匹配不上**，整理时字幕会被漏掉。
- 新增 `_localized_sub_tail`：字幕已有语言码（`.zh-Hans`）或自定义标记（`.commentary`）时原样保留；后缀为空或只含已知标记时，按正文补语言码：
  - `日常 - S01E02 - 日常的第二话.defalut.ass` → `….zh-Hans.default.ass`
  - `Show.S01E01.ass` → `Show - S01E01.zh-Hans.ass`
- 三个保留后缀的入口均已接入：`_plan_tv_sidecars` 同前缀分支、`_plan_movie` 裸文件/共享目录分支、`_rename_sidecars` 应用期兜底。

### 4. `backend/ingest_v2.py`（按集号配对的字幕后缀）

- `_lang_extra` 的后缀白名单补到与 `detect()` 同范围：新增 `ja/jap`、`ko`、`en`、`zh-CN`、`zh-TW`、`zh-HK`、`zh-SG`、`zho`、`cmn`。旧白名单只有 `sc/tc/chs/cht/zh(-Hans/-Hant)/chi/jpn/jp/eng`，关闭「规范字幕名」时 `Show - S01E07 - 继承者.ja.ass` 按集号搬过去会丢掉语言码。

## 新增测试

`tests/test_subtitle_lang.py`（35 项，新文件）

- 文件名变体（18 个参数化用例）：`zh-Hans`、`zh-Hant`、`zh-CN`、`zh_TW`、`zh CN`、`sc`、`tc`、`chs&eng`、`[CHS]`、`简体`、`繁體`、`simplified`、`traditional`、`ja`、`ko`、`zh`、`zho`。
- `defalut` 文件名：不产生语言标记、`subtitle_flags` 归一为 `.default`、仅靠正文判为简体中文。
- 编码：UTF-16LE 带/不带 BOM、偶数长度 GB18030 不被误判、截断 UTF-8 不被误判、繁体正文、`.sup` 不猜语言。
- 中日双语轨：日文原文 + 中文译文逐行交替，假名不把整体拉成日语。
- ASS 绘图行：20 行特效绘图 + 3 行中文歌词，判为简体中文，且绘图行在清洗后被丢弃。
- 扫描接入点：`.sup` 与 `外挂字幕/` 子目录计入 `has_subtitle`。
- 整理接入点：`_sidecar_tail` 认 `.zh-Hans.ass`/`.zh-Hans.forced.ass`；`_localized_sub_tail` 各分支；`_plan_tv_sidecars` 端到端产出 `.zh-Hans.default.ass`。

## 验证结果

```
$ TMPDIR="$PWD/.pytest_tmp" python -m pytest tests/ -q
206 passed in 1.02s
```

改动前基线 171 passed，本次新增 35 个用例。说明：当前沙箱不能写 `/var/folders`，pytest 的 `tmp_path` 需要把 `TMPDIR` 指到工作区内；普通环境直接 `python -m pytest tests/ -q` 即可。

人工复验：

```
from_filename("JOJO的奇妙冒险 - S01E07 - 继承者.ja.ass") -> "日语"
from_filename("日常 - S01E02 - 日常的第二话.defalut.ass")  -> ""
detect(同上，正文简中)                                    -> "简体中文"
_ingest_v2._normalized_subtitle_extra(同上)               -> ".zh-Hans.default.ass"
ensure_utf8(偶数长度 GB18030 字幕)                        -> 转换成功，内容仍为「简体中文对话」
_rename_sidecars("Show.S01E01.mkv"→"Show - S01E01 - Pilot.mkv")
  -> Show - S01E01 - Pilot.zh-Hans.ass（.nfo / -thumb.jpg 不变）
```

## 接入点核查结论

| 位置 | 行为 | 结论 |
| --- | --- | --- |
| `ingest_v2._normalized_subtitle_extra`（1261 行） | 入库/整理时 `detect()` 后把语言写进文件名 `.zh-Hans.forced.ass` | 已接入；这是 Emby 读取语言的实际持久化路径 |
| `app._sidecar_subtitles`（1162 行） | 详情接口展示语言，识别不出显示「未知」 | 已接入，仅展示不落库 |
| `video_naming._subtitle_target_name` / `_localized_sub_tail` | 整理改名时补语言码 | 已接入；本次补上「同前缀字幕」和 `.zh-Hans` 后缀被漏掉的问题 |
| `video_scanner._dir_artifacts` | 只记录 `has_subtitle` 布尔值 | 只做有/无标记，不存语言；Emby 不读该字段，未改成写库 |
| `nfo.py` / `video_write.py` | 没有字幕相关字段 | NFO 没有外挂字幕语言的标准写法，未新增 |
| `media_subtitles`（`db.py` 建表） | 全库没有任何读写 | 历史遗留空表，无消费方，本次未接 |

## 未完成 / 说明

- 未改 Emby 数据库、未改前端；未重写 `subtitle_lang.py` 的判定主逻辑（逐行投票与文件名优先顺序保持原样）。
- `media_subtitles` 表仍是空表（见上表）。
- `.idx`（VobSub 索引）不在 `SUBTITLE_EXT`：`.idx` 里常写 `id: en`，按正文识别会把中文字幕判成英语；`.sub` 已覆盖。
- 视频名本来就规范、无需改名时，整理不会为补语言码去动字幕（只在随视频改名/入库时补），避免对已就位文件产生大批重命名。
- 遗留：旧版 `ingest.py` 的 `_move_movie_sidecars` 仍按「片名.扩展名」搬字幕，会丢掉 `.sc`/`.zh-Hans`，同片多语言还会撞名被跳过。它不在任务书点名的 scanner/ingest_v2 范围内，本次未改；如需一并修复请告知。
- 按任务说明，`.ja.ass` 这类文件名标记优先于正文：改后 `detect()` 返回「日语」而非内容判定的中文，数据侧请按既定「内容优先」策略处理。
