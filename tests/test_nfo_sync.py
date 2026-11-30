"""NFO 标题同步回归：覆盖 tMM 的两种命名，避免《明日边缘》类误匹配残留。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import nfo  # noqa: E402


def _write_nfo(path, title):
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"<movie><title>{title}</title><plot>keep</plot></movie>",
        encoding="utf-8",
    )


def test_sync_covers_video_suffix_naming(tmp_path, monkeypatch):
    """片名.nfo 与 片名.mkv.nfo 两种命名都应被同步到刮削片名。"""
    video = tmp_path / "明日边缘 (2014).mkv"
    a = tmp_path / "明日边缘 (2014).nfo"
    b = tmp_path / "明日边缘 (2014).mkv.nfo"
    _write_nfo(a, "Kaminfeuer 4K")
    _write_nfo(b, "明日边缘")
    monkeypatch.setattr(nfo, "_media_root", lambda *a_, **k_: (tmp_path, video))

    updated = nfo.sync_existing_nfo_title(1, "movie", "明日边缘")

    assert len(updated) == 1  # 只有错误的那份被改，正确的那份跳过
    assert "<title>明日边缘</title>" in a.read_text(encoding="utf-8")
    assert "<plot>keep</plot>" in a.read_text(encoding="utf-8")  # 其他字段保留
    assert "<title>明日边缘</title>" in b.read_text(encoding="utf-8")


def test_sync_both_wrong(tmp_path, monkeypatch):
    """两个 NFO 都错时都修，且顺序不重复写。"""
    video = tmp_path / "m.mkv"
    a = tmp_path / "m.nfo"
    b = tmp_path / "m.mkv.nfo"
    _write_nfo(a, "wrong-A")
    _write_nfo(b, "wrong-B")
    monkeypatch.setattr(nfo, "_media_root", lambda *a_, **k_: (tmp_path, video))

    updated = nfo.sync_existing_nfo_title(1, "movie", "正确片名")

    assert len(updated) == 2
    for f in (a, b):
        assert "<title>正确片名</title>" in f.read_text(encoding="utf-8")


def test_sync_empty_title_noop(tmp_path, monkeypatch):
    """空标题不写，避免清掉 NFO 的 <title>。"""
    video = tmp_path / "m.mkv"
    a = tmp_path / "m.nfo"
    _write_nfo(a, "原名")
    monkeypatch.setattr(nfo, "_media_root", lambda *a_, **k_: (tmp_path, video))

    assert nfo.sync_existing_nfo_title(1, "movie", "") == []
    assert "<title>原名</title>" in a.read_text(encoding="utf-8")
