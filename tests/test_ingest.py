"""下载目录整理器：分类器与合并命名的基础单测（不触碰真实数据库）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import ingest  # noqa: E402


def _touch(path: Path, size: int = 16):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_classify_music_by_audio_only(tmp_path):
    unit = tmp_path / "某专辑"
    for i in range(3):
        _touch(unit / f"{i + 1:02d}.flac")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "music"
    assert result["confidence"] >= 0.9


def test_classify_movie_single_video(tmp_path):
    unit = tmp_path / "飞屋环游记 2009 1080p BluRay"
    _touch(unit / "飞屋环游记.2009.1080p.BluRay.x264.mkv")
    _touch(unit / "poster.jpg")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "movie"
    assert result["year"] == "2009"


def test_classify_tv_by_episode_tokens(tmp_path):
    unit = tmp_path / "某剧"
    for i in range(1, 4):
        _touch(unit / f"某剧 - S01E{i:02d} - 第{i}集.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "tv"
    assert result["season_count"] >= 1


def test_classify_tv_by_season_dirs(tmp_path):
    unit = tmp_path / "另一部剧"
    _touch(unit / "Season 01" / "剧 - S01E01.mkv")
    _touch(unit / "Season 02" / "剧 - S02E01.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "tv"


def test_classify_unknown_when_mixed(tmp_path):
    unit = tmp_path / "混装"
    _touch(unit / "a.mkv")
    _touch(unit / "b.mp3")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "unknown"


def test_classify_unknown_multi_video_without_tokens(tmp_path):
    unit = tmp_path / "合集"
    _touch(unit / "电影A.mkv")
    _touch(unit / "电影B.mkv")
    result = ingest.classify_unit(unit)
    assert result["kind"] == "unknown"


def test_unit_files_flags_incomplete(tmp_path):
    unit = tmp_path / "未下完"
    _touch(unit / "abc.mkv.qkdownloading")
    stats = ingest._unit_files(unit)
    assert stats["incomplete"] is True


def test_unique_child_avoids_collision(tmp_path):
    (tmp_path / "Season 01").mkdir()
    target = ingest._unique_child(tmp_path, "Season 01")
    assert target.name == "Season 01 (2)"
    target.mkdir()
    assert ingest._unique_child(tmp_path, "Season 01").name == "Season 01 (3)"
