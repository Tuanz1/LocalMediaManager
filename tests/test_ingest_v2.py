"""下载整理 v2 纯函数回归测试。

这些函数决定了「认剧/认片」的搜索词、「选源」的来源拆分、「对集」的集标题，
都是纯逻辑，不需要数据库和 ffprobe，所以直接单测锁住行为。
"""
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

import ingest_v2 as v2  # noqa: E402


# ---------- 搜索词清洗 ----------
@pytest.mark.parametrize("raw,expected", [
    ("水果篮子  全三季", "水果篮子"),
    ("信蜂【两季+SP】", "信蜂"),
    ("绝园的暴风雨 (2012)［全24集］［4K修复］［内封中文字幕］［45G］", "绝园的暴风雨"),
    ("机动战士高达00 10周年完整版BOX][TV+剧场版+SP+特典][简繁外挂]", "机动战士高达00"),
    ("空之境界   1-10 影版", "空之境界"),
    ("空之境界 1 10 影版", "空之境界"),
    ("灌篮高手 全一百零一集", "灌篮高手"),
    # 前缀标记字母是下载目录的临时标记，不是片名
    ("T-凸变英雄X", "凸变英雄X"),
    ("F 4k Fate／Zero", "Fate/Zero"),
    # 英文片名里的连字符不能被吃掉
    ("Spider-Man.No.Way.Home.2021.2160p.WEB-DL", "Spider-Man No Way Home 2021"),
    # 真实片名里的数字要保留
    ("流浪地球2", "流浪地球2"),
    ("STEINS;GATE", "STEINS;GATE"),
    # 季数范围（含「~」「-」和 Sxx-Sxx 写法）整段都是噪声
    ("终末女武神1~3季4k", "终末女武神"),
    ("终末女武神 1-3季", "终末女武神"),
    ("某剧 第1-3季", "某剧"),
    ("某剧 S01-S03 全集", "某剧"),
    ("某剧 第2季", "某剧"),
    # 「四季」是片名的一部分，不能当成季数
    ("四季彩之丘", "四季彩之丘"),
])
def test_clean_hint(raw, expected):
    assert v2._clean_hint(raw) == expected


def test_clean_hint_keeps_something_when_all_noise():
    # 整个目录名都是噪声时退回原文，不能给用户一个空搜索框
    assert v2._clean_hint("全12集") != ""


@pytest.mark.parametrize("value,expected", [
    ("K 侦探", "K 侦探"),      # 只剩两个汉字，可能是片名本身，不动
    ("H 黑礁", "H 黑礁"),
    ("T 凸变英雄X", "凸变英雄X"),
])
def test_strip_leading_tag(value, expected):
    assert v2._strip_leading_tag(value) == expected


# ---------- 集标题 ----------
@pytest.mark.parametrize("raw,expected", [
    ("2025", ""),
    ("2160P", ""),
    ("WEB-DL", ""),
    ("", ""),
    # 中文资源站的文件名尾巴：_高清 1080P+ 会解析成「高清 +」，不能写进 Emby 文件名
    ("我出发啦! 高清 +", "我出发啦!"),
    ("可这都是事实吧_高清 1080P+", "可这都是事实吧"),
    ("高清 +", ""),
    # 集号已经在 SxxExx 里，标题不必再重复「第 N 话」
    ("第 1 话 启程", "启程"),
    ("第 8 话 可这都是事实吧", "可这都是事实吧"),
    ("Hello World", "Hello World"),
])
def test_clean_ep_title(raw, expected):
    assert v2._clean_ep_title(raw) == expected


def test_ep_mark_detects_season_episode():
    ass = v2._EP_MARK
    assert ass.search("S01E02.mkv")
    assert ass.search("终末的女武神 第8话.mp4")
    assert ass.search("某剧 12集.mkv")
    assert not ass.search("Avengers.Endgame.2019.2160p.mkv")
    assert not ass.search("Spider-Man.No.Way.Home.2021.mkv")


# ---------- 来源变体标记 ----------
@pytest.mark.parametrize("name,expected", [
    ("EP01.2025.2160P.WEB-DL.H264.AAC-CH.mp4", "CH"),
    ("EP01.2025.2160P.WEB-DL.H264.AAC-JP.mp4", "JP"),
    ("EP01.2025.2160P.WEB-DL.H264.AAC.mp4", ""),
    ("[VCB] 某番 01 [CHS].mkv", "CHS"),
])
def test_variant_tag(name, expected):
    assert v2._variant_tag(name) == expected


