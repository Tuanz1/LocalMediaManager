"""主题曲音频下载离线单测（不联网）。

覆盖：查询词清洗与候选打分、Jikan 兜底查询词、音频载荷校验（类型/字节数）、
theme.mp3 路径选择与不覆盖已有文件、force 原子替换。HTTP 全部用假 Provider。
"""
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import video_theme_audio  # noqa: E402
import video_themes  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, text="", content=b"", headers=None):
        self.status_code = status_code
        self.text = text
        self.content = content
        self.headers = headers or {}


class FakeClient:
    def __init__(self, handler):
        self.handler = handler

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None):
        return self.handler(url, params)


class FakeProvider:
    def __init__(self, handler):
        self.handler = handler

    def _client(self):
        return FakeClient(self.handler)

    def _get_json(self, url, params=None):
        return self.handler(url, params)


BGM_SUBJECT = {
    "id": 400602,
    "name": "葬送のフリーレン",
    "name_cn": "葬送的芙莉莲",
    "infobox": [
        {"key": "中文名", "value": "葬送的芙莉莲"},
        {"key": "别名", "value": [
            {"v": "Frieren: Beyond Journey's End"},
            {"v": "Sousou no Frieren"},
            {"v": "葬送的芙莉蓮"},
        ]},
    ],
}


SEARCH_HTML = """
<html><body>
<a href="/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html">theme</a>
<a href="/Totally_Unrelated_Show_-_Opening_Theme.html">other</a>
<div onclick="playInBar('/uploads/audio/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.mp3',
 'Sousou no Frieren: ●● no Mahou','Opening Theme',
 '/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html',this.dataset.img||'')"></div>
</body></html>
"""


@pytest.fixture
def audio_db(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "audio.db")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE media_titles (id INTEGER PRIMARY KEY, media_type TEXT, "
        "title TEXT, original_title TEXT, year TEXT)"
    )
    conn.execute(
        "CREATE TABLE media_themes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, title_id INTEGER NOT NULL, "
        "kind TEXT NOT NULL, order_no INTEGER NOT NULL DEFAULT 1, "
        "song TEXT NOT NULL DEFAULT '', artist TEXT NOT NULL DEFAULT '', "
        "source TEXT DEFAULT '', external_id TEXT DEFAULT '', updated_at TEXT NOT NULL, "
        "local_path TEXT DEFAULT '', audio_source TEXT DEFAULT '', "
        "audio_updated_at TEXT DEFAULT '')"
    )
    conn.execute(
        "INSERT INTO media_titles(id, media_type, title, original_title, year) "
        "VALUES(1, 'tv', '葬送的芙莉莲', '葬送のフリーレン', '2023')"
    )
    conn.execute(
        "INSERT INTO media_themes(title_id, kind, order_no, song, artist, source, "
        "external_id, updated_at) VALUES(1, 'op', 1, 'The Brave', 'YOASOBI', 'jikan', "
        "'52991', '2026-01-01T00:00:00')"
    )

    @contextmanager
    def fake_connect():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    monkeypatch.setattr(video_theme_audio, "connect", fake_connect)
    monkeypatch.setattr(video_themes, "connect", fake_connect)
    yield conn
    conn.close()


def _no_cache(monkeypatch):
    monkeypatch.setattr(video_themes, "_cache_get", lambda key: None)
    monkeypatch.setattr(video_themes, "_cache_set", lambda key, value: None)


