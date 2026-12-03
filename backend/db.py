import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from config import DB_PATH, DEFAULT_SETTINGS, VIDEO_EXTENSIONS

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'music',
    min_size_mb REAL DEFAULT 0,
    exclude_patterns TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    last_scan_at TEXT,
    is_cloud INTEGER DEFAULT 0,
    cloud_auto INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS movie_franchises (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    original_name TEXT DEFAULT '',
    tmdb_collection_id TEXT DEFAULT '',
    overview TEXT DEFAULT '',
    first_release_year TEXT DEFAULT '',
    poster_path TEXT DEFAULT '',
    fanart_path TEXT DEFAULT '',
    sort_mode TEXT DEFAULT 'release',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_franchise_tmdb ON movie_franchises(tmdb_collection_id) WHERE tmdb_collection_id <> '';

CREATE TABLE IF NOT EXISTS media_titles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    media_key TEXT NOT NULL,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT DEFAULT '',
    sort_title TEXT DEFAULT '',
    year TEXT DEFAULT '',
    release_date TEXT DEFAULT '',
    overview TEXT DEFAULT '',
    tagline TEXT DEFAULT '',
    rating REAL DEFAULT 0,
    votes INTEGER DEFAULT 0,
    -- 多渠道评分：IMDb / 烂番茄 / Metacritic；TMDB 复用 rating+votes
    imdb_rating REAL DEFAULT 0,
    imdb_votes INTEGER DEFAULT 0,
    rotten_tomatoes INTEGER DEFAULT 0,
    metacritic INTEGER DEFAULT 0,
    certification TEXT DEFAULT '',
    genres TEXT DEFAULT '',
    countries TEXT DEFAULT '',
    languages TEXT DEFAULT '',
    studios TEXT DEFAULT '',
    networks TEXT DEFAULT '',
    status TEXT DEFAULT '',
    runtime INTEGER DEFAULT 0,
    tmdb_id TEXT DEFAULT '',
    imdb_id TEXT DEFAULT '',
    tvdb_id TEXT DEFAULT '',
    scraped INTEGER DEFAULT 0,
    field_locks TEXT DEFAULT '',
    last_scrape_at TEXT DEFAULT '',
    scrape_provider TEXT DEFAULT '',
    poster_path TEXT DEFAULT '',
    fanart_path TEXT DEFAULT '',
    banner_path TEXT DEFAULT '',
    collection_name TEXT DEFAULT '',
    franchise_id INTEGER,
    tmdb_collection_id TEXT DEFAULT '',
    franchise_order REAL DEFAULT 0,
    franchise_phase TEXT DEFAULT '',
    file_count INTEGER DEFAULT 0,
    episode_count INTEGER DEFAULT 0,
    season_count INTEGER DEFAULT 0,
    -- '' 按季编号；'absolute' 全剧绝对集号（动画长篇/网盘按集数分区）
    episode_order TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(source_id, media_key)
);
CREATE INDEX IF NOT EXISTS idx_media_titles_type ON media_titles(media_type);
CREATE INDEX IF NOT EXISTS idx_media_titles_source ON media_titles(source_id);
CREATE INDEX IF NOT EXISTS idx_media_titles_scraped ON media_titles(media_type, scraped);

CREATE TABLE IF NOT EXISTS movie_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    format TEXT DEFAULT '',
    resolution TEXT DEFAULT '',
    codec TEXT DEFAULT '',
    hdr TEXT DEFAULT '',
    audio_codec TEXT DEFAULT '',
    audio_channels TEXT DEFAULT '',
    frame_rate TEXT DEFAULT '',
    bitrate INTEGER DEFAULT 0,
    bit_depth INTEGER DEFAULT 0,
    duration REAL DEFAULT 0,
    edition TEXT DEFAULT '',
    source_tag TEXT DEFAULT '',
    group_tag TEXT DEFAULT '',
    has_nfo INTEGER DEFAULT 0,
    has_subtitle INTEGER DEFAULT 0,
    stream_subtitle_count INTEGER DEFAULT 0,
    stream_info TEXT DEFAULT '',
    scraped INTEGER DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(source_id, path)
);
CREATE INDEX IF NOT EXISTS idx_movie_files_title ON movie_files(title_id);

CREATE TABLE IF NOT EXISTS tv_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    title TEXT DEFAULT '',
    overview TEXT DEFAULT '',
    air_date TEXT DEFAULT '',
    poster_path TEXT DEFAULT '',
    episode_count INTEGER DEFAULT 0,
    scraped INTEGER DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(title_id, season_number)
);

