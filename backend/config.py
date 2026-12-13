from pathlib import Path

APP_NAME = "Emby Media Manager"
DATA_DIR = Path.home() / ".emby-media-manager"
DB_PATH = DATA_DIR / "library.db"
BACKUP_DIR = DATA_DIR / "backups"
COVER_DIR = DATA_DIR / "covers"
LOG_DIR = DATA_DIR / "logs"

for directory in (DATA_DIR, BACKUP_DIR, COVER_DIR, LOG_DIR):
    directory.mkdir(parents=True, exist_ok=True)

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".ape", ".wav", ".aiff", ".aif", ".wv", ".tta",
    ".ogg", ".oga", ".opus", ".mpc", ".m4a", ".mp4", ".aac", ".wma",
    ".dsf", ".dff",
}

VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".wmv",
    ".flv", ".webm", ".mpg", ".mpeg", ".3gp", ".vob", ".rmvb", ".rm",
}

# 系统缓存 / 下载残留 / 临时文件：所有扫描入口统一忽略，避免污染待办、
# 文件计数和媒体库（典型：.DS_Store、Thumbs.db、._*.ass、~$*.docx）。
JUNK_FILE_NAMES = {
    ".ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini", "icon\r",
}
JUNK_FILE_PREFIXES = ("._", "~$")
JUNK_FILE_SUFFIXES = {
    ".tmp", ".part", ".partial", ".crdownload", ".downloading",
    ".qkdownloading", ".aria2", ".!qb", ".url", ".webloc", ".lnk",
    ".torrent", ".db", ".ini", ".sfv", ".md5",
}
# 纯系统缓存：扫描时忽略，整理时也不列入待删除清单，不再向用户提示。
SYSTEM_JUNK_FILE_NAMES = {".ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini", "icon\r"}
SYSTEM_JUNK_FILE_PREFIXES = ("._", "~$")


def is_system_junk_file_name(name) -> bool:
    """判断是否为纯系统缓存文件（这类文件整理时静默忽略，不提示删除）。"""
    low = str(name or "").lower()
    return low in SYSTEM_JUNK_FILE_NAMES or low.startswith(SYSTEM_JUNK_FILE_PREFIXES)


def is_junk_file_name(name) -> bool:
    """判断文件名是否属于系统临时文件 / 下载残留。"""
    low = str(name or "").lower()
    if not low:
        return False
    if is_system_junk_file_name(low):
        return True
    return Path(low).suffix in JUNK_FILE_SUFFIXES

# 随应用打包的 ffprobe 路径；若不存在则回退到系统 PATH。
FFPROBE_BIN = DATA_DIR / "bin" / "ffprobe"