# 1. 搜索词清洗 + 候选打分（中文标题搜不到时用 Jikan 英文/罗马字标题兜底）
def test_search_audio_cleans_query_and_scores(monkeypatch):
    assert video_theme_audio.clean_query_title(
        "【SubsPlease】葬送的芙莉莲 (2023) [1080p]"
    ) == "葬送的芙莉莲"
    assert video_theme_audio.clean_query_title("Sousou no Frieren (2023)") == "Sousou no Frieren"

    def handler(url, params=None):
        if url.endswith("/search") and (params or {}).get("q") == "Sousou no Frieren":
            return FakeResponse(text=SEARCH_HTML)
        return FakeResponse(text="<html>no results</html>")

    monkeypatch.setattr(video_theme_audio, "_provider", lambda settings: FakeProvider(handler))
    monkeypatch.setattr(video_themes, "_jikan_search", lambda p, q: [{
        "title": "Sousou no Frieren",
        "title_english": "Frieren: Beyond Journey's End",
        "title_japanese": "葬送のフリーレン",
        "year": 2023,
    }])
    _no_cache(monkeypatch)

    results = video_theme_audio.search_audio(
        {"title": "葬送的芙莉莲", "original_title": "葬送のフリーレン", "year": "2023"},
        {}, force=True,
    )
    assert len(results) == 1
    assert results[0]["slug"] == "Sousou_no_Frieren_no_Mahou_-_Opening_Theme"
    assert results[0]["mp3"].endswith(".mp3")
    assert results[0]["score"] >= 0.6
    # 站内无关条目必须被 0.6 阈值过滤掉
    assert all("Unrelated" not in item["slug"] for item in results)


# 2. 下载载荷校验：content-type / ID3 / MPEG 帧同步 + 50 KB 下限
def test_audio_payload_validation(monkeypatch):
    assert video_theme_audio._looks_like_audio("audio/mpeg", b"\x00" * 8)
    assert video_theme_audio._looks_like_audio("application/octet-stream", b"ID3" + b"\x00" * 8)
    assert video_theme_audio._looks_like_audio("application/octet-stream", b"\xff\xfb" + b"\x00" * 8)
    assert not video_theme_audio._looks_like_audio("text/html", b"<html></html>")

    big = b"ID3" + b"\x00" * (60 * 1024)
    small = b"ID3" + b"\x00" * (10 * 1024)
    responses = {
        "https://televisiontunes.com/good.mp3": FakeResponse(
            content=big, headers={"content-type": "audio/mpeg"}),
        "https://televisiontunes.com/small.mp3": FakeResponse(
            content=small, headers={"content-type": "audio/mpeg"}),
        "https://televisiontunes.com/html.mp3": FakeResponse(
            content=b"<html>" + b"x" * (60 * 1024), headers={"content-type": "text/html"}),
        "https://televisiontunes.com/missing.mp3": FakeResponse(status_code=404),
    }
    provider = FakeProvider(lambda url, params=None: responses[url])
    assert video_theme_audio._fetch_audio(provider, "https://televisiontunes.com/good.mp3") == big
    assert video_theme_audio._fetch_audio(provider, "https://televisiontunes.com/small.mp3") is None
    assert video_theme_audio._fetch_audio(provider, "https://televisiontunes.com/html.mp3") is None
    assert video_theme_audio._fetch_audio(provider, "https://televisiontunes.com/missing.mp3") is None


# 3. theme.mp3 路径选择：首首根目录、其余 theme-music/序号-曲名.mp3
def test_target_path_selection(tmp_path):
    root = tmp_path / "葬送的芙莉莲 (2023)"
    assert video_theme_audio._target_path(root, 0, "The Brave") == root / "theme.mp3"
    assert video_theme_audio._target_path(root, 1, 'A/B:C*?"<>|') == (
        root / "theme-music" / "02-A B C.mp3"
    )


