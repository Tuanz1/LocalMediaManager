"""批量废纸篓操作与搜索归一化优化的回归测试。"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import file_ops  # noqa: E402
import video_scrape  # noqa: E402


def test_trash_paths_batches_and_logs_once(tmp_path, monkeypatch):
    files = [tmp_path / f"ep{i:02d}.mkv" for i in range(12)]
    for path in files:
        path.write_bytes(b"x")
    trashed, logs = [], []
    monkeypatch.setattr(file_ops, "send2trash", lambda p: trashed.append(p))
    monkeypatch.setattr(file_ops, "log_operation",
                        lambda *args, **kwargs: logs.append((args, kwargs)))
    reports = []

    result = file_ops.trash_paths(files, report=lambda **kw: reports.append(kw), workers=4)

    assert result["deleted"] == 12
    assert sorted(trashed) == sorted(str(p) for p in files)
    assert len(logs) == 1  # 批量删除只写一条操作记录，避免每个文件一次 SQLite 写入
    assert logs[0][0][0] == "delete"
    assert reports[-1]["done"] == 12
    assert reports[-1]["total"] == 12


def test_trash_paths_honours_cancellation(tmp_path, monkeypatch):
    path = tmp_path / "a.mkv"
    path.write_bytes(b"x")
    called = []
    monkeypatch.setattr(file_ops, "send2trash", lambda p: called.append(p))
    monkeypatch.setattr(file_ops, "log_operation", lambda *args, **kwargs: None)

    result = file_ops.trash_paths([path], cancelled=lambda: True)

    assert result["deleted"] == 0
    assert called == []


def test_search_normalization_is_cached_and_stable():
    raw = "Spider-Man.No.Way.Home.2021.2160p.WEB-DL"
    first = video_scrape.clean_search_title(raw)
    second = video_scrape.clean_search_title(raw)
    assert first == second
    assert first == "Spider-Man No Way Home 2021"
    assert video_scrape.clean_search_title.cache_info().hits >= 1

    normal = video_scrape.normalize_video_title(raw)
    assert normal == "spidermannowayhome2021"
    # 无冠词时不应重复计算，但结果与带冠词比较保持一致
    assert video_scrape._similarity("The Matrix", "Matrix") > 0.7
