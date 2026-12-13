"""score_candidate 评分回归测试。

覆盖 fix6 的评分根因修复：把「当前可用维度」的总权重折算到 100，
本地新条目即便没有 imdb_id / 季数，标题 + 年份 + 中文圈地区完全一致时也能拿到 100。
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from video_scrape import score_candidate  # noqa: E402


def _movie_local(title="流浪地球", year="2019"):
    return {
        "clean_title": title,
        "title": title,
        "year": year,
        "media_type": "movie",
        "imdb_id": "",
        "season_count": 0,
        "tmdb_language": "zh-CN",
    }


def _candidate(title="流浪地球", year="2019", origin=("CN",), orig_lang="zh"):
    return {
        "title": title,
        "year": year,
        "origin_country": list(origin),
        "original_language": orig_lang,
        "imdb_id": "",
        "seasons": [],
        "collection_id": "",
    }


def test_full_score_reachable_100():
    """标题完全一致 + 年份一致 + 中文圈地区、且无 IMDb/季数信息时，分数为 100。"""
    res = score_candidate(_movie_local(), _candidate())
    assert res["score"] == 100.0


def test_missing_year_still_100():
    """本地年份缺失时，按可用维度折算，标题 + 地区一致仍可拿 100。"""
    res = score_candidate(_movie_local(year=""), _candidate(year="2019"))
    assert res["score"] == 100.0
    assert "按可用维度折算" in res["reasons"]


def test_non_zh_circle_full_score_100():
    """非中文圈（日文）媒体，标题 + 年份完全一致、仅有原语言维度时，也能拿 100。"""
    res = score_candidate(
        _movie_local(title="千与千寻", year="2001"),
        _candidate(title="千与千寻", year="2001", origin=("JP",), orig_lang="ja"),
    )
    assert res["score"] == 100.0


def test_title_mismatch_drops_score():
    """标题不符时分数显著下降。"""
    res = score_candidate(
        _movie_local(),
        _candidate(title="阿凡达", year="2009", origin=("US",), orig_lang="en"),
    )
    assert res["score"] < 60.0