CREATE TABLE IF NOT EXISTS tv_episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id INTEGER NOT NULL,
    season_id INTEGER,
    source_id INTEGER NOT NULL,
    season_number INTEGER NOT NULL,
    episode_number INTEGER NOT NULL,
    title TEXT DEFAULT '',
    original_title TEXT DEFAULT '',
    air_date TEXT DEFAULT '',
    runtime INTEGER DEFAULT 0,
    overview TEXT DEFAULT '',
    imdb_id TEXT DEFAULT '',
    tmdb_id TEXT DEFAULT '',
    still_path TEXT DEFAULT '',
    path TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    format TEXT DEFAULT '',
    resolution TEXT DEFAULT '',
    codec TEXT DEFAULT '',
    hdr TEXT DEFAULT '',
    audio_codec TEXT DEFAULT '',
    audio_channels TEXT DEFAULT '',
    frame_rate TEXT DEFAULT '',
    bitrate INTEGER DEFAULT 0,
    bit_depth INTEGER DEFAULT 0,
    duration REAL DEFAULT 0,
    has_nfo INTEGER DEFAULT 0,
    has_subtitle INTEGER DEFAULT 0,
    stream_subtitle_count INTEGER DEFAULT 0,
    stream_info TEXT DEFAULT '',
    scraped INTEGER DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(source_id, path)
);
CREATE INDEX IF NOT EXISTS idx_tv_episodes_title ON tv_episodes(title_id);
CREATE INDEX IF NOT EXISTS idx_tv_episodes_season ON tv_episodes(season_id);

-- 同一集存在多份文件时，落选副本记录在这里（文件不删除，仅供人工确认）
CREATE TABLE IF NOT EXISTS duplicate_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    title_id INTEGER,
    season_number INTEGER DEFAULT 1,
    episode_number INTEGER DEFAULT 0,
    path TEXT NOT NULL,
    kept_path TEXT DEFAULT '',
    size INTEGER DEFAULT 0,
    resolution TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_duplicate_files_source ON duplicate_files(source_id);

CREATE TABLE IF NOT EXISTS media_credits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    person_name TEXT NOT NULL,
    role_type TEXT NOT NULL,
    character_name TEXT DEFAULT '',
    order_index INTEGER DEFAULT 0,
    profile_path TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS media_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    image_type TEXT NOT NULL,
    language TEXT DEFAULT '',
    source_url TEXT DEFAULT '',
    local_path TEXT DEFAULT '',
    width INTEGER DEFAULT 0,
    height INTEGER DEFAULT 0,
    selected INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_media_images_owner ON media_images(owner_type, owner_id, image_type);
CREATE INDEX IF NOT EXISTS idx_media_credits_owner ON media_credits(owner_type, owner_id, role_type);

CREATE TABLE IF NOT EXISTS media_subtitles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    language TEXT DEFAULT '',
    format TEXT DEFAULT '',
    forced INTEGER DEFAULT 0,
    default_flag INTEGER DEFAULT 0,
    confidence REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS media_match_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_type TEXT NOT NULL,
    owner_id INTEGER NOT NULL,
    provider TEXT DEFAULT '',
    query TEXT DEFAULT '',
    candidate_id TEXT DEFAULT '',
    score REAL DEFAULT 0,
    result TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    format TEXT,
    title TEXT, artist TEXT, album_artist TEXT, album TEXT,
    genre TEXT, year TEXT, track TEXT, disc TEXT,
    composer TEXT, comment TEXT, lyrics TEXT, language TEXT,
    bpm TEXT, copyright TEXT,
    has_cover INTEGER DEFAULT 0,
    cover_path TEXT,
    duration REAL, bitrate INTEGER, sample_rate INTEGER, channels INTEGER,
    scraped INTEGER DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(source_id, path)
);

CREATE INDEX IF NOT EXISTS idx_tracks_source ON tracks(source_id);
CREATE INDEX IF NOT EXISTS idx_tracks_album ON tracks(album);
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    message TEXT DEFAULT '',
    errors TEXT DEFAULT '[]',
    result_json TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    finished_at TEXT
);

