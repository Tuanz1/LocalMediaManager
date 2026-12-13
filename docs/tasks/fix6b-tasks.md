# 任务：评分折算再修一处（非中文圈媒体也要能到 100）

上一轮 `backend/video_scrape.py::score_candidate` 已改成「按可用维度折算」，但地区维度的上限仍固定按 15 计入：

```python
ceiling += 15.0                     # 地区/语言必算（最高档 15）
```

而地区实际档位是：中文圈命中 15 分，否则只有原语言 10 分。结果是**非中文圈的媒体永远拿不到 100**
（实测：标题+年份完全一致的日文片，75/80 = 93.8），用户要的是「满分能到 100」。

## 改法

把地区维度的上限也做成「可达上限」：

```python
zh_circle = lang.startswith("zh") and any(c in ("CN", "HK", "TW", "SG") for c in origin)
if zh_circle:
    ceiling += 15.0        # 中文圈命中档可达
elif orig_lang:
    ceiling += 10.0        # 只有原语言档可达
# 两者都没有：该维度不计入分母
```

保持其余维度（标题 45、年份 20、IMDb 10 需本地有 imdb_id、季数 10 需本地 season_count 已知、
电影合集 5 需候选带 collection_id）不变，最后仍是 `score * 100 / ceiling`、`min(100.0, ...)`、保留一位小数。

## 要求

- 中文圈完整命中 → 100.0
- **日文/英文等非中文圈，标题+年份完整命中 → 也要 100.0**
- 标题对不上 → 分数显著下降（保持现有行为）
- `tests/test_video_score.py` 追加一条非中文圈满分用例；现有 3 条必须继续通过

## 验收（自己跑，贴输出）

```
cd /Users/ricklee/Documents/Workspace
python -m py_compile backend/video_scrape.py
PYTHONPATH=backend python -m pytest tests -q
```

（注意测试要在**仓库根目录**跑，`tests/` 不在 backend 下。）

完成后把结论追加到 `docs/tasks/fix6-result.md` 末尾的「补充：非中文圈满分」小节，
写清改了什么、三条用例的新分数、pytest 输出。
