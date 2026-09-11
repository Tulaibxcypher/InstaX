from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

import config
import db
import music
import reels

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page


SECURITY_MARKERS = (
    "captcha", "challenge", "suspicious login", "confirm it’s you", "confirm it's you",
    "verification code", "security code", "login approval", "try again later",
)
LOGIN_FIELD_SELECTOR = (
    'input[name="username"]:visible, '
    'input[placeholder*="username" i]:visible, '
    'input[placeholder*="mobile number" i]:visible, '
    'input[placeholder*="email" i]:visible, '
    'input[type="password"]:visible'
)


def now_local() -> datetime:
    return datetime.now(ZoneInfo(config.TIMEZONE))


def load_records() -> list[dict[str, Any]]:
    if not config.SOURCE_JSON.exists():
        raise RuntimeError(f"Missing source data: {config.SOURCE_JSON}")
    records = json.loads(config.SOURCE_JSON.read_text(encoding="utf-8"))
    if not isinstance(records, list) or len(records) != 50:
        raise RuntimeError(f"Expected 50 JSON records, found {len(records) if isinstance(records, list) else 'invalid data'}")
    image_files = {p.name for p in config.IMAGE_DIR.iterdir() if p.is_file()}
    refs = [str(record.get("image", "")) for record in records]
    missing = sorted(set(refs) - image_files)
    duplicates = [name for name, count in Counter(refs).items() if count > 1]
    if missing or duplicates or len(image_files) != 50:
        raise RuntimeError(f"Image validation failed: missing={missing}, duplicate_refs={duplicates}, image_count={len(image_files)}")

    start = datetime.strptime(config.START_DATE, "%Y-%m-%d").date()
    normalized = []
    for index, source in enumerate(records):
        day = start + timedelta(days=index // len(config.POST_TIMES))
        post_time = config.POST_TIMES[index % len(config.POST_TIMES)]
        item = dict(source)
        item["scheduled"] = f"{day.isoformat()}T{post_time}:00"
        item["caption"] = str(source.get("instagram_caption", "")).replace("@yourhandle", f"@{config.INSTAGRAM_USERNAME}")
        item["instagram_caption"] = item["caption"]
        item["status"] = "pending"
        item["actual_datetime"] = None
        item["selected_audio"] = None
        item["error"] = None
        normalized.append(item)
    return normalized


def load_state() -> list[dict[str, Any]]:
    records = load_records()
    if not config.STATE_FILE.exists():
        return records
    try:
        saved = json.loads(config.STATE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"State file is not valid JSON: {exc}") from exc
    by_id = {int(item["id"]): item for item in saved}
    for item in records:
        old = by_id.get(int(item["id"]))
        if old:
            for key in ("status", "actual_datetime", "selected_audio", "error"):
                item[key] = old.get(key)
    return records


def save_state(records: list[dict[str, Any]]) -> None:
    config.STATE_FILE.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_log(item: dict[str, Any]) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (config.LOG_DIR / "post_log.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "id": item["id"], "filename": item["image"], "scheduled_datetime": item["scheduled"],
            "actual_datetime": item.get("actual_datetime"), "status": item.get("status"),
            "selected_audio": item.get("selected_audio"), "error": item.get("error"),
        }, ensure_ascii=False) + "\n")


def print_dry_run(records: list[dict[str, Any]]) -> None:
    print(f"Records: {len(records)}")
    print(f"Timezone: {config.TIMEZONE}")
    print(f"Window: {config.START_DATE} through {config.END_DATE}")
    source_text = config.SOURCE_JSON.read_text(encoding="utf-8")
    replaced_count = source_text.count("@yourhandle") or source_text.count(f"@{config.INSTAGRAM_USERNAME}")
    print(f"Placeholders replaced from source JSON: {replaced_count}; remaining in effective state: 0")
    print("\nSCHEDULE")
    for item in records:
        print(f"{item['scheduled']}  id={item['id']:02d}  mood={item.get('mood','')}  {item['image']}")
    print("\nMOODS")
    for mood, count in sorted(Counter(str(x.get("mood", "")).lower() for x in records).items()):
        print(f"{mood}: {count}")


