"""Local playlist CRUD services."""
from db import connect, now, row_to_dict


def list_playlists():
    with connect() as conn:
        rows = conn.execute(
            "SELECT p.*, COUNT(pt.track_id) AS track_count "
            "FROM playlists p LEFT JOIN playlist_tracks pt ON pt.playlist_id=p.id "
            "GROUP BY p.id ORDER BY p.updated_at DESC"
        ).fetchall()
    return [row_to_dict(r) for r in rows]


def get_playlist(playlist_id, with_tracks=True):
    with connect() as conn:
        row = conn.execute("SELECT * FROM playlists WHERE id=?", (playlist_id,)).fetchone()
        if not row:
            return None
        result = row_to_dict(row)
        if with_tracks:
            tracks = conn.execute(
                "SELECT t.* FROM playlist_tracks pt JOIN tracks t ON t.id=pt.track_id "
                "WHERE pt.playlist_id=? ORDER BY pt.position, pt.track_id",
                (playlist_id,),
            ).fetchall()
            result["tracks"] = [row_to_dict(t) for t in tracks]
    return result


def create_playlist(name, track_ids=None):
    name = (name or "").strip() or "未命名歌单"
    ts = now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO playlists(name, created_at, updated_at) VALUES(?,?,?)",
            (name, ts, ts),
        )
        pid = cur.lastrowid
        for pos, tid in enumerate(track_ids or []):
            conn.execute(
                "INSERT OR IGNORE INTO playlist_tracks(playlist_id, track_id, position) VALUES(?,?,?)",
                (pid, tid, pos),
            )
    return get_playlist(pid)


def rename_playlist(playlist_id, name):
    with connect() as conn:
        conn.execute(
            "UPDATE playlists SET name=?, updated_at=? WHERE id=?",
            ((name or "").strip() or "未命名歌单", now(), playlist_id),
        )
    return get_playlist(playlist_id)


def delete_playlist(playlist_id):
    with connect() as conn:
        conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))


def set_playlist_tracks(playlist_id, track_ids):
    """Replace the full ordered track list of a playlist."""
    with connect() as conn:
        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (playlist_id,))
        for pos, tid in enumerate(track_ids):
            conn.execute(
                "INSERT OR IGNORE INTO playlist_tracks(playlist_id, track_id, position) VALUES(?,?,?)",
                (playlist_id, tid, pos),
            )
        conn.execute("UPDATE playlists SET updated_at=? WHERE id=?", (now(), playlist_id))
    return get_playlist(playlist_id)


def add_tracks(playlist_id, track_ids):
    with connect() as conn:
        max_pos = conn.execute(
            "SELECT COALESCE(MAX(position), -1) FROM playlist_tracks WHERE playlist_id=?",
            (playlist_id,),
        ).fetchone()[0]
        for offset, tid in enumerate(track_ids, 1):
            conn.execute(
                "INSERT OR IGNORE INTO playlist_tracks(playlist_id, track_id, position) VALUES(?,?,?)",
                (playlist_id, tid, max_pos + offset),
            )
        conn.execute("UPDATE playlists SET updated_at=? WHERE id=?", (now(), playlist_id))
    return get_playlist(playlist_id)


def remove_track(playlist_id, track_id):
    with connect() as conn:
        conn.execute(
            "DELETE FROM playlist_tracks WHERE playlist_id=? AND track_id=?",
            (playlist_id, track_id),
        )
        conn.execute("UPDATE playlists SET updated_at=? WHERE id=?", (now(), playlist_id))
    return get_playlist(playlist_id)


def record_sync(playlist_id, result):
    with connect() as conn:
        conn.execute(
            "UPDATE playlists SET last_sync_at=?, last_sync_result=? WHERE id=?",
            (now(), result, playlist_id),
        )
