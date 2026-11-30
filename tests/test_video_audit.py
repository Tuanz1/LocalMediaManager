"""P2-1 全库缺集总览：只测纯函数，不碰真实数据库或网络。"""
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from video_audit import summarize  # noqa: E402


def test_summarize_collects_only_remote_only_episodes():
    compare = {
        "provider": "tmdb",
        "show_title": "示例剧集",
        "external_id": "123",
        "stats": {"remote": 5, "local": 3, "matched": 3, "local_only": 0, "remote_only": 2},
        "rows": [
            {"season": 2, "episode": 3, "remote_only": True, "remote_title": "第二集", "air_date": "2024-02-02"},
            {"season": 1, "episode": 2, "remote_only": True, "remote_title": "第一集", "air_date": "2024-01-02"},
            {"season": 1, "episode": 1, "matched": True, "remote_only": False},
        ],
    }
    result = summarize(compare, {"title": "本地标题", "year": 2024, "tmdb_id": "999"})
    assert result["title"] == "本地标题"
    assert result["tmdb_id"] == "999"
    assert result["remote_total"] == 5
    assert result["local_total"] == 3
    assert result["matched"] == 3
    assert result["missing_count"] == 2
    assert result["error"] == ""
    assert result["checked_at"]
    assert json.loads(result["missing_json"]) == [
        {"season": 1, "episode": 2, "title": "第一集", "air_date": "2024-01-02"},
        {"season": 2, "episode": 3, "title": "第二集", "air_date": "2024-02-02"},
    ]


def test_summarize_excludes_specials_and_local_only():
    compare = {
        "rows": [
            {"season": 0, "episode": 1, "remote_only": True, "remote_title": "特典"},
            {"season": 1, "episode": 1, "local_only": True, "local_title": "本地多出的一集"},
            {"season": None, "episode": 1, "remote_only": True, "remote_title": "无季号"},
        ],
        "stats": {},
    }
    result = summarize(compare, {})
    assert result["missing_count"] == 0
    assert json.loads(result["missing_json"]) == []
    assert result["title"] == ""