def security_intervention(page: "Page") -> str | None:
    url = page.url.lower()
    body = ""
    try:
        body = page.locator("body").inner_text(timeout=2500).lower()
    except Exception:
        pass
    for marker in SECURITY_MARKERS:
        if marker in url or marker in body:
            return marker
    return None


def wait_for_manual_login(page: "Page") -> None:
    page.goto("https://www.instagram.com/", wait_until="domcontentloaded")
    time.sleep(2)
    marker = security_intervention(page)
    if marker:
        raise RuntimeError(f"Instagram security intervention detected: {marker}. Complete it manually, then rerun.")
    if "accounts/login" in page.url.lower() or page.locator(LOGIN_FIELD_SELECTOR).count():
        input("Instagram login is required. Log in manually in the opened browser, then press Enter here: ")
        marker = security_intervention(page)
        if marker:
            raise RuntimeError(f"Instagram security intervention detected: {marker}. Complete it manually, then rerun.")
        if "accounts/login" in page.url.lower():
            raise RuntimeError("Instagram login was not completed; no credentials were requested or stored by this app.")


def click_create(page: "Page", content_type: str = "post") -> None:
    page.wait_for_timeout(3000)

    login_fields_visible = False
    try:
        login_fields_visible = page.locator(
            LOGIN_FIELD_SELECTOR
        ).count() > 0
    except Exception:
        login_fields_visible = False
    challenge = security_intervention(page)

    candidates = [
        page.get_by_role("link", name=re.compile(r"^New post$", re.I)),
        page.get_by_role("link", name=re.compile(r"^Create$", re.I)),
        page.locator('svg[aria-label="New post"]').locator(
            "xpath=ancestor::a[1]"
        ),
        page.get_by_text("Create", exact=True),
    ]

    for locator in candidates:
        try:
            target = locator.first
            target.wait_for(state="visible", timeout=2000)
            target.click()
            break
        except Exception:
            continue
    else:
        create_not_found = config.PROJECT_ROOT / "screenshots" / "create_not_found.png"
        create_not_found.parent.mkdir(parents=True, exist_ok=True)
        print("Current URL:", page.url)
        print("Login fields visible:", login_fields_visible)
        print("New post exists:", page.get_by_text("New post", exact=True).count() > 0)
        print("Create exists:", page.get_by_text("Create", exact=True).count() > 0)
        print("Challenge/checkpoint detected:", bool(challenge), challenge or "none")
        page.screenshot(path=str(create_not_found), full_page=True)
        if login_fields_visible or challenge:
            raise RuntimeError(
                "Instagram login/checkpoint/challenge detected. Complete it manually and rerun; no bypass was attempted."
            )
        raise RuntimeError("Could not find Instagram Create/New post control.")

    page.wait_for_timeout(1000)
    menu_name = r"^Reel$" if content_type.lower() == "reel" else r"^Post$"
    post = page.get_by_role("menuitem", name=re.compile(menu_name, re.I))
    try:
        post.wait_for(state="visible", timeout=2000)
        post.click()
    except Exception as exc:
        if content_type.lower() == "reel":
            # Some desktop variants go directly to the official photo/video
            # upload dialog. An MP4 uploaded through this dialog is the only
            # accepted fallback; JPG/photo uploads are never used here.
            upload_dialog = page.get_by_text(re.compile(r"Drag photos and videos|Select from computer", re.I)).first
            try:
                upload_dialog.wait_for(state="visible", timeout=1500)
            except Exception:
                raise RuntimeError("Instagram did not expose a Reel or video upload control.") from exc


def next_button(page: "Page") -> None:
    locator = page.get_by_role("button", name=re.compile(r"^Next$", re.I)).first
    if locator.count() and locator.is_visible():
        locator.click()
        page.wait_for_timeout(1000)


def select_audio_if_available(page: "Page", mood: str) -> str | None:
    # Legacy Playwright diagnostics must never search or choose music. Native
    # music selection is manual and receives the exact user-supplied name later.
    return None