# 4. 下载写 theme.mp3、已存在跳过、force 原子替换并落库
def test_download_writes_theme_mp3_and_skips_existing(audio_db, tmp_path, monkeypatch):
    root = tmp_path / "show"
    root.mkdir()
    monkeypatch.setattr(video_theme_audio, "_media_root", lambda media_type, media_id: (root, None))
    candidate = {
        "title": "Sousou no Frieren",
        "slug": "Sousou_no_Frieren_no_Mahou_-_Opening_Theme",
        "page_url": "https://televisiontunes.com/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html",
        "mp3": "https://televisiontunes.com/uploads/audio/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.mp3",
        "version": "Opening Theme",
        "score": 0.92,
    }
    monkeypatch.setattr(video_theme_audio, "search_audio", lambda *a, **k: [dict(candidate)])

    payload = b"ID3" + b"\x00" * (60 * 1024)
    monkeypatch.setattr(
        video_theme_audio, "_provider",
        lambda settings: FakeProvider(
            lambda url, params=None: FakeResponse(
                content=payload, headers={"content-type": "audio/mpeg"})),
    )

    first = video_theme_audio.download_theme_audio(1, {}, force=False, max_songs=1)
    assert first["downloaded"] == 1
    assert first["skipped"] == 0
    target = root / "theme.mp3"
    assert target.is_file()
    assert target.read_bytes() == payload
    row = audio_db.execute("SELECT * FROM media_themes WHERE title_id=1").fetchone()
    assert row["local_path"] == str(target)
    assert row["audio_source"] == "televisiontunes"
    assert row["audio_updated_at"]

    # 已存在且 force=False：不重复下载
    second = video_theme_audio.download_theme_audio(1, {}, force=False, max_songs=1)
    assert second["downloaded"] == 0
    assert second["skipped"] == 1
    assert target.read_bytes() == payload

    # force=True：原子替换
    replacement = b"ID3" + b"\x01" * (60 * 1024)
    monkeypatch.setattr(
        video_theme_audio, "_provider",
        lambda settings: FakeProvider(
            lambda url, params=None: FakeResponse(
                content=replacement, headers={"content-type": "audio/mpeg"})),
    )
    third = video_theme_audio.download_theme_audio(1, {}, force=True, max_songs=1)
    assert third["downloaded"] == 1
    assert target.read_bytes() == replacement