def _file(name, episode, score=50):
    return {"file": name, "episode": episode, "score": score, "size": 1, "bitrate": 1}


def test_split_variant_sources_splits_audio_tracks():
    """同一目录里同一集的国语/日语两条音轨要拆成两个可选来源。"""
    group = {"sources": {".": {"key": ".", "label": "剧名", "dir": ".", "files": [
        _file("EP01-CH.mp4", 1), _file("EP01-JP.mp4", 1),
        _file("EP02-CH.mp4", 2), _file("EP02-JP.mp4", 2),
    ]}}}
    v2._split_variant_sources(group)
    labels = sorted(src["label"] for src in group["sources"].values())
    assert labels == ["国语 (CH)", "日语 (JP)"]
    for src in group["sources"].values():
        assert len(src["files"]) == 2


def test_split_variant_sources_no_split_without_duplicates():
    """集号不重复就不拆，避免把普通目录碎成多个来源。"""
    group = {"sources": {".": {"key": ".", "label": "剧名", "dir": ".", "files": [
        _file("EP01-CH.mp4", 1), _file("EP02-JP.mp4", 2),
    ]}}}
    v2._split_variant_sources(group)
    assert list(group["sources"]) == ["."]


# ---------- 标题与目录名是否同一部片 ----------
@pytest.mark.parametrize("title,name,expected", [
    ("钢铁侠", "钢铁侠.Iron.Man.2008.2160p.mkv", True),
    ("变形金刚：起源", "空之境界   1-10 影版", False),
    ("凸变英雄X", "T-凸变英雄X", True),
    ("空之境界", "空之境界   1-10 影版", True),
])
def test_title_matches(title, name, expected):
    assert v2._title_matches(title, name) is expected


def test_pick_hint_title_ignores_bad_choice():
    """旧自动匹配写坏的 choice（分数低、和目录名无关）不能被采信。"""
    item = {
        "name": "空之境界   1-10 影版",
        "clean_title": "空之境界 1 10 影版",
        "choice": {"title": "变形金刚：起源", "year": "2024", "score": 55},
    }
    hint = v2._tmdb_hint(item)
    assert hint["title"] == "空之境界"
    assert hint["year"] == ""          # 错的年份也不能带出来
    assert hint["raw_title"] == item["name"]


def test_pick_hint_title_keeps_manual_choice():
    """人工确认过的标题（source=manual）必须原样保留，不再清洗。"""
    item = {
        "name": "T-凸变英雄X",
        "choice": {"title": "凸变英雄X", "year": "2025", "source": "manual"},
    }
    hint = v2._tmdb_hint(item)
    assert hint["title"] == "凸变英雄X"
    assert hint["year"] == "2025"


def test_year_falls_back_to_directory_name():
    """标题被洗干净后丢了年份，就从目录名里补回来。"""
    item = {"name": "七魂龙神丸.2020", "clean_title": "七魂龙神丸"}
    assert v2._tmdb_hint(item)["year"] == "2020"


def test_tmdb_hint_never_returns_none_string():
    """choice 里没有 id 时不能把 None 转成字符串，否则前端会去搜「TMDB #None」。"""
    item = {
        "name": "白兔糖 (2011)", "year": "2011",
        "choice": {"title": "白兔糖", "year": "2011", "external_id": ""},
        "candidates": [{"id": "", "title": "白兔糖"}],
    }
    hint = v2._tmdb_hint(item)
    assert hint["tmdb_id"] == ""
    assert hint["title"] == "白兔糖"


# ---------- 外挂字幕随片迁移 ----------
def test_sidecar_plan_picks_subtitles_from_subdir(tmp_path):
    """外挂字幕放在「外挂字幕 千夏/」子目录里，也要跟着这一集一起搬。"""
    show = tmp_path / "[Airota&VCB-Studio] Fumetsu no Anata e S2 [S2 Fin]"
    subs = show / "外挂字幕 千夏"
    subs.mkdir(parents=True)
    video = show / "[Airota&VCB-Studio] Fumetsu no Anata e S2 [08][Ma10p_1080p][x265_flac].mkv"
    video.write_bytes(b"x")
    (subs / (video.stem + ".sc.ass")).write_text("s")
    (subs / (video.stem + ".tc.ass")).write_text("t")

    plans = v2._sidecar_plan(video, Path("/tmp/致不灭的你 - S02E08.mkv"), 8)
    assert {src.name for src, _ in plans} == {video.stem + ".sc.ass", video.stem + ".tc.ass"}
    assert {dst.name for _, dst in plans} == {
        "致不灭的你 - S02E08.zh-Hans.ass", "致不灭的你 - S02E08.zh-Hant.ass"}