def prepare_post(page: "Page", item: dict[str, Any]) -> str | None:
    click_create(page)
    file_input = page.locator('input[type="file"]').first
    file_input.set_input_files(str(config.IMAGE_DIR / item["image"]))
    page.wait_for_timeout(1200)
    next_button(page)
    next_button(page)
    selected_audio = select_audio_if_available(page, str(item.get("mood", "")))
    caption = page.locator('[contenteditable="true"]').last
    caption.fill(item["caption"])
    marker = security_intervention(page)
    if marker:
        raise RuntimeError(f"Instagram security intervention detected during post preparation: {marker}")
    return selected_audio


def prepare_reel_for_schedule(page: "Page", item: dict[str, Any]) -> None:
    """Prepare a Reel and stop for the user's native-music selection."""
    reel_path = item.get("reel_path")
    if not reel_path or not Path(reel_path).exists():
        raise RuntimeError(f"Reel MP4 is missing for ID {item['id']:02d}.")
    click_create(page, content_type="reel")
    page.locator('input[type="file"]').first.set_input_files(str(Path(reel_path).resolve()))
    page.wait_for_timeout(1500)
    next_button(page)
    next_button(page)
    marker = security_intervention(page)
    if marker:
        raise RuntimeError(f"Instagram security intervention detected before music selection: {marker}")
    expected = item.get("selected_audio_title") or item.get("selected_audio_search")
    if not expected:
        raise RuntimeError("MUSIC_REQUIRED: no user-provided music is assigned.")
    print(f"ID {item['id']:02d}: select this exact native Instagram music manually: {expected}")
    input("After selecting the music and leaving Instagram's default/highlighted clip, press Enter to continue: ")
    marker = security_intervention(page)
    if marker:
        raise RuntimeError(f"Instagram security intervention detected after music selection: {marker}")
    caption = page.locator('[contenteditable="true"]').last
    caption.fill(item["caption"])


def schedule_reel_in_instagram(page: "Page", item: dict[str, Any], scheduled_at: str) -> None:
    """Use Instagram's native schedule controls and require visible confirmation."""
    scheduled = datetime.fromisoformat(scheduled_at).astimezone(ZoneInfo(config.TIMEZONE))
    advanced = page.get_by_text(re.compile(r"^Advanced settings$", re.I)).last
    try:
        advanced.click(timeout=3000)
    except Exception as exc:
        raise RuntimeError("Instagram Advanced settings were not found; native scheduling was not confirmed.") from exc
    schedule_toggle = None
    for _ in range(6):
        candidates = [
            page.get_by_text(re.compile(r"^Schedule this (reel|post)$", re.I)).last,
            page.get_by_text(re.compile(r"^Schedule$", re.I)).last,
        ]
        for candidate in candidates:
            try:
                candidate.wait_for(state="visible", timeout=800)
                candidate.click(timeout=2000)
                schedule_toggle = candidate
                break
            except Exception:
                continue
        if schedule_toggle is not None:
            break
        page.mouse.wheel(0, 650)
        page.wait_for_timeout(300)
    if schedule_toggle is None:
        raise RuntimeError("Instagram native scheduling control was not found after scrolling Advanced settings.")

    date_value = scheduled.strftime("%m/%d/%Y")
    time_value = scheduled.strftime("%I:%M %p").lstrip("0")
    date_inputs = [
        page.get_by_label(re.compile(r"date", re.I)).last,
        page.locator('input[placeholder*="MM/DD/YYYY" i]').last,
        page.locator('input[type="date"]').last,
    ]
    time_inputs = [
        page.get_by_label(re.compile(r"time", re.I)).last,
        page.locator('input[placeholder*="time" i]').last,
        page.locator('input[type="time"]').last,
    ]

    def fill_visible(candidates: list[Any], value: str, label: str) -> None:
        for candidate in candidates:
            try:
                candidate.wait_for(state="visible", timeout=1500)
                candidate.fill(value)
                return
            except Exception:
                continue
        raise RuntimeError(f"Instagram {label} field was not found.")

    fill_visible(date_inputs, date_value, "schedule date")
    fill_visible(time_inputs, time_value, "schedule time")
    schedule_button = page.get_by_role("button", name=re.compile(r"^Schedule$", re.I)).last
    try:
        schedule_button.click(timeout=5000)
    except Exception as exc:
        raise RuntimeError("Instagram Schedule button was not found.") from exc
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        marker = security_intervention(page)
        if marker:
            raise RuntimeError(f"Instagram security intervention detected during scheduling: {marker}")
        body = page.locator("body").inner_text(timeout=3000).lower()
        if "scheduled" in body and ("reel" in body or "post" in body):
            return
        page.wait_for_timeout(1000)
    raise RuntimeError("Instagram did not visibly confirm the native schedule.")