-- P2-1 全库缺集总览：只存最近一次检测结果；失败时保留上次成功快照。
CREATE TABLE IF NOT EXISTS episode_audit (
    title_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    tmdb_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT 'tmdb',
    remote_total INTEGER DEFAULT 0,
    local_total INTEGER DEFAULT 0,
    matched INTEGER DEFAULT 0,
    local_only INTEGER DEFAULT 0,
    missing_count INTEGER DEFAULT 0,
    missing_json TEXT NOT NULL DEFAULT '[]',
    error TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_episode_audit_missing ON episode_audit(missing_count DESC);

-- 下载目录整理器：每个顶层条目（文件夹或单文件）一行，记录分类/识别/迁移状态。
CREATE TABLE IF NOT EXISTS intake_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_dir TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    is_dir INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL DEFAULT 'unknown',
    status TEXT NOT NULL DEFAULT 'pending',
    title_guess TEXT NOT NULL DEFAULT '',
    clean_title TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    season_count INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    video_count INTEGER NOT NULL DEFAULT 0,
    audio_count INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0,
    candidate_json TEXT NOT NULL DEFAULT '[]',
    choice_json TEXT NOT NULL DEFAULT '{}',
    target_name TEXT NOT NULL DEFAULT '',
    media_id INTEGER DEFAULT 0,
    manual_title INTEGER NOT NULL DEFAULT 0,
    -- 多视频合集被人工指定为「电影」时，拆出的每部影片指向原单元（parent_id）。
    parent_id INTEGER NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    plan_json TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    mtime REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_intake_status ON intake_items(status, confidence);

CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    kind TEXT NOT NULL,
    target_path TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT,
    backup_path TEXT,
    created_at TEXT NOT NULL,
    rolled_back_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_sync_at TEXT,
    last_sync_result TEXT
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id INTEGER NOT NULL,
    track_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, track_id),
    FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks ON playlist_tracks(playlist_id, position);
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Lightweight forward migration for databases created before result_json existed.
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "result_json" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN result_json TEXT DEFAULT ''")
        # tracks.scraped marks a fully scraped record; survive re-scans (scanner
        # only updates its TRACK_COLUMNS whitelist, which excludes this column).
        tcols = {row[1] for row in conn.execute("PRAGMA table_info(tracks)").fetchall()}
        if "scraped" not in tcols:
            conn.execute("ALTER TABLE tracks ADD COLUMN scraped INTEGER DEFAULT 0")
        # 影视扩展：旧数据源默认视为音乐目录，保证升级后音乐库行为不变。
        scols = {row[1] for row in conn.execute("PRAGMA table_info(sources)").fetchall()}
        if "media_type" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN media_type TEXT NOT NULL DEFAULT 'music'")
        if "min_size_mb" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN min_size_mb REAL DEFAULT 0")
        if "exclude_patterns" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN exclude_patterns TEXT DEFAULT ''")
        # 云盘/网络挂载标记：is_cloud 由用户或自动识别确认，cloud_auto 表示是自动识别结果。
        if "is_cloud" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN is_cloud INTEGER DEFAULT 0")
        if "cloud_auto" not in scols:
            conn.execute("ALTER TABLE sources ADD COLUMN cloud_auto INTEGER DEFAULT 0")
        # M2 影视刮削字段：旧库补齐，新库由 SCHEMA 直接创建。
        mcols = {row[1] for row in conn.execute("PRAGMA table_info(media_titles)").fetchall()}
        for col, ddl in (
            ("field_locks", "TEXT DEFAULT ''"),
            ("last_scrape_at", "TEXT DEFAULT ''"),
            ("scrape_provider", "TEXT DEFAULT ''"),
            ("episode_order", "TEXT DEFAULT ''"),
            # 多渠道评分（旧库补齐）
            ("imdb_rating", "REAL DEFAULT 0"),
            ("imdb_votes", "INTEGER DEFAULT 0"),
            ("rotten_tomatoes", "INTEGER DEFAULT 0"),
            ("metacritic", "INTEGER DEFAULT 0"),
        ):
            if col not in mcols:
                conn.execute(f"ALTER TABLE media_titles ADD COLUMN {col} {ddl}")
        # 演职员头像路径：旧库补齐，供详情页演员/导演/编剧头像列使用。
        ccols = {row[1] for row in conn.execute("PRAGMA table_info(media_credits)").fetchall()}
        if "profile_path" not in ccols:
            conn.execute("ALTER TABLE media_credits ADD COLUMN profile_path TEXT DEFAULT ''")
        # 下载整理条目关联的影视库条目：从候选进入刮削界面后回填。
        icols = {row[1] for row in conn.execute("PRAGMA table_info(intake_items)").fetchall()}
        if "media_id" not in icols:
            conn.execute("ALTER TABLE intake_items ADD COLUMN media_id INTEGER DEFAULT 0")
        if "manual_title" not in icols:
            conn.execute("ALTER TABLE intake_items ADD COLUMN manual_title INTEGER NOT NULL DEFAULT 0")
        if "parent_id" not in icols:
            conn.execute("ALTER TABLE intake_items ADD COLUMN parent_id INTEGER NOT NULL DEFAULT 0")
        # 整理 v2：条目当前步骤与整份整理计划（电影主版本 / 节目季·来源·集选择）。
        if "stage" not in icols:
            conn.execute("ALTER TABLE intake_items ADD COLUMN stage TEXT NOT NULL DEFAULT ''")
        if "plan_json" not in icols:
            conn.execute("ALTER TABLE intake_items ADD COLUMN plan_json TEXT NOT NULL DEFAULT ''")
        # 视频位深：旧库补齐（扫描时由 ffprobe 或文件名推断写入）。
        for table in ("movie_files", "tv_episodes"):
            tcols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "bit_depth" not in tcols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN bit_depth INTEGER DEFAULT 0")
            if "stream_subtitle_count" not in tcols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN stream_subtitle_count INTEGER DEFAULT 0")
            if "stream_info" not in tcols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN stream_info TEXT DEFAULT ''")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value)
            )
        # 迁移：旧版把 ffprobe 的容器名直接写进 format（matroska/mov/mpegts），
        # 按真实后缀回填成用户可读格式，避免列表/详情出现「matroska」。
        video_formats = {ext.lstrip(".") for ext in VIDEO_EXTENSIONS}
        for table in ("movie_files", "tv_episodes"):
            rows = conn.execute(
                f"SELECT id, path, format FROM {table} WHERE LOWER(format) IN "
                "('matroska','mov','quicktime','mpegts','mpeg')"
            ).fetchall()
            for row in rows:
                suffix = Path(row["path"] or "").suffix.lower().lstrip(".")
                fixed = suffix if suffix in video_formats else {
                    "matroska": "mkv", "mov": "mp4", "quicktime": "mov",
                    "mpegts": "ts", "mpeg": "mpg",
                }.get(str(row["format"] or "").lower(), "")
                if fixed:
                    conn.execute(f"UPDATE {table} SET format=? WHERE id=?", (fixed, row["id"]))
        # 迁移：早期 ingest 迁移节目时只写 tv_episodes、没回填 tv_seasons.episode_count，
        # 导致这些季在媒体库里显示「0 集」。按分集实际行数统一回填。
        conn.execute(
            "UPDATE tv_seasons SET episode_count=(SELECT COUNT(*) FROM tv_episodes te "
            "WHERE te.season_id=tv_seasons.id) WHERE episode_count != "
            "(SELECT COUNT(*) FROM tv_episodes te WHERE te.season_id=tv_seasons.id)"
        )
        # 迁移：仍在使用旧默认模板的用户升级到 Emby 推荐结构
        conn.execute(
            "UPDATE settings SET value=? WHERE key='organize_template' AND value=?",
            (DEFAULT_SETTINGS["organize_template"], "{album_artist}/{year} - {album}/{disc}-{track} {title}"),
        )
        # 迁移：旧默认刮削内容未包含横幅/季海报/分集剧照，升级为全部勾选。
        conn.execute(
            "UPDATE settings SET value=? WHERE key='video_scrape_content' AND value=?",
            (
                DEFAULT_SETTINGS["video_scrape_content"],
                "title,original_title,year,release_date,overview,tagline,rating,runtime,"
                "genres,countries,languages,studios,networks,status,certification,"
                "poster,fanart",
            ),
        )