def test_sidecar_plan_falls_back_to_episode_number(tmp_path):
    """文件名完全不同（别的字幕组）时，按集号把字幕带上，并保住扩展名。"""
    show = tmp_path / "show"
    subs = show / "外挂字幕 诸神"
    subs.mkdir(parents=True)
    video = show / "[Airota&VCB-Studio] Fumetsu no Anata e S2 [09][Ma10p_1080p][x265_flac].mkv"
    video.write_bytes(b"x")
    (subs / "[Kamigami] Fumetsu no Anata e S2 - 09 [1080p].ass").write_text("k")

    plans = v2._sidecar_plan(video, Path("/tmp/致不灭的你 - S02E09.mkv"), 9)
    assert [dst.name for _, dst in plans] == ["致不灭的你 - S02E09.ass"]


def test_sidecar_plan_ignores_other_episode(tmp_path):
    """子目录里别的集字幕不能被顺手搬走。"""
    show = tmp_path / "show"
    subs = show / "Subs"
    subs.mkdir(parents=True)
    video = show / "[Group] Show - 03 [1080p].mkv"
    video.write_bytes(b"x")
    (subs / "[Group] Show - 04 [1080p].ass").write_text("x")

    assert v2._sidecar_plan(video, Path("/tmp/Show - S01E03.mkv"), 3) == []


def test_sidecar_plan_takes_generic_subtitle_for_single_movie(tmp_path):
    """电影文件夹里只有一个视频时，「字幕.ass」这种通用名也是它的字幕。"""
    folder = tmp_path / "未来福音 extra chorus"
    folder.mkdir()
    video = folder / "劇場版 空の境界 未来福音 extra chorus.mkv"
    video.write_bytes(b"x")
    (folder / "字幕.ass").write_text("s")

    plans = v2._sidecar_plan(video, Path("/tmp/未来福音 extra chorus (2010).mkv"), 0)
    assert [dst.name for _, dst in plans] == ["未来福音 extra chorus (2010).ass"]


def _isolated_media_root(tmp_path, monkeypatch, root):
    """把 media_roots 的查询指向临时库，并登记一个媒体根目录。"""
    import contextlib
    import sqlite3

    import db as dbmod
    import media_roots

    path = tmp_path / "v2-test.db"

    @contextlib.contextmanager
    def fake_connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    with fake_connect() as conn:
        conn.executescript(dbmod.SCHEMA)
        conn.execute(
            "INSERT INTO media_roots(path,name,created_at,download_dir,auto_categories) "
            "VALUES(?,?,?,?,1)",
            (str(Path(root).resolve()), Path(root).name, "2024-01-01T00:00:00",
             str(Path(root).resolve() / "待整理")),
        )
    monkeypatch.setattr(media_roots, "connect", fake_connect)
    monkeypatch.setattr(v2, "get_settings", lambda: {})
    return fake_connect


def test_build_ops_multipart_moves_every_part(tmp_path, monkeypatch):
    """01/02 两段合起来是一部片：两段都要迁，命名 part1/part2。"""
    root = tmp_path / "空之境界 1-10 影版"
    folder = root / "7 杀人考察 后"
    folder.mkdir(parents=True)
    (folder / "01.mp4").write_bytes(b"a")
    (folder / "02.mp4").write_bytes(b"b")
    (folder / "字幕.ass").write_text("x")  # 多视频目录不猜通用字幕
    _isolated_media_root(tmp_path, monkeypatch, tmp_path)

    item = {"download_dir": str(tmp_path), "path": str(root)}
    plan = {
        "kind": "movie", "title": "杀人考察 后", "year": "2009",
        "primary": str(folder / "01.mp4"), "others": "ignore", "mode": "multipart",
        "parts": [str(folder / "01.mp4"), str(folder / "02.mp4")],
        "videos": [{"path": str(folder / "01.mp4"), "size": 1},
                   {"path": str(folder / "02.mp4"), "size": 1}],
    }
    result = v2.build_ops(item, plan)
    assert [Path(op["dst"]).name for op in result["ops"]] == [
        "杀人考察 后 (2009) - part1.mp4", "杀人考察 后 (2009) - part2.mp4"]
    # 目标落在同一块硬盘的媒体类目目录，而不是下载目录里
    assert {Path(op["dst"]).parent for op in result["ops"]} == {
        tmp_path.resolve() / "电影" / "杀人考察 后 (2009)"}
    assert Path(result["target_root"]).parent == tmp_path.resolve() / "电影"
    assert result["source_id"] > 0
    # 分段电影不搬 NFO/图片，只带字幕
    assert all("字幕.ass" not in (s["src"] for s in op.get("sidecars", [])) for op in result["ops"])