def desktop_schedule_batch(posts: list[dict[str, Any]], slots: list[tuple[datetime.date, str]]) -> int:
    from playwright.sync_api import sync_playwright

    failures = 0
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE_DIR), headless=False
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            wait_for_manual_login(page)
            for post, (day, slot) in zip(posts, slots):
                scheduled_at = f"{day.isoformat()}T{slot}:00+05:00"
                try:
                    prepare_reel_for_schedule(page, post)
                    schedule_reel_in_instagram(page, post, scheduled_at)
                    db.mark_scheduled_on_instagram(post["id"], scheduled_at)
                    print(f"ID {post['id']:02d}: Instagram schedule confirmed for {scheduled_at}")
                except Exception as exc:
                    failures += 1
                    screenshot = capture_error(page, post)
                    print(f"ID {post['id']:02d}: NOT SCHEDULED: {exc}; screenshot={screenshot}", file=sys.stderr)
                    if is_security_error(exc):
                        raise
        finally:
            context.close()
    return failures


def publish_prepared(page: "Page") -> None:
    share_candidates = [
        page.get_by_role("button", name=re.compile(r"^Share$", re.I)),
        page.get_by_text("Share", exact=True),
        page.get_by_role("button", name=re.compile(r"Post|Publish", re.I)),
    ]
    for candidate in share_candidates:
        try:
            share = candidate.last
            share.wait_for(state="visible", timeout=2000)
            share.click(timeout=5000)
            break
        except Exception:
            continue
    else:
        raise RuntimeError("Could not find Instagram's Share/Post control.")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        marker = security_intervention(page)
        if marker:
            raise RuntimeError(f"Instagram security intervention detected after publish click: {marker}")
        body = page.locator("body").inner_text(timeout=3000).lower()
        if any(text in body for text in ("your post has been shared", "post shared", "shared")):
            return
        sharing = page.get_by_text("Sharing", exact=True)
        composer = page.get_by_text("Create new post", exact=True)
        sharing_visible = sharing.count() > 0 and sharing.first.is_visible()
        composer_visible = composer.count() > 0 and composer.first.is_visible()
        if not sharing_visible and not composer_visible:
            return
        page.wait_for_timeout(1000)
    raise RuntimeError("Publish result was not confirmed after waiting for Instagram's Sharing state; status is unknown and the item will not be retried automatically.")


def capture_error(page: "Page", item: dict[str, Any]) -> str:
    config.ERROR_SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.ERROR_SCREENSHOT_DIR / f"{item['id']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
    except Exception:
        pass
    return str(path)


def is_security_error(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in SECURITY_MARKERS)


