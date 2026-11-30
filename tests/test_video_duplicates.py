"""影视重复检测的分组/评分/防误删回归用例。"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import video_duplicates as vd  # noqa: E402


def test_norm_title_strips_tags_season_and_year():
    assert vd.norm_title("[1080p] 天空之城 (1986)【蓝光REMUX】") == "天空之城"
    assert vd.norm_title("海贼王 第二季 (1999)") == vd.norm_title("海贼王 Season 2 (1999)")
    assert vd.norm_title("《寄生虫》 (2019)") == "寄生虫"


def test_norm_year_and_group_keys():
    assert vd.norm_year("2019") == "2019"
    assert vd.norm_year("") == ""
    a = vd.group_keys({"title": "天空之城 (1986)", "year": "1986", "tmdb_id": "", "imdb_id": "", "tvdb_id": ""})
    b = vd.group_keys({"title": "[1080p] 天空之城", "year": "1986", "tmdb_id": "", "imdb_id": "", "tvdb_id": ""})
    c = vd.group_keys({"title": "天空之城 (1997)", "year": "1997", "tmdb_id": "", "imdb_id": "", "tvdb_id": ""})
    assert a & b
    assert not a & c  # 同名不同年不能合并
    d = vd.group_keys({"title": "完全不同的片名", "year": "", "tmdb_id": "123", "imdb_id": "", "tvdb_id": ""})
    e = vd.group_keys({"title": "Another Title", "year": "", "tmdb_id": "123", "imdb_id": "", "tvdb_id": ""})
    assert d & e  # 同外部 ID 可跨片名聚合


def test_resolution_and_quality_score():
    assert vd.resolution_score("2160p") > vd.resolution_score("1080p") > vd.resolution_score("720p")
    good = {
        "resolution": "2160p", "hdr": "HDR10", "codec": "HEVC", "audio_codec": "DTS",
        "audio_channels": 6, "bitrate": 20_000_000, "total_size": 10 * 1024 ** 3,
        "has_nfo": 1, "has_subtitle": 1, "file_count": 1,
    }
    bad = {**good, "resolution": "720p", "hdr": "", "codec": "H264", "audio_codec": "AAC",
           "audio_channels": 2, "bitrate": 2_000_000, "total_size": 1 * 1024 ** 3}
    assert vd.quality_score(good) > vd.quality_score(bad)
    assert "20.0Mbps" in vd.quality_label(good)


def test_validate_selection_blocks_unsafe_deletes(monkeypatch):
    groups = [{
        "key": "movie:1:2", "media_type": "movie", "confidence": "exact",
        "keep_id": 1, "count": 2,
        "items": [{"id": 1, "title": "A"}, {"id": 2, "title": "A"}],
    }]
    monkeypatch.setattr(vd, "detect", lambda *a, **kw: groups)

    assert vd.validate_selection([{"key": "movie:1:2", "keep_id": 1, "delete_ids": [2]}]) == [2]

    # 不在重复组里的条目：拒绝
    with pytest.raises(ValueError, match="不在重复组内"):
        vd.validate_selection([{"key": "movie:1:2", "keep_id": 1, "delete_ids": [999]}])
    # 删掉用户指定保留项：拒绝
    with pytest.raises(ValueError, match="不能删除你指定保留的条目"):
        vd.validate_selection([{"key": "movie:1:2", "keep_id": 1, "delete_ids": [1]}])
    # 组内删空：拒绝
    with pytest.raises(ValueError, match="至少要保留一个"):
        vd.validate_selection([{"key": "movie:1:2", "keep_id": 1, "delete_ids": [1, 2]}])
    # 重复组已变化（重新检测后 key 不同）：拒绝
    with pytest.raises(ValueError, match="重复组已变化"):
        vd.validate_selection([{"key": "movie:9:10", "keep_id": 9, "delete_ids": [10]}])
