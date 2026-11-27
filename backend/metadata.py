"""Local audio tag reading/writing. Never uploads file content anywhere."""
import base64
import re
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.id3 import (
    APIC, COMM, TALB, TCOM, TCOP, TDRC, TIT2, TLAN, TBPM, TCON, TPE1, TPE2,
    TPOS, TRCK, USLT,
)
from mutagen.flac import Picture
from mutagen.mp4 import MP4, MP4Cover

TEXT_FIELDS = (
    "title", "artist", "album_artist", "album", "genre", "year", "track",
    "disc", "composer", "comment", "lyrics", "language", "bpm", "copyright",
)

ID3_MAP = {
    "title": "TIT2", "artist": "TPE1", "album_artist": "TPE2", "album": "TALB",
    "genre": "TCON", "year": "TDRC", "track": "TRCK", "disc": "TPOS",
    "composer": "TCOM", "comment": "COMM", "lyrics": "USLT", "language": "TLAN",
    "bpm": "TBPM", "copyright": "TCOP",
}
VORBIS_MAP = {
    "title": ("title",), "artist": ("artist",), "album_artist": ("albumartist", "album artist"),
    "album": ("album",), "genre": ("genre",), "year": ("date", "year"),
    "track": ("tracknumber", "track"), "disc": ("discnumber", "disc"),
    "composer": ("composer",), "comment": ("comment", "description"),
    "lyrics": ("lyrics", "unsyncedlyrics"), "language": ("language",),
    "bpm": ("bpm",), "copyright": ("copyright",),
}
MP4_MAP = {
    "title": ("\u00a9nam",), "artist": ("\u00a9ART",), "album_artist": ("aART",),
    "album": ("\u00a9alb",), "genre": ("\u00a9gen",), "year": ("\u00a9day",),
    "track": ("trkn",), "disc": ("disk",), "composer": ("\u00a9wrt",),
    "comment": ("\u00a9cmt",), "lyrics": ("\u00a9lyr",), "language": ("\u00a9lan",),
    "bpm": ("tmpo",), "copyright": ("cprt",),
}


def _first(values):
    if values is None:
        return ""
    if isinstance(values, (list, tuple)):
        values = list(values)
        return str(values[0]) if values else ""
    return str(values)


def _id3_value(frame):
    if frame is None:
        return ""
    if hasattr(frame, "text"):
        text = frame.text
        if isinstance(text, (list, tuple)):
            return str(text[0]) if text else ""
        return str(text)
    return str(frame)


def _vorbis_value(tags, keys):
    for key in keys:
        if key in tags:
            value = tags[key]
            if isinstance(value, (list, tuple)):
                return str(value[0]) if value else ""
            return str(value)
    return ""


def _mp4_value(tags, keys):
    for key in keys:
        if key in tags:
            value = tags[key]
            if isinstance(value, (list, tuple)):
                if not value:
                    return ""
                item = value[0]
                if isinstance(item, tuple):
                    return f"{item[0]}/{item[1]}" if len(item) > 1 and item[1] else str(item[0])
                return str(item)
            return str(value)
    return ""


def _asf_value(tags, keys):
    for key in keys:
        if key in tags:
            attr = tags[key]
            if isinstance(attr, (list, tuple)):
                attr = attr[0] if attr else None
            return str(getattr(attr, "value", attr)) if attr is not None else ""
    return ""


def _kind(audio):
    tags = getattr(audio, "tags", None)
    if tags is None:
        return "none"
    name = type(tags).__name__
    if name in ("ID3",):
        return "id3"
    if isinstance(audio, MP4):
        return "mp4"
    if name in ("ASF",):
        return "asf"
    if hasattr(tags, "pictures") or name in ("VCFLACDict", "OggVorbis", "OggOpus", "APEv2"):
        return "vorbis"
    if hasattr(tags, "pictures"):
        return "vorbis"
    return "generic"