def run_one(item: dict[str, Any], test_mode: bool = False) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE_DIR), headless=False
        )
        page = context.pages[0] if context.pages else context.new_page()
        try:
            wait_for_manual_login(page)
            selected_audio = prepare_post(page, item)
            item["selected_audio"] = selected_audio
            if test_mode:
                print(f"Test post {item['id']} is prepared with {item['image']}.")
                print(f"Selected audio: {selected_audio or 'none (approved audio unavailable in the current UI)'}")
                print("Review the open browser manually. The remaining 49 posts cannot be affected by this test.")
                decision = input("Type PUBLISH to publish this one test post, or press Enter to close without publishing: ")
                if decision.strip().upper() == "PUBLISH":
                    publish_prepared(page)
                    item["status"] = "posted"
                    item["actual_datetime"] = now_local().isoformat()
                    item["error"] = None
                    print(f"Test post {item['id']} published and confirmed.")
                return
            publish_prepared(page)
            item["status"] = "posted"
            item["actual_datetime"] = now_local().isoformat()
            item["error"] = None
        except Exception as exc:
            screenshot = capture_error(page, item)
            item["status"] = "unknown" if "not confirmed" in str(exc).lower() else "failed"
            item["error"] = f"{exc}; screenshot={screenshot}"
            if is_security_error(exc):
                print("Instagram requires manual action. Complete it in the open browser, then rerun the command; no bypass was attempted.")
                input("Press Enter after you finish the manual Instagram step so the browser can close: ")
            raise
        finally:
            context.close()


def choose_pending(records: list[dict[str, Any]], allow_future: bool = False) -> dict[str, Any] | None:
    current = now_local()
    for item in records:
        if item.get("status") != "pending":
            continue
        due = datetime.fromisoformat(item["scheduled"]).replace(tzinfo=ZoneInfo(config.TIMEZONE))
        if allow_future or due <= current:
            return item
    return None


def audio_candidates(mood: str) -> list[str]:
    return [audio_id for audio_id, audio in config.AUDIO_SLOTS.items() if audio["approved"] and mood.lower() in audio["moods"]]


def parse_local_datetime(value: str) -> str:
    normalized = value.strip().replace(" ", "T", 1)
    parsed = datetime.fromisoformat(normalized)
    local_zone = ZoneInfo(config.TIMEZONE)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=local_zone)
    return parsed.astimezone(local_zone).isoformat(timespec="seconds")


def format_audio_candidates(mood: str) -> str:
    candidates = audio_candidates(mood)
    return ", ".join(candidates) if candidates else "no approved audio yet"


def music_label(row: dict[str, Any]) -> str:
    if row.get("music_status") == "ready":
        clip = row.get("music_clip_status") or "clip pending"
        return f"MUSIC: {row.get('selected_audio_title')} | MUSIC READY | CLIP {clip}"
    if row.get("music_status") == "required":
        return "MUSIC_REQUIRED"
    return "MUSIC MISSING"


def rolling_queue(rows: list[dict[str, Any]], hours: int | None = None) -> None:
    now = now_local()
    scheduled = db.scheduled_rows(now=now, hours=hours)
    print("NEXT SCHEDULED POSTS")
    for row in scheduled:
        when = datetime.fromisoformat(row["scheduled_at"]).astimezone(ZoneInfo(config.TIMEZONE))
        reel_ready = row.get("reel_status") == "ready" and row.get("reel_path") and Path(row["reel_path"]).exists()
        print(f"{when.strftime('%Y-%m-%d %H:%M')} | ID {row['id']:02d} | {row['mood']} | {music_label(row)} | {'REEL READY' if reel_ready else 'REEL MISSING'}")
    print(f"TOTAL SCHEDULED = {len(scheduled)}")
    if scheduled:
        first = datetime.fromisoformat(scheduled[0]["scheduled_at"]).astimezone(ZoneInfo(config.TIMEZONE))
        print(f"NEXT POST = ID {scheduled[0]['id']:02d} at {first.isoformat(timespec='minutes')}")
        print(f"TIME UNTIL NEXT POST = {first - now}")
    else:
        print("NEXT POST = none")
    blocked = []
    for row in rows:
        if row.get("status") != "manual_intervention_required" or not row.get("scheduled_at"):
            continue
        when = datetime.fromisoformat(row["scheduled_at"])
        if when.tzinfo is None:
            when = when.replace(tzinfo=ZoneInfo(config.TIMEZONE))
        if when >= now and (hours is None or when.timestamp() <= now.timestamp() + hours * 3600):
            blocked.append(row)
    if blocked:
        print("\nMANUAL INTERVENTION REQUIRED")
        for row in blocked:
            print(f"ID {row['id']:02d} | {row.get('music_error') or row.get('last_error')}")