DEFAULT_SETTINGS = {
    "theme": "dark",
    "scraper_provider": "netease",
    "netease_cookie": "",
    # Emby 官方推荐：Artist/Album/曲目号 - 歌曲名（Emby 完全依赖内嵌标签，
    # 此结构最利于它把封面/nfo 写进对应目录）
    "organize_template": "{album_artist}/{album}/{track:02d} - {title}",
    "collision_policy": "skip",
    "backup_enabled": "1",
    "cover_download": "1",
    "lyrics_download": "1",
    "emby_url": "",
    "emby_api_key": "",
    "emby_user_id": "",
    # 本机路径 → Emby 路径前缀映射，每行一条「本机=>Emby」。用于单条目刷新时
    # 在 Emby 媒体库里定位对应项目；留空则直接使用本机路径匹配。
    "emby_path_map": "",
    # ---- 影视刮削（M2）----
    # TMDB API Key 由用户自行申请填入；留空时自动使用内置 mock Provider。
    "tmdb_api_key": "",
    "tmdb_language": "zh-CN",
    "tmdb_region": "CN",
    "video_provider_order": "tmdb,imdb",
    # 刮削专用代理（http://127.0.0.1:7897）。留空则直连；不影响浏览器访问本机服务。
    "video_proxy": "",
    # 自动刮削接受候选的最低分（0-100）。无年份条目会按可用维度重新标定。
    "video_match_threshold": "75",
    # 外挂字幕迁移时改成 Emby/Jellyfin 标准命名（zh-Hans/en/forced/sdh），
    # 并转成 UTF-8 无 BOM；设为 0 保留发布组原始后缀。
    "normalize_subtitle_names": "1",
    # 目录名写入 [tmdbid-xxx] / [imdbid-xxx]（默认关：自动命名不带 Provider ID）。
    "video_folder_provider_id": "0",
    # 分级取哪个/哪些地区，逗号分隔，按顺序命中即用。
    "certification_country": "CN,US",
    # OMDb 可选：配置后按 imdb_id 补评分/简介，未配置只落库 imdb_id。
    "omdb_api_key": "",
    # 图片与 NFO 写入策略
    "generate_nfo": "1",
    "overwrite_artwork": "0",
    "artwork_language": "zh-CN",
    # 刮削影视时顺带抓主题曲（Bangumi/Jikan），失败不影响主刮削
    "video_theme_scrape": "1",
    # 刮削后自动下载主题曲音频（Emby 可播放）：默认关闭，开启后写入 theme.mp3
    "video_theme_audio_auto": "0",
    # 默认刮削内容：下次选中候选时自动套用，减少重复勾选
    "video_scrape_auto_apply": "1",
    # 默认全部勾选（所有字段 + 所有图片类型）
    "video_scrape_content": (
        "title,original_title,year,release_date,overview,tagline,rating,runtime,"
        "genres,countries,languages,studios,networks,status,certification,"
        "poster,fanart,banner,season,thumb"
    ),
    "video_download_images": "1",
    "video_generate_nfo": "1",
    "video_no_overwrite": "0",
    # 刮削完成后自动按 Emby 规则整理文件名/目录（只改名归位，删除类仍需人工确认）
    "auto_organize": "0",
    # ---- 自动化流：扫描 → 自动刮削 → 自动整理 ----
    # 扫描是固定入口，永远启用；后两段按媒体类型独立开关。开启整理会同时
    # 开启刮削，避免出现「未匹配就先整理」的半成品状态。默认关闭，避免首次
    # 升级后一次全库扫描触发意料之外的批量网络请求。
    "auto_music_scrape": "0",
    "auto_music_organize": "0",
    "auto_movie_scrape": "0",
    "auto_movie_organize": "0",
    "auto_tv_scrape": "0",
    "auto_tv_organize": "0",
    # ---- 网盘 / 网络挂载源 ----
    # 网盘（Quark/OpenList → FUSE/NFS）上每个文件都要走一次远端往返：
    # 默认跳过 ffprobe，只按文件名判断分辨率/编码；需要精确码率时再打开。
    "probe_remote": "0",
    # 远端默认只读：只刮削元数据，不改名、不移动、不删除（远端重命名可能
    # 触发网盘风控，且失败时容易留下半成品目录）。确认要整理时改为 1。
    "allow_remote_write": "0",
    # 远端一次性写 NFO 的上限：超过则只写剧集级 NFO，避免上千次小文件写入
    "remote_nfo_limit": "200",
    # 远端一次性写分集剧照的上限：超过则按季均匀抽样写入，避免刮削阻塞在
    # 上千次图片下载/写入上（本地盘不受此限制）。
    "remote_thumb_limit": "300",
    # ---- 下载整理自动分类 ----
    # 视频自动初步整理：0 = 只生成方案不自动移动；1 = 识别到单文件电影/系列时自动迁移。
    "auto_ingest_video": "0",
    # 分类经验阈值：视频数 ≤ intake_movie_max 且有序列特征 → movie_series；
    # 视频数 ≥ intake_tv_min 且无集号但共享主标题 → tv。
    "intake_movie_max": "6",
    "intake_tv_min": "12",
    # 认剧环节选中候选后默认直接进入「对季」（1 开启，0 关闭）
    "ingest_auto_next_step": "1",
}