def read_metadata(path):
    """Return all editable fields, technical info and embedded cover bytes."""
    result = {k: "" for k in TEXT_FIELDS}
    result.update({
        "format": "", "duration": None, "bitrate": None, "sample_rate": None,
        "channels": None, "tag_type": "none", "cover": None, "cover_mime": None,
        "supported": False,
    })
    try:
        audio = MutagenFile(path)
    except Exception as exc:
        result["error"] = str(exc)
        return result
    if audio is None:
        result["error"] = "unsupported format"
        return result

    result["supported"] = True
    info = getattr(audio, "info", None)
    if info is not None:
        result["duration"] = round(float(getattr(info, "length", 0) or 0), 2)
        result["bitrate"] = int((getattr(info, "bitrate", 0) or 0) / 1000)
        result["sample_rate"] = int(getattr(info, "sample_rate", 0) or 0)
        result["channels"] = int(getattr(info, "channels", 0) or 0)
    mime = getattr(audio, "mime", None)
    if isinstance(mime, (list, tuple)) and mime:
        result["format"] = str(mime[0]).split("/")[-1].upper()
    else:
        result["format"] = type(audio).__name__.replace("ID3", "").upper()

    kind = _kind(audio)
    result["tag_type"] = kind
    tags = getattr(audio, "tags", None)
    if tags is None:
        return result

    try:
        if kind == "id3":
            for field, frame_id in ID3_MAP.items():
                if frame_id == "COMM":
                    frames = tags.getall("COMM")
                    result[field] = _id3_value(frames[0]) if frames else ""
                elif frame_id == "USLT":
                    frames = tags.getall("USLT")
                    result[field] = _id3_value(frames[0]) if frames else ""
                else:
                    result[field] = _id3_value(tags.get(frame_id))
            covers = tags.getall("APIC")
            if covers:
                result["cover"] = covers[0].data
                result["cover_mime"] = covers[0].mime
        elif kind == "vorbis":
            for field, keys in VORBIS_MAP.items():
                result[field] = _vorbis_value(tags, keys)
            pictures = getattr(audio, "pictures", None) or []
            if pictures:
                result["cover"] = pictures[0].data
                result["cover_mime"] = pictures[0].mime
            elif "metadata_block_picture" in tags:
                try:
                    pic = Picture(base64.b64decode(_first(tags["metadata_block_picture"])))
                    result["cover"] = pic.data
                    result["cover_mime"] = pic.mime
                except Exception:
                    pass
        elif kind == "mp4":
            for field, keys in MP4_MAP.items():
                result[field] = _mp4_value(tags, keys)
            covrs = tags.get("covr")
            if covrs:
                result["cover"] = bytes(covrs[0])
                result["cover_mime"] = "image/jpeg" if covrs[0].imageformat == MP4Cover.FORMAT_JPEG else "image/png"
        elif kind == "asf":
            keys = {
                "title": ("Title",), "artist": ("Author",), "album_artist": ("AlbumArtist",),
                "album": ("AlbumTitle",), "genre": ("Genre",), "year": ("Year",),
                "composer": ("Composer",), "comment": ("Description",),
                "lyrics": ("Lyrics",), "language": ("Language",),
            }
            for field, names in keys.items():
                result[field] = _asf_value(tags, names)
        else:
            for field in TEXT_FIELDS:
                try:
                    result[field] = _first(tags.get(field))
                except Exception:
                    pass
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _set_id3(tags, updates, cover_bytes=None, cover_mime=None, remove_cover=False):
    from mutagen.id3 import Encoding
    for field, value in updates.items():
        frame_id = ID3_MAP.get(field)
        if not frame_id:
            continue
        if not value:
            if frame_id in ("COMM", "USLT"):
                tags.delall(frame_id)
            else:
                tags.delall(frame_id)
            continue
        if frame_id == "COMM":
            tags.setall("COMM", [COMM(encoding=3, lang="eng", desc="", text=str(value))])
        elif frame_id == "USLT":
            tags.setall("USLT", [USLT(encoding=3, lang="eng", desc="", text=str(value))])
        else:
            frame_cls = {"TIT2": TIT2, "TPE1": TPE1, "TPE2": TPE2, "TALB": TALB,
                         "TCON": TCON, "TDRC": TDRC, "TRCK": TRCK, "TPOS": TPOS,
                         "TCOM": TCOM, "TLAN": TLAN, "TBPM": TBPM, "TCOP": TCOP}[frame_id]
            tags.setall(frame_id, [frame_cls(encoding=Encoding.UTF8, text=str(value))])
    if remove_cover:
        tags.delall("APIC")
    elif cover_bytes:
        tags.setall("APIC", [APIC(encoding=3, mime=cover_mime or "image/jpeg", type=3, desc="", data=cover_bytes)])


def _set_vorbis(audio, tags, updates, cover_bytes=None, cover_mime=None, remove_cover=False):
    for field, value in updates.items():
        keys = VORBIS_MAP.get(field)
        if not keys:
            continue
        for key in keys:
            if key in tags:
                del tags[key]
        if value:
            tags[keys[0]] = str(value)
    if remove_cover and hasattr(audio, "clear_pictures"):
        audio.clear_pictures()
    elif cover_bytes and hasattr(audio, "pictures") and cover_bytes[:1] == b"\xff":
        try:
            pic = Picture()
            pic.type = 3
            pic.mime = cover_mime or "image/jpeg"
            pic.data = cover_bytes
            audio.clear_pictures()
            audio.add_picture(pic)
        except Exception:
            pass


def _set_mp4(tags, updates, cover_bytes=None, cover_mime=None, remove_cover=False):
    for field, value in updates.items():
        keys = MP4_MAP.get(field)
        if not keys:
            continue
        key = keys[0]
        if not value:
            if key in tags:
                del tags[key]
            continue
        if key in ("trkn", "disk"):
            match = re.match(r"^(\d+)(?:/(\d+))?$", str(value).strip())
            if match:
                tags[key] = [(int(match.group(1)), int(match.group(2) or 0))]
        elif key == "tmpo":
            if str(value).isdigit():
                tags[key] = [int(value)]
        else:
            tags[key] = [str(value)]
    if remove_cover:
        if "covr" in tags:
            del tags["covr"]
    elif cover_bytes:
        fmt = MP4Cover.FORMAT_PNG if cover_bytes[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
        tags["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]


def write_metadata(path, updates, cover_bytes=None, cover_mime=None, remove_cover=False):
    """Write only supplied fields. Caller is responsible for backing up first."""
    audio = MutagenFile(path)
    if audio is None:
        raise ValueError("unsupported format")
    kind = _kind(audio)
    tags = getattr(audio, "tags", None)
    if kind == "none":
        if Path(path).suffix.lower() != ".mp3":
            raise ValueError("该格式没有现有标签，暂不支持直接写入；请先初始化标签")
        from mutagen.id3 import ID3
        tags = ID3()
        audio.tags = tags
        kind = "id3"
    if kind == "id3":
        _set_id3(tags, updates, cover_bytes, cover_mime, remove_cover)
    elif kind == "vorbis":
        _set_vorbis(audio, tags, updates, cover_bytes, cover_mime, remove_cover)
    elif kind == "mp4":
        _set_mp4(tags, updates, cover_bytes, cover_mime, remove_cover)
    else:
        raise ValueError(f"writing tags is not supported for {kind}")
    audio.save()
    return read_metadata(path)


def field_snapshot(meta):
    return {k: meta.get(k, "") for k in TEXT_FIELDS} | {
        "has_cover": bool(meta.get("cover")),
    }
