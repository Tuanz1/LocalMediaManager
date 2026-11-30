"""todo1-B：方案导出核心（不执行云端操作）的回归测试。"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from cloud_plan import SCHEMA_VERSION, build_agent_plan  # noqa: E402


def test_plan_exports_only_moves_and_keeps_order():
    root = "/Volumes/Media2T/AnimeMovies"
    items = [
        {"kind": "folder", "label": "剧集目录", "current": f"{root}/侧耳倾听 (1995)",
         "target": f"{root}/侧耳倾听 (1995) [1995]"},
        {"kind": "move", "label": "S01E01", "current": f"{root}/侧耳倾听 (1995)/01.mkv",
         "target": f"{root}/侧耳倾听 (1995) [1995]/Season 01/侧耳倾听 - S01E01.mkv"},
        {"kind": "sidecar", "label": "字幕", "current": f"{root}/侧耳倾听 (1995)/01.srt",
         "target": f"{root}/侧耳倾听 (1995) [1995]/Season 01/侧耳倾听 - S01E01.srt"},
        {"kind": "junk", "label": "无效文件", "current": f"{root}/.DS_Store", "target": ""},
        {"kind": "empty_dir", "label": "空目录", "current": f"{root}/old", "target": ""},
    ]
    plan = build_agent_plan(items, source_root=root, title="侧耳倾听")
    assert plan["version"] == SCHEMA_VERSION
    assert plan["title"] == "侧耳倾听"
    assert plan["source_root"] == root
    assert [op["kind"] for op in plan["operations"]] == ["folder", "move", "sidecar"]
    assert [op["seq"] for op in plan["operations"]] == [1, 2, 3]
    assert plan["operations"][0]["from"] == "侧耳倾听 (1995)"
    assert plan["operations"][1]["to"] == "侧耳倾听 (1995) [1995]/Season 01/侧耳倾听 - S01E01.mkv"
    assert [x["kind"] for x in plan["excluded"]] == ["junk", "empty_dir"]
    assert "不要执行任何删除操作" in plan["instruction"]
    assert plan["counts"] == {"exported": 3, "excluded": 2}


def test_plan_skips_noop_and_outside_paths():
    root = "/media/tv"
    items = [
        {"kind": "file", "current": f"{root}/a.mkv", "target": f"{root}/a.mkv"},
        {"kind": "move", "current": f"{root}/a.mkv", "target": "/elsewhere/a.mkv"},
        {"kind": "file", "current": "", "target": f"{root}/b.mkv"},
    ]
    plan = build_agent_plan(items, source_root=root)
    assert plan["operations"] == []
    assert plan["counts"]["exported"] == 0
    assert len(plan["excluded"]) == 3
    assert plan["warnings"]


def test_plan_without_root_keeps_forward_slash_paths():
    plan = build_agent_plan(
        [{"kind": "file", "current": "C:\\Media\\a.mkv", "target": "C:\\Media\\b.mkv"}]
    )
    assert plan["operations"][0]["from"] == "C:/Media/a.mkv"
    assert plan["operations"][0]["to"] == "C:/Media/b.mkv"


def test_plan_honours_operation_limit():
    items = [
        {"kind": "file", "current": f"/root/{i}.mkv", "target": f"/root/new/{i}.mkv"}
        for i in range(12)
    ]
    plan = build_agent_plan(items, source_root="/root", max_operations=3)
    assert len(plan["operations"]) == 3
    assert any("最多导出 3 步" in w for w in plan["warnings"])
