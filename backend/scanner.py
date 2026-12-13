"""Directory scanning and local index maintenance."""
import hashlib
import os
from pathlib import Path

from config import AUDIO_EXTENSIONS, COVER_DIR, is_junk_file_name
from db import connect, now
from metadata import field_snapshot, read_metadata

TRACK_COLUMNS = (
    "source_id", "path", "rel_path", "mtime", "size", "format", "title",
    "artist", "album_artist", "album", "genre", "year", "track", "disc",
    "composer", "comment", "lyrics", "language", "bpm", "copyright",
    "has_cover", "cover_path", "duration", "bitrate", "sample_rate",
    "channels", "updated_at",
)


def _save_cover(track_path, meta):
    data = meta.get("cover")
    if not data:
        return None
    ext = ".png" if data[:4] == b"\x89PNG" else ".jpg"
    name = hashlib.md5(str(track_path).encode("utf-8")).hexdigest() + ext
    target = COVER_DIR / name
    try:
        if not target.exists() or target.stat().st_size != len(data):
            target.write_bytes(data)
        return str(target)
    except Exception:
        return None


def scan_source(source_id, root, report=None, cancelled=None):
    """Scan one source directory. Returns (added, updated, removed, errors)."""
    root = Path(root)
    added = updated = removed = 0
    errors = []
    seen = set()
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in filenames:
            if is_junk_file_name(filename):
                continue
            if Path(filename).suffix.lower() in AUDIO_EXTENSIONS:
                files.append(Path(dirpath) / filename)
    total = len(files)

    with connect() as conn:
        existing = {
            r["path"]: dict(r)
            for r in conn.execute(
                "SELECT * FROM tracks WHERE source_id=?", (source_id,)
            ).fetchall()
        }

    for index, path in enumerate(files, 1):
        if cancelled and cancelled():
            break
        try:
            stat = path.stat()
            path_str = str(path)
            seen.add(path_str)
            old = existing.get(path_str)
            if old and abs(old["mtime"] - stat.st_mtime) < 0.001 and old["size"] == stat.st_size:
                continue
            meta = read_metadata(path)
            cover_path = old.get("cover_path") if old else None
            if meta.get("cover"):
                cover_path = _save_cover(path_str, meta) or cover_path
            values = {
                "source_id": source_id,
                "path": path_str,
                "rel_path": str(path.relative_to(root)),
                "mtime": stat.st_mtime,
                "size": stat.st_size,
                "format": meta.get("format", ""),
                "title": meta.get("title", "") or path.stem,
                "artist": meta.get("artist", ""),
                "album_artist": meta.get("album_artist", ""),
                "album": meta.get("album", ""),
                "genre": meta.get("genre", ""),
                "year": meta.get("year", ""),
                "track": meta.get("track", ""),
                "disc": meta.get("disc", ""),
                "composer": meta.get("composer", ""),
                "comment": meta.get("comment", ""),
                "lyrics": meta.get("lyrics", ""),
                "language": meta.get("language", ""),
                "bpm": meta.get("bpm", ""),
                "copyright": meta.get("copyright", ""),
                "has_cover": 1 if cover_path else 0,
                "cover_path": cover_path,
                "duration": meta.get("duration"),
                "bitrate": meta.get("bitrate"),
                "sample_rate": meta.get("sample_rate"),
                "channels": meta.get("channels"),
                "updated_at": now(),
            }
            with connect() as conn:
                if old:
                    conn.execute(
                        "UPDATE tracks SET "
                        + ", ".join(f"{k}=?" for k in TRACK_COLUMNS if k != "source_id")
                        + " WHERE id=?",
                        [values[k] for k in TRACK_COLUMNS if k != "source_id"] + [old["id"]],
                    )
                    updated += 1
                else:
                    conn.execute(
                        "INSERT INTO tracks(" + ",".join(TRACK_COLUMNS) + ") VALUES("
                        + ",".join("?" for _ in TRACK_COLUMNS) + ")",
                        [values[k] for k in TRACK_COLUMNS],
                    )
                    added += 1
        except Exception as exc:
            errors.append(f"{path}: {exc}")
        if report:
            report(done=index, message=f"扫描 {index}/{total}")

    with connect() as conn:
        stale = [i for p, i in ((p, r["id"]) for p, r in existing.items()) if p not in seen]
        if stale:
            conn.executemany("DELETE FROM tracks WHERE id=?", [(i,) for i in stale])
            removed = len(stale)
        conn.execute("UPDATE sources SET last_scan_at=? WHERE id=?", (now(), source_id))
    return {"added": added, "updated": updated, "removed": removed, "errors": errors, "total": total}
