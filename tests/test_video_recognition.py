"""两类本地资源识别回归：单季多目录重编号 + 本地刮削产物认领。"""
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from episode_mapping import local_key_map, restarted_local_index  # noqa: E402
from video_scanner import _adopt_local_artifacts, _read_local_nfo  # noqa: E402


def _one_season_detail(total):
    return {"seasons": [{
        "season_number": 1,
        "episode_count": total,
        "episodes": [
            {"episode_number": n, "name": f"E{n}", "air_date": "2024-01-01"}
            for n in range(1, total + 1)
        ],
    }]}


def test_restarted_seasons_map_single_tmdb_season():
    """磁盘 S1 E01-E28 + S2 E01-E10，TMDB 单季 E01-E38。"""
    local = (
        [{"season_number": 1, "episode_number": n} for n in range(1, 29)]
        + [{"season_number": 2, "episode_number": n} for n in range(1, 11)]
    )
    mapping = local_key_map(_one_season_detail(38), local)
    assert len(mapping) == 38
    assert mapping[(1, 1)] == (1, 1)
    assert mapping[(1, 28)] == (1, 28)
    assert mapping[(1, 29)] == (2, 1)
    assert mapping[(1, 38)] == (2, 10)
    assert restarted_local_index(local)[29] == (2, 1)


def test_restarted_seasons_does_not_hit_normal_multiseason():
    """TMDB 与本地都是正常多季各自从 E01 起时，不应走重编号分支。"""
    detail = {"seasons": [
        {"season_number": s, "episode_count": 5,
         "episodes": [{"episode_number": n} for n in range(1, 6)]}
        for s in (1, 2)
    ]}
    local = [
        {"season_number": s, "episode_number": n}
        for s in (1, 2) for n in range(1, 6)
    ]
    assert restarted_local_index(local) is not None  # 本地形态相同
    assert local_key_map(detail, local) == {
        (s, n): (s, n) for s in (1, 2) for n in range(1, 6)
    }  # 但 TMDB 多季优先用原坐标


def test_restarted_seasons_does_not_hit_continuation_numbering():
    """续季接着编号（S01 1-25 / S02 26-50）由 global_continuous 处理。"""
    local = (
        [{"season_number": 1, "episode_number": n} for n in range(1, 26)]
        + [{"season_number": 2, "episode_number": n} for n in range(26, 51)]
    )
    assert restarted_local_index(local) is None
    assert local_key_map(_one_season_detail(50), local)[(1, 26)] == (2, 26)


def test_read_local_nfo_extracts_ids_and_fields(tmp_path):
    nfo = tmp_path / "tvshow.nfo"
    nfo.write_text("""<?xml version="1.0"?>
<tvshow>
  <title>虫师</title><originaltitle>蟲師</originaltitle><year>2005</year>
  <plot>简介</plot>
  <ratings><rating name="themoviedb"><value>8.0</value></rating></ratings>
  <genre>动画</genre><genre>剧情</genre>
  <tmdbid>26867</tmdbid><imdbid>tt0807832</imdbid>
  <episodeguide>{"tmdb":"26867","tvdb":"79214"}</episodeguide>
</tvshow>""", encoding="utf-8")
    info = _read_local_nfo(nfo)
    assert info["title"] == "虫师"
    assert info["original_title"] == "蟲師"
    assert info["year"] == "2005"
    assert info["overview"] == "简介"
    assert info["tmdbid"] == "26867"
    assert info["imdbid"] == "tt0807832"
    assert info["tvdbid"] == "79214"
    assert info["rating"] == 8.0
    assert info["genres"] == ["动画", "剧情"]


def _artifact_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE media_titles(
      id INTEGER PRIMARY KEY, title TEXT, media_type TEXT, year TEXT,
      original_title TEXT, overview TEXT, rating REAL, tmdb_id TEXT,
      imdb_id TEXT, tvdb_id TEXT, scraped INTEGER, poster_path TEXT,
      fanart_path TEXT, banner_path TEXT, scrape_provider TEXT, last_scrape_at TEXT);
    CREATE TABLE tv_seasons(
      id INTEGER PRIMARY KEY, title_id INTEGER, season_number INTEGER, poster_path TEXT);
    CREATE TABLE media_images(
      id INTEGER PRIMARY KEY, owner_type TEXT, owner_id INTEGER,
      image_type TEXT, local_path TEXT, selected INTEGER, source_url TEXT);
    INSERT INTO media_titles(id,title,media_type,year,scraped,poster_path,fanart_path,banner_path)
      VALUES(1,'某剧','tv','',0,'','','');
    INSERT INTO tv_seasons VALUES(1,1,1,'');
    """)
    return conn


def test_adopt_local_artifacts_fills_only_empty_fields(tmp_path):
    (tmp_path / "tvshow.nfo").write_text(
        "<tvshow><title>本地剧</title><year>2011</year><tmdbid>123</tmdbid></tvshow>",
        encoding="utf-8",
    )
    for name in ("poster.jpg", "fanart.jpg", "banner.jpg", "season01-poster.jpg"):
        (tmp_path / name).write_bytes(b"x")
    conn = _artifact_db()
    row = dict(conn.execute("SELECT * FROM media_titles WHERE id=1").fetchone())
    ext_id, found = _adopt_local_artifacts(conn, row, tmp_path)
    assert found and ext_id == "123"
    saved = dict(conn.execute("SELECT * FROM media_titles WHERE id=1").fetchone())
    assert saved["scraped"] == 0  # 标记由调用方在确认 NFO 后设置
    assert saved["title"] == "某剧"  # 已有标题不被覆盖
    assert saved["year"] == "2011"
    assert saved["tmdb_id"] == "123"
    assert saved["poster_path"] == str(tmp_path / "poster.jpg")
    assert saved["fanart_path"] == str(tmp_path / "fanart.jpg")
    assert conn.execute(
        "SELECT poster_path FROM tv_seasons WHERE season_number=1"
    ).fetchone()[0] == str(tmp_path / "season01-poster.jpg")
    kinds = {r[0] for r in conn.execute(
        "SELECT image_type FROM media_images WHERE owner_id=1"
    )}
    assert kinds == {"poster", "fanart", "banner", "other"}
    # 重复调用不应产生重复图片记录
    row = dict(conn.execute("SELECT * FROM media_titles WHERE id=1").fetchone())
    _adopt_local_artifacts(conn, row, tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM media_images").fetchone()[0] == 4
    conn.close()
