from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import config


SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    image TEXT NOT NULL,
    caption TEXT NOT NULL,
    mood TEXT NOT NULL,
    scheduled_at TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending','posting','posted','scheduled_on_instagram','failed','manual_intervention_required')),
    selected_audio TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    actual_post_time TEXT,
    last_error TEXT,
    reel_path TEXT,
    reel_status TEXT NOT NULL DEFAULT 'missing',
    reel_generated_at TEXT,
    reel_generation_error TEXT,
    selected_audio_search TEXT,
    selected_audio_title TEXT,
    selected_audio_artist TEXT,
    selected_audio_duration TEXT,
    selected_audio_category TEXT,
    music_status TEXT NOT NULL DEFAULT 'missing',
    music_error TEXT,
    music_clip_status TEXT,
    music_clip_note TEXT,
    instagram_schedule_confirmed_at TEXT
)
"""


def connect() -> sqlite3.Connection:
    connection = sqlite3.connect(config.STATE_DB_FILE)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def migrate_from_json() -> None:
    """Create/update SQLite while preserving status from the existing posts.json."""
    source = json.loads(config.STATE_FILE.read_text(encoding="utf-8"))
    if len(source) != 50:
        raise RuntimeError(f"Expected 50 source records, found {len(source)}")
    with connect() as connection:
        table_row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='posts'").fetchone()
        if table_row and "scheduled_on_instagram" not in (table_row[0] or ""):
            connection.execute("ALTER TABLE posts RENAME TO posts_legacy")
            connection.execute(SCHEMA)
            legacy_columns = {row[1] for row in connection.execute("PRAGMA table_info(posts_legacy)")}
            new_columns = [
                "id", "image", "caption", "mood", "scheduled_at", "status", "selected_audio",
                "attempt_count", "actual_post_time", "last_error", "reel_path", "reel_status",
                "reel_generated_at", "reel_generation_error", "selected_audio_search",
                "selected_audio_title", "selected_audio_artist", "selected_audio_duration",
                "selected_audio_category", "music_status", "music_error", "music_clip_status", "music_clip_note",
                "instagram_schedule_confirmed_at",
            ]
            shared = [column for column in new_columns if column in legacy_columns]
            columns_sql = ",".join(shared)
            connection.execute(f"INSERT INTO posts ({columns_sql}) SELECT {columns_sql} FROM posts_legacy")
            connection.execute("DROP TABLE posts_legacy")
        connection.execute(SCHEMA)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(posts)")}
        for name, definition in (
            ("reel_path", "TEXT"),
            ("reel_status", "TEXT NOT NULL DEFAULT 'missing'"),
            ("reel_generated_at", "TEXT"),
            ("reel_generation_error", "TEXT"),
            ("selected_audio_search", "TEXT"),
            ("selected_audio_title", "TEXT"),
            ("selected_audio_artist", "TEXT"),
            ("selected_audio_duration", "TEXT"),
            ("selected_audio_category", "TEXT"),
            ("music_status", "TEXT NOT NULL DEFAULT 'missing'"),
            ("music_error", "TEXT"),
            ("music_clip_status", "TEXT"),
            ("music_clip_note", "TEXT"),
            ("instagram_schedule_confirmed_at", "TEXT"),
        ):
            if name not in columns:
                connection.execute(f"ALTER TABLE posts ADD COLUMN {name} {definition}")
        existing = {row["id"]: row for row in connection.execute("SELECT * FROM posts")}
        for record in source:
            post_id = int(record["id"])
            old = existing.get(post_id)
            status = old["status"] if old else record.get("status", "pending")
            if status not in {"pending", "posting", "posted", "scheduled_on_instagram", "failed", "manual_intervention_required"}:
                raise RuntimeError(f"Unsupported status for ID {post_id}: {status}")
            connection.execute(
                """INSERT INTO posts
                   (id,image,caption,mood,scheduled_at,status,selected_audio,attempt_count,actual_post_time,last_error,reel_path,reel_status,reel_generated_at,reel_generation_error,selected_audio_search,selected_audio_title,selected_audio_artist,selected_audio_duration,selected_audio_category,music_status,music_error,music_clip_status,music_clip_note,instagram_schedule_confirmed_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                     image=excluded.image, caption=excluded.caption, mood=excluded.mood""",
                (
                    post_id, record["image"], record.get("caption", record.get("instagram_caption", "")),
                    record.get("mood", ""), old["scheduled_at"] if old else (record.get("scheduled") if status == "posted" else None),
                    status, old["selected_audio"] if old else record.get("selected_audio"),
                    old["attempt_count"] if old else 0, old["actual_post_time"] if old else record.get("actual_datetime"),
                    old["last_error"] if old else record.get("error"),
                    old["reel_path"] if old else None, old["reel_status"] if old else "missing",
                    old["reel_generated_at"] if old else None, old["reel_generation_error"] if old else None,
                    old["selected_audio_search"] if old else None, old["selected_audio_title"] if old else None,
                    old["selected_audio_artist"] if old else None, old["selected_audio_duration"] if old else None,
                    old["selected_audio_category"] if old else None, old["music_status"] if old else "missing",
                    old["music_error"] if old else None,
                    old["music_clip_status"] if old else None, old["music_clip_note"] if old else None,
                    old["instagram_schedule_confirmed_at"] if old and "instagram_schedule_confirmed_at" in old.keys() else None,
                ),
            )

def rows() -> list[dict[str, Any]]:
    with connect() as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM posts ORDER BY id")]


def clear_pending_schedules() -> int:
    with connect() as connection:
        cursor = connection.execute("UPDATE posts SET scheduled_at=NULL WHERE status='pending'")
        return cursor.rowcount


def get_post(post_id: int) -> dict[str, Any] | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        return dict(row) if row else None


def eligible_pending(limit: int) -> list[dict[str, Any]]:
    with connect() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM posts WHERE status='pending' AND scheduled_at IS NULL ORDER BY id LIMIT ?", (limit,)
        )]


def mark_scheduled_on_instagram(post_id: int, scheduled_at: str, confirmed_at: str | None = None) -> None:
    with connect() as connection:
        connection.execute(
            """UPDATE posts SET status='scheduled_on_instagram', scheduled_at=? ,
               instagram_schedule_confirmed_at=? WHERE id=? AND status IN ('pending','posting')""",
            (scheduled_at, confirmed_at or datetime.now(ZoneInfo(config.TIMEZONE)).isoformat(), post_id),
        )


def update_reel(post_id: int, *, path: str | None, status: str, generated_at: str | None = None, error: str | None = None) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE posts SET reel_path=?, reel_status=?, reel_generated_at=?, reel_generation_error=? WHERE id=?",
            (path, status, generated_at, error, post_id),
        )


def update_music(post_id: int, *, status: str, search: str | None = None, title: str | None = None,
                 artist: str | None = None, duration: str | None = None, category: str | None = None,
                 error: str | None = None) -> None:
    with connect() as connection:
        connection.execute(
            """UPDATE posts SET selected_audio_search=?, selected_audio_title=?, selected_audio_artist=?,
               selected_audio_duration=?, selected_audio_category=?, music_status=?, music_error=? WHERE id=?""",
            (search, title, artist, duration, category, status, error, post_id),
        )


def update_music_clip(post_id: int, status: str, note: str) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE posts SET music_clip_status=?, music_clip_note=? WHERE id=?",
            (status, note, post_id),
        )


def set_schedule(post_id: int, scheduled_at: str | None) -> None:
    with connect() as connection:
        row = connection.execute("SELECT status FROM posts WHERE id=?", (post_id,)).fetchone()
        if not row:
            raise RuntimeError(f"Post ID {post_id:02d} does not exist")
        if row["status"] != "pending":
            raise RuntimeError(f"Post ID {post_id:02d} is {row['status']}; only pending posts can be scheduled")
        connection.execute("UPDATE posts SET scheduled_at=? WHERE id=? AND status='pending'", (scheduled_at, post_id))


def scheduled_rows(now: datetime | None = None, hours: int | None = None) -> list[dict[str, Any]]:
    with connect() as connection:
        rows = [dict(row) for row in connection.execute(
            "SELECT * FROM posts WHERE status='pending' AND scheduled_at IS NOT NULL ORDER BY scheduled_at, id"
        )]
    if now is None:
        return rows
    result = []
    limit = now.timestamp() + hours * 3600 if hours is not None else None
    for row in rows:
        scheduled = datetime.fromisoformat(row["scheduled_at"])
        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(tzinfo=now.tzinfo)
        if scheduled >= now and (limit is None or scheduled.timestamp() <= limit):
            result.append(row)
    return result


def due_rows(now: datetime) -> list[dict[str, Any]]:
    with connect() as connection:
        result = []
        for row in connection.execute(
            "SELECT * FROM posts WHERE status='pending' AND scheduled_at IS NOT NULL ORDER BY scheduled_at, id"
        ):
            scheduled = datetime.fromisoformat(row["scheduled_at"])
            if scheduled.tzinfo is None:
                scheduled = scheduled.replace(tzinfo=now.tzinfo)
            if scheduled <= now:
                result.append(dict(row))
        return result


def claim_post(post_id: int) -> bool:
    """Atomically claim only a pending post; posted records can never be claimed."""
    with connect() as connection:
        cursor = connection.execute(
            "UPDATE posts SET status='posting', attempt_count=attempt_count+1 WHERE id=? AND status='pending'",
            (post_id,),
        )
        return cursor.rowcount == 1


def mark_posted(post_id: int, selected_audio: str | None) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE posts SET status='posted', selected_audio=?, actual_post_time=?, last_error=NULL WHERE id=? AND status='posting'",
            (selected_audio, datetime.now(ZoneInfo(config.TIMEZONE)).isoformat(), post_id),
        )


def mark_manual_intervention(post_id: int, error: str) -> None:
    with connect() as connection:
        connection.execute(
            "UPDATE posts SET status='manual_intervention_required', last_error=?, music_status='manual_intervention_required', music_error=? WHERE id=? AND status IN ('pending','posting')",
            (error, error, post_id),
        )


def restore_pending_after_music(post_id: int) -> None:
    """Release a music-only intervention after the user supplies exact music."""
    with connect() as connection:
        connection.execute(
            """UPDATE posts SET status='pending', last_error=NULL, music_error=NULL
               WHERE id=? AND status='manual_intervention_required'
                 AND music_status='ready'""",
            (post_id,),
        )


def reset_unconfirmed_local_queue() -> tuple[list[int], list[dict[str, Any]]]:
    """Clear only local scheduling state; preserve confirmed Instagram state."""
    with connect() as connection:
        preserved = [dict(row) for row in connection.execute(
            "SELECT * FROM posts WHERE status IN ('posted','scheduled_on_instagram') ORDER BY id"
        )]
        cleared = [row[0] for row in connection.execute(
            "SELECT id FROM posts WHERE status NOT IN ('posted','scheduled_on_instagram') ORDER BY id"
        )]
        connection.execute(
            """UPDATE posts SET status='pending', scheduled_at=NULL,
               instagram_schedule_confirmed_at=NULL, actual_post_time=NULL,
               last_error=NULL WHERE status NOT IN ('posted','scheduled_on_instagram')"""
        )
    return cleared, preserved
