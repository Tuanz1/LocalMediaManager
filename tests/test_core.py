"""核心纯函数回归测试。

只覆盖不依赖数据库/网络的函数，重点锁住两个曾经出过 bug 的点：
1. 搜索词清洗（带方括号标签的资源匹配不到 TMDB）
2. 同内容文件判定（重命名时把「同内容副本」误判为冲突）
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from video_scrape import clean_search_title  # noqa: E402
from video_scanner import _rate  # noqa: E402
from video_naming import _same_file_content  # noqa: E402


# ---------- 搜索词清洗 ----------
@pytest.mark.parametrize("raw,expected", [
    ("[1080p][WEB-DL] 海贼王 (1999)", "海贼王"),
    ("【国粤双语】寄生虫 (2019)", "寄生虫"),
    ("[VCB-Studio] 葬送的芙莉莲 [1080p][简中]", "葬送的芙莉莲"),
    ("我不是药神（2018）【蓝光原盘REMUX】", "我不是药神"),
    ("V字仇杀队 (2006)", "V字仇杀队"),
    ("", ""),
    ("   ", ""),
])
def test_clean_search_title(raw, expected):
    assert clean_search_title(raw) == expected


# ---------- ffprobe 帧率换算 ----------
@pytest.mark.parametrize("raw,expected", [
    ("24000/1001", "23.976"),
    ("30000/1001", "29.97"),
    ("25/1", "25.0"),
    ("", ""),
    ("abc", ""),
    ("0/0", ""),
])
def test_rate(raw, expected):
    assert _rate(raw) == expected


# ---------- 同内容文件判定 ----------
def _write(path: Path, data: bytes):
    path.write_bytes(data)
    return path


def test_same_file_content_identical(tmp_path):
    head = b"x" * 4096
    a = _write(tmp_path / "a.mkv", head + b"middle" + head)
    b = _write(tmp_path / "b.mkv", head + b"middle" + head)
    assert _same_file_content(a, b) is True


def test_same_file_content_differs(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 8192)
    b = _write(tmp_path / "b.mkv", b"y" * 8192)
    assert _same_file_content(a, b) is False


def test_same_file_content_size_mismatch(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 8192)
    b = _write(tmp_path / "b.mkv", b"x" * 4096)
    assert _same_file_content(a, b) is False


def test_same_file_content_missing_target(tmp_path):
    a = _write(tmp_path / "a.mkv", b"x" * 1024)
    assert _same_file_content(a, tmp_path / "nope.mkv") is False