def test_build_ops_tv_targets_library_category(tmp_path, monkeypatch):
    """节目预览的「源 → 目标」必须显示媒体库类目目录。"""
    root = tmp_path / "待整理" / "某剧"
    season = root / "Season 01"
    season.mkdir(parents=True)
    video = season / "某剧 - S01E01.mkv"
    video.write_bytes(b"x")
    _isolated_media_root(tmp_path, monkeypatch, tmp_path)

    item = {"download_dir": str(tmp_path / "待整理"), "path": str(root), "media_kind": "tv"}
    plan = {
        "kind": "tv", "title": "某剧", "year": "2024", "unselected": "ignore",
        "seasons": [{"target": 1, "episodes": [{"path": str(video), "episode": 1}]}],
    }
    result = v2.build_ops(item, plan)

    dst = Path(result["ops"][0]["dst"])
    assert dst == tmp_path.resolve() / "电视剧" / "某剧 (2024)" / "Season 01" / "某剧 - S01E01.mkv"
    assert Path(result["target_root"]) == tmp_path.resolve() / "电视剧" / "某剧 (2024)"
    assert Path(result["library_root"]) == tmp_path.resolve() / "电视剧"


def test_build_ops_rejects_path_outside_media_root(tmp_path, monkeypatch):
    """不在任何媒体根目录下的下载目录，预览阶段就明确报错。"""
    media_root = tmp_path / "Media"
    media_root.mkdir()
    outside = tmp_path / "外部下载" / "某剧"
    outside.mkdir(parents=True)
    video = outside / "某剧 - S01E01.mkv"
    video.write_bytes(b"x")
    _isolated_media_root(tmp_path, monkeypatch, media_root)

    item = {"download_dir": str(outside.parent), "path": str(outside), "media_kind": "tv"}
    plan = {
        "kind": "tv", "title": "某剧", "year": "2024",
        "seasons": [{"target": 1, "episodes": [{"path": str(video), "episode": 1}]}],
    }
    with pytest.raises(ValueError) as exc:
        v2.build_ops(item, plan)
    assert "待整理目录未登记到媒体根目录" in str(exc.value)


# ---------- 信蜂：哈希不能冒充集号 / 续作目录映射到第 2 季 ----------
def test_hash_like_e_code_does_not_override_japanese_episode():
    """[E8D66444] 里的 E8 曾把「第16話」读成第 8 集，导致整季误报缺集。"""
    from video_scanner import parse_video_name

    cases = [
        ("[AI-Raws] テガミバチREVERSE 第16話 (H264)[E8D66444].mkv", 16),
        ("[AI-Raws] テガミバチ 第15話 (Ateme)[E52E6AD6].mkv", 15),
        ("[AI-Raws] テガミバチREVERSE 第02話 (H264)[E0C2F74A].mkv", 2),
        ("Show EP12v2 1080p.mkv", 12),
    ]
    for name, expected in cases:
        assert int(parse_video_name(name).get("episode") or 0) == expected, name


def test_sequel_folder_maps_to_second_season():
    assert v2._group_season_hint("信蜂 REVERSE【全25+SP】", 1, True) == 2
    assert v2._group_season_hint("信蜂【全25+SP】", 1, True) == 1
    # 只有一个本地组时不能凭 REVERSE 字样抢季号
    assert v2._group_season_hint("信蜂 REVERSE", 1, False) == 1


# ---------- 外挂字幕标准化 ----------
def test_subtitle_utf8_and_flags(tmp_path):
    from subtitle_lang import detect, ensure_utf8, language_tag, subtitle_flags

    sub = tmp_path / "show.zh-Hans.forced.srt"
    text = "1\n00:00:01,000 --> 00:00:02,000\n这是简体中文对话\n"
    sub.write_bytes(text.encode("gb18030"))
    assert ensure_utf8(sub) is True
    assert sub.read_bytes().startswith(b"1\n")
    assert "简体" in sub.read_text(encoding="utf-8")
    assert ensure_utf8(sub) is False
    assert language_tag(detect(sub)) == "zh-Hans"
    assert subtitle_flags(sub.name) == ".forced"