# 5. 下载失败必须收敛为返回结构，不能抛异常
def test_download_failure_is_contained(audio_db, tmp_path, monkeypatch):
    monkeypatch.setattr(video_theme_audio, "_media_root", lambda media_type, media_id: (None, None))
    result = video_theme_audio.download_theme_audio(1, {}, force=False)
    assert result["downloaded"] == 0
    assert "媒体目录" in result["message"]

    monkeypatch.setattr(video_theme_audio, "_media_root", lambda media_type, media_id: (tmp_path, None))

    def explode(*args, **kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(video_theme_audio, "search_audio", explode)
    result = video_theme_audio.download_theme_audio(1, {}, force=False)
    assert result["downloaded"] == 0
    assert "失败" in result["message"]


# 6. Bangumi 别名兜底：从 infobox「别名」列表生成罗马字查询词 + 短名变体
def test_bangumi_queries_uses_stored_subject_aliases(audio_db, monkeypatch):
    audio_db.execute(
        "INSERT INTO media_themes(title_id, kind, order_no, song, artist, source, "
        "external_id, updated_at) VALUES(1, 'op', 1, '勇者', 'YOASOBI', 'bangumi', "
        "'400602', '2026-01-01T00:00:00')"
    )
    seen_urls = []

    def handler(url, params=None):
        seen_urls.append(url)
        if url.endswith("/subjects/400602"):
            return dict(BGM_SUBJECT)
        raise AssertionError(f"意外请求 {url}")

    monkeypatch.setattr(
        video_theme_audio, "_provider", lambda settings: FakeProvider(handler)
    )
    _no_cache(monkeypatch)

    queries = video_theme_audio._bangumi_queries(
        {"id": 1, "title": "葬送的芙莉莲", "original_title": "葬送のフリーレン"}, {}
    )
    assert "Sousou no Frieren" in queries
    assert "Frieren: Beyond Journey's End" in queries
    assert "Frieren" in queries  # 冒号副标题剥掉后的短名
    assert "葬送のフリーレン" in queries  # name 也参与，中文/日文搜不到但无害
    assert seen_urls == ["https://api.bgm.tv/v0/subjects/400602"]
    # 去重：同一归一化标题只出现一次
    norms = [video_themes._norm_title(q) for q in queries]
    assert len(norms) == len(set(norms))


# 7. 别名 value 是纯字符串时也能提取；无别名/网络异常返回空列表且不抛异常
def test_bangumi_queries_handles_string_alias_and_failures(monkeypatch):
    audio_db_rows = {"external_id": "400602"}

    @contextmanager
    def fake_connect():
        class _Cursor:
            def fetchone(self_inner):
                return audio_db_rows

        class _Conn:
            def execute(self_inner, sql, params=None):
                return _Cursor()

        yield _Conn()

    monkeypatch.setattr(video_theme_audio, "connect", fake_connect)
    monkeypatch.setattr(
        video_theme_audio, "_provider",
        lambda settings: FakeProvider(lambda url, params=None: {
            "name": "葬送のフリーレン",
            "infobox": [{"key": "别名", "value": "Sousou no Frieren"}],
        }),
    )
    _no_cache(monkeypatch)
    queries = video_theme_audio._bangumi_queries({"id": 1}, {})
    assert queries == ["Sousou no Frieren", "葬送のフリーレン"]

    # 无别名：只剩 name/name_cn 生成的词
    monkeypatch.setattr(
        video_theme_audio, "_provider",
        lambda settings: FakeProvider(lambda url, params=None: {"name": "", "infobox": []}),
    )
    assert video_theme_audio._bangumi_queries({"id": 1}, {}) == []

    # 网络异常 → 空列表，不抛
    def explode(url, params=None):
        raise RuntimeError("proxy down")

    monkeypatch.setattr(
        video_theme_audio, "_provider", lambda settings: FakeProvider(explode)
    )
    assert video_theme_audio._bangumi_queries({"id": 1}, {}) == []

    # 没有 subject 记录、搜索也失败 → 空列表
    audio_db_rows["external_id"] = ""
    monkeypatch.setattr(
        video_themes, "_bangumi_search", lambda provider, query: (_ for _ in ()).throw(
            RuntimeError("bangumi down")
        ),
    )
    assert video_theme_audio._bangumi_queries({"id": 1, "title": "葬送的芙莉莲"}, {}) == []


# 8. 主流程兜底顺序：TMDB → Bangumi 别名 → Jikan（Bangumi 命中则跳过 Jikan）
def test_search_audio_tries_bangumi_before_jikan(monkeypatch):
    candidate = {
        "title": "Sousou no Frieren",
        "slug": "Sousou_no_Frieren_no_Mahou_-_Opening_Theme",
        "page_url": "https://televisiontunes.com/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.html",
        "mp3": "https://televisiontunes.com/uploads/audio/Sousou_no_Frieren_no_Mahou_-_Opening_Theme.mp3",
        "version": "Opening Theme",
        "score": 0.9,
    }
    calls = []
    jikan_called = []

    def fake_search(provider, queries, title_row):
        calls.append(list(queries))
        if queries == ["Sousou no Frieren"]:
            return [dict(candidate)]
        return []

    monkeypatch.setattr(video_theme_audio, "_search_queries", fake_search)
    monkeypatch.setattr(
        video_theme_audio, "_provider",
        lambda settings: FakeProvider(lambda url, params=None: FakeResponse()),
    )
    monkeypatch.setattr(
        video_theme_audio, "_bangumi_queries", lambda row, s: ["Sousou no Frieren"]
    )

    def fake_jikan(row, settings):
        jikan_called.append(True)
        return ["Frieren: Beyond Journey's End"]

    monkeypatch.setattr(video_theme_audio, "_jikan_queries", fake_jikan)
    _no_cache(monkeypatch)

    results = video_theme_audio.search_audio(
        {"title": "葬送的芙莉莲", "original_title": "葬送のフリーレン"}, {}, force=True
    )
    assert results and results[0]["slug"] == candidate["slug"]
    assert calls[0] == video_theme_audio._tmdb_queries(
        {"title": "葬送的芙莉莲", "original_title": "葬送のフリーレン"}
    )
    assert calls[1] == ["Sousou no Frieren"]
    assert len(calls) == 2
    assert not jikan_called  # Bangumi 命中后不再等 Jikan 超时