def get_settings():
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def set_setting(key, value):
    with connect() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def new_task(kind, total=0):
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO tasks(kind, status, total, done, created_at) "
            "VALUES(?, 'running', ?, 0, ?)",
            (kind, total, now()),
        )
        return cur.lastrowid


def update_task(task_id, done=None, total=None, status=None, message=None, errors=None, result=None):
    fields, values = [], []
    if result is not None:
        fields.append("result_json=?")
        values.append(json.dumps(result, ensure_ascii=False))
    if done is not None:
        fields.append("done=?")
        values.append(done)
    if total is not None:
        fields.append("total=?")
        values.append(total)
    if status is not None:
        fields.append("status=?")
        values.append(status)
    if message is not None:
        fields.append("message=?")
        values.append(message)
    if errors is not None:
        fields.append("errors=?")
        values.append(json.dumps(errors, ensure_ascii=False))
    if status in ("done", "failed", "cancelled"):
        fields.append("finished_at=?")
        values.append(now())
    if not fields:
        return
    values.append(task_id)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id=?", values)


def log_operation(kind, target_path, before, after, backup_path, task_id=None):
    with connect() as conn:
        conn.execute(
            "INSERT INTO operations(task_id, kind, target_path, before_json, "
            "after_json, backup_path, created_at) VALUES(?,?,?,?,?,?,?)",
            (
                task_id,
                kind,
                str(target_path),
                json.dumps(before or {}, ensure_ascii=False),
                json.dumps(after or {}, ensure_ascii=False),
                str(backup_path) if backup_path else None,
                now(),
            ),
        )


def row_to_dict(row):
    if row is None:
        return None
    d = dict(row)
    if "errors" in d and isinstance(d["errors"], str):
        try:
            d["errors"] = json.loads(d["errors"])
        except Exception:
            d["errors"] = []
    return d