def phase1_dry_run(records: list[dict[str, Any]]) -> None:
    posted = [row for row in records if row["status"] == "posted"]
    pending = [row for row in records if row["status"] == "pending"]
    ids = [row["id"] for row in records]
    expected = set(range(1, 51))
    duplicate_ids = sorted({post_id for post_id in ids if ids.count(post_id) > 1})
    posted_ids = [f"{row['id']:02d}" for row in posted]
    missing_ids = [f"{post_id:02d}" for post_id in sorted(expected - set(ids))]
    duplicate_id_labels = [f"{post_id:02d}" for post_id in duplicate_ids]
    print(f"TOTAL SOURCE POSTS = {len(records)}")
    print(f"ALREADY POSTED = {len(posted)}")
    print(f"PENDING = {len(pending)}")
    print(f"POSTED IDS = {posted_ids}")
    print(f"MISSING IDS = {missing_ids}")
    print(f"DUPLICATE IDS = {duplicate_id_labels}")
    print("\nROLLING SCHEDULED QUEUE")
    rolling_queue(records)
    print("\nPOSTED RECORDS (not scheduled again)")
    for row in posted:
        print(f"{row['id']:02d} | status={row['status']} | actual_post_time={row['actual_post_time']}")
    print("\nSCHEDULE MODEL = rolling individual datetimes")


def parse_music_assignments(values: list[str] | None) -> dict[int, str]:
    assignments: dict[int, str] = {}
    for value in values or []:
        if "=" not in value:
            raise ValueError(f"Music assignment must use ID=EXACT MUSIC NAME: {value}")
        raw_id, name = value.split("=", 1)
        post_id = int(raw_id.strip())
        if not name.strip():
            raise ValueError(f"Music name is empty for ID {post_id:02d}")
        assignments[post_id] = name.strip()
    return assignments


