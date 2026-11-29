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
    ".flv", ".webm", ".mpg", ".mpeg", ".3gp", ".vob",
}

# 随应用打包的 ffprobe 路径；若不存在则回退到系统 PATH。
FFPROBE_BIN = DATA_DIR / "bin" / "ffprobe"

DEFAULT_SETTINGS = {
    "theme": "system",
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
    # 分级取哪个/哪些地区，逗号分隔，按顺序命中即用。
    "certification_country": "CN,US",
    # OMDb 可选：配置后按 imdb_id 补评分/简介，未配置只落库 imdb_id。
    "omdb_api_key": "",
    # 图片与 NFO 写入策略
    "generate_nfo": "1",
    "overwrite_artwork": "0",
    "artwork_language": "zh-CN",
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
}
