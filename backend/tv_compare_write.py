"""Apply confirmed 季/集 mappings from the TV compare table to local episodes.

Only the rows the user confirmed are written; every update is constrained by
local_id so a stale mapping can never touch the wrong episode.
"""
from db import connect, now, row_to_dict


def apply_compare(media_id, mappings, clear_locks=False):
    """Persist selected comparison rows.

    Each mapping: {local_id, season, episode, title, air_date, tmdb_episode_id}
    A local_id of None/0 with season+episode creates a placeholder episode when
    requested (not used by the UI by default).
    """
    updated = []
    with connect() as conn:
        for m in mappings or []:
            local_id = m.get("local_id")
            if not local_id:
                continue
            # Verify this episode belongs to the requested title.
            row = conn.execute(
                "SELECT id FROM tv_episodes WHERE id=? AND title_id=?",
                (local_id, media_id),
            ).fetchone()
            if not row:
                continue
            fields = []
            vals = []
            for key, col in (
                ("season", "season_number"),
                ("episode", "episode_number"),
                ("title", "title"),
                ("air_date", "air_date"),
                ("tmdb_episode_id", "tmdb_id"),
            ):
                if key in m and m[key] is not None:
                    fields.append(f"{col}=?")
                    vals.append(m[key])
            if not fields:
                continue
            fields.append("updated_at=?")
            vals.append(now())
            vals.append(local_id)
            conn.execute(
                f"UPDATE tv_episodes SET {', '.join(fields)} WHERE id=?", vals
            )
            updated.append(local_id)
    return {"updated": len(updated), "ids": updated}