def next_future_slots(count: int) -> list[tuple[Any, str]]:
    now = now_local()
    cursor = max(now.date(), datetime.strptime(config.START_DATE, "%Y-%m-%d").date())
    end = datetime.strptime(config.END_DATE, "%Y-%m-%d").date()
    slots: list[tuple[Any, str]] = []
    while cursor <= end and len(slots) < count:
        for slot in config.POST_TIMES:
            candidate = datetime.strptime(f"{cursor.isoformat()} {slot}", "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(config.TIMEZONE))
            if candidate > now:
                slots.append((cursor, slot))
                if len(slots) >= count:
                    break
        cursor += timedelta(days=1)
    return slots


def schedule_next_preview(hours: str, assignments: dict[int, str]) -> int:
    if hours not in {"24h", "48h"}:
        print("Use --schedule-next 24h or --schedule-next 48h", file=sys.stderr)
        return 2
    target_count = 3 if hours == "24h" else 6
    prepared: list[dict[str, Any]] = []
    for post in db.eligible_pending(50):
        if len(prepared) >= target_count:
            break
        try:
            reel_path = reels.generate_reel(post)
            post = db.get_post(post["id"]) or post
            post["reel_path"] = str(reel_path)
            prepared.append(post)
        except Exception as exc:
            db.update_reel(post["id"], path=None, status="failed", error=str(exc))
            print(f"ID {post['id']:02d} skipped safely: {exc}", file=sys.stderr)

    slots = next_future_slots(len(prepared))
    if len(slots) != len(prepared):
        print("No valid future Instagram slots remain in the configured window.", file=sys.stderr)
        return 1
    print(f"SCHEDULE NEXT {hours.upper()} — user-provided music only")
    if not prepared:
        print("No eligible pending posts were prepared.")
        return 1
    print("Enter the exact Instagram-native music name for each Reel. Do not include a replacement song.")
    for post in prepared:
        supplied = assignments.get(post["id"])
        if supplied is None and post.get("music_status") == "ready" and post.get("selected_audio_title"):
            supplied = post["selected_audio_title"]
        if supplied is None:
            try:
                supplied = input(f"ID {post['id']:02d} music (blank = MUSIC_REQUIRED): ")
            except EOFError:
                supplied = ""
        music.prepare_user_music(post, supplied)

    prepared = [db.get_post(post["id"]) or post for post in prepared]
    for post, (day, slot) in zip(prepared, slots):
        print(f"{post['id']:02d} | {day.isoformat()} {slot} | {post['mood']} | REEL READY | {music_label(post)}")
    ready_pairs = [(post, slot) for post, slot in zip(prepared, slots) if post.get("music_status") == "ready"]
    ready = [post for post, _ in ready_pairs]
    print(f"Prepared {len(ready)} fully ready of {len(prepared)} selected posts.")
    print("FINAL CHECKLIST")
    for post in prepared:
        print(f"- ID {post['id']:02d}: Reel READY; {music_label(post)}; {'READY FOR INSTAGRAM' if post.get('music_status') == 'ready' else 'NOT READY'}")
    if not ready:
        print("No posts were sent to Instagram because exact music names were missing.")
        return 0
    failures = desktop_schedule_batch(ready, [slot for _, slot in ready_pairs])
    if failures:
        print(f"INSTAGRAM SCHEDULE INCOMPLETE: {len(ready) - failures}/{len(ready)} confirmed.", file=sys.stderr)
        return 1
    print(f"INSTAGRAM SCHEDULE COMPLETE: {len(ready)}/{len(ready)} confirmed inside Instagram.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Desktop Instagram Reel scheduler for shair.dard")
    parser.add_argument("--test", action="store_true", help="Prepare one desktop Reel test; stop before scheduling")
    parser.add_argument("--dry-run", action="store_true", help="Migrate/read SQLite and print the pending-only schedule")
    parser.add_argument("--reset-local-queue", action="store_true", help="Clear unconfirmed local scheduling state")
    parser.add_argument("--schedule", nargs=2, metavar=("ID", "DATETIME"), help="Schedule one pending post")
    parser.add_argument("--reschedule", nargs=2, metavar=("ID", "DATETIME"), help="Reschedule one pending post")
    parser.add_argument("--unschedule", metavar="ID", help="Clear one pending post's scheduled_at")
    parser.add_argument("--queue", action="store_true", help="Show all scheduled future posts")
    parser.add_argument("--next-48h", action="store_true", help="Show scheduled posts in the next 48 hours")
    parser.add_argument("--next-72h", action="store_true", help="Show scheduled posts in the next 72 hours")
    parser.add_argument("--schedule-next", metavar="HOURS", help="Prepare the next 3 posts (24h) or 6 posts (48h)")
    parser.add_argument("--music", action="append", metavar="ID=NAME", help="Exact user-supplied music name, repeatable")
    parser.add_argument("--generate-reels", nargs="*", metavar="ID", help="Generate missing Reels for pending posts or selected IDs")
    parser.add_argument("--force", action="store_true", help="Regenerate selected Reels even when valid")
    parser.add_argument("--run", action="store_true", help="Run the rolling scheduler")
    args = parser.parse_args()
    modes = (args.test, args.dry_run, args.reset_local_queue, args.schedule, args.reschedule, args.unschedule, args.queue, args.next_48h, args.next_72h, args.schedule_next, args.generate_reels is not None, args.run)
    if sum(bool(mode) for mode in modes) != 1:
        parser.error("Choose exactly one scheduling or inspection command")

    db.migrate_from_json()
    records = db.rows()
    if args.dry_run:
        phase1_dry_run(records)
        return 0
    if args.reset_local_queue:
        cleared, preserved = db.reset_unconfirmed_local_queue()
        print("LOCAL QUEUE RESET COMPLETE")
        print("\nPreserved:")
        for row in preserved:
            print(f"ID {row['id']:02d} -> {row['status']}")
        print("\nCleared local schedule:")
        for post_id in cleared:
            print(f"ID {post_id:02d}")
        print("\nNo Instagram posts were deleted.")
        print("No source content was deleted.")
        print("No Reel files were deleted.")
        print("\nNext eligible posts:")
        for row in db.eligible_pending(3):
            print(f"ID {row['id']:02d} | {row['mood']} | {music_label(row)}")
        print("\nNo local-only schedule was created.")
        return 0
    if args.schedule_next:
        try:
            assignments = parse_music_assignments(args.music)
        except ValueError as exc:
            parser.error(str(exc))
        return schedule_next_preview(args.schedule_next, assignments)
    if args.generate_reels is not None:
        selected = [int(value) for value in args.generate_reels] if args.generate_reels else None
        targets = [db.get_post(post_id) for post_id in selected] if selected else [row for row in records if row["status"] == "pending"]
        failures = 0
        for post in targets:
            if not post:
                print("REEL FAILED: requested post does not exist", file=sys.stderr)
                failures += 1
                continue
            if post["status"] != "pending":
                print(f"ID {post['id']:02d}: skipped because status={post['status']}")
                continue
            try:
                path = reels.generate_reel(post, force=args.force)
                print(f"ID {post['id']:02d}: REEL READY -> {path}")
            except Exception as exc:
                failures += 1
                print(f"ID {post['id']:02d}: REEL FAILED -> {exc}", file=sys.stderr)
        return 1 if failures else 0
    if args.schedule or args.reschedule:
        post_id = int((args.schedule or args.reschedule)[0])
        scheduled_at = parse_local_datetime((args.schedule or args.reschedule)[1])
        post = db.get_post(post_id)
        if not post:
            raise RuntimeError(f"Post ID {post_id:02d} does not exist")
        try:
            reel_path = reels.generate_reel(post)
        except Exception as exc:
            print(f"ID {post_id:02d} not scheduled: Reel generation failed: {exc}", file=sys.stderr)
            return 1
        assignments = parse_music_assignments(args.music)
        selected_music = music.prepare_user_music(post, assignments.get(post_id))
        if selected_music is None:
            print(f"ID {post_id:02d} not scheduled: MUSIC_REQUIRED; supply --music {post_id:02d}=EXACT_NAME", file=sys.stderr)
            return 1
        db.set_schedule(post_id, scheduled_at)
        print(f"ID {post_id:02d} scheduled")
        print(f"Time: {scheduled_at} ({config.TIMEZONE})")
        print(f"Source: {config.IMAGE_DIR / post['image']}")
        print(f"Reel: {reel_path}")
        print("Reel status: READY")
        print(f"Music status: READY ({selected_music['title']})")
        return 0
    if args.unschedule:
        post_id = int(args.unschedule)
        db.set_schedule(post_id, None)
        print(f"Unscheduled ID {post_id:02d}; it remains pending.")
        return 0
    if args.queue:
        rolling_queue(records)
        return 0
    if args.next_48h or args.next_72h:
        rolling_queue(records, hours=48 if args.next_48h else 72)
        return 0
    if args.run:
        print("Rolling scheduler is not enabled yet; use --schedule-next 24h or 48h for desktop Instagram scheduling.", file=sys.stderr)
        return 2

    test_post = next((row for row in records if row["status"] == "pending"), None)
    if not test_post:
        print("No pending test post is available.", file=sys.stderr)
        return 1
    try:
        test_assignments = parse_music_assignments(args.music)
    except ValueError as exc:
        parser.error(str(exc))
    supplied_music = test_assignments.get(test_post["id"])
    if supplied_music is None:
        supplied_music = input(f"ID {test_post['id']:02d} exact Instagram music name (blank = MUSIC_REQUIRED): ")
    music.prepare_user_music(test_post, supplied_music)
    test_post = db.get_post(test_post["id"]) or test_post
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(config.BROWSER_PROFILE_DIR), headless=False
            )
            page = context.pages[0] if context.pages else context.new_page()
            try:
                wait_for_manual_login(page)
                test_post["reel_path"] = str(reels.generate_reel(test_post))
                prepare_reel_for_schedule(page, test_post)
                print("DESKTOP TEST STOPPED BEFORE NATIVE SCHEDULE. No Share/Schedule was pressed.")
            finally:
                context.close()
    except Exception as exc:
        print(f"DESKTOP TEST STOPPED BEFORE SCHEDULE: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
