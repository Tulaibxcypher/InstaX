from __future__ import annotations

import config
import db


class MusicUnavailable(RuntimeError):
    pass


def prepare_user_music(post: dict, music_name: str | None) -> dict | None:
    """Store music supplied by the user; never search, infer, or substitute."""
    supplied = (music_name or "").strip()
    if not supplied:
        db.update_music(
            post["id"], status="required", search=None, title=None, artist=None,
            duration=None, category=None, error="MUSIC_REQUIRED: provide the exact native Instagram music name.",
        )
        db.update_music_clip(post["id"], "pending", "Music must be selected manually in Instagram; its highlighted/default clip will be retained.")
        return None

    db.update_music(
        post["id"], status="ready", search=supplied, title=supplied, artist=None,
        duration=None, category="user_supplied",
    )
    db.restore_pending_after_music(post["id"])
    db.update_music_clip(post["id"], "pending", "User supplied the exact track; select it manually in Instagram and retain the highlighted/default clip.")
    return {"id": "USER_SUPPLIED", "title": supplied, "artist": "", "duration": ""}
