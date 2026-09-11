from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
CONTENT_DIR = PROJECT_ROOT / "content"
IMAGE_DIR = CONTENT_DIR / "images"
REELS_DIR = PROJECT_ROOT / "reels"
SOURCE_JSON = CONTENT_DIR / "all_captions_10_days.json"
STATE_FILE = PROJECT_ROOT / "posts.json"
STATE_DB_FILE = PROJECT_ROOT / "posts.db"
LOG_DIR = PROJECT_ROOT / "logs"
ERROR_SCREENSHOT_DIR = PROJECT_ROOT / "screenshots" / "errors"
BROWSER_PROFILE_DIR = PROJECT_ROOT / "browser_profile"

INSTAGRAM_USERNAME = "shair.dard"
TIMEZONE = "Asia/Karachi"
START_DATE = "2026-09-12"
END_DATE = "2026-09-28"
POST_TIMES = ("12:00", "18:00", "22:00")
# Only these five slots may ever be selected. AUDIO_01 is the only approved
# audio until exact metadata is supplied for AUDIO_02 through AUDIO_05.
AUDIO_SLOTS = {
    "AUDIO_01": {
        "search": "Alfaaz", "title": "Alfaaz",
        "artists": ["Hamza Malik", "Zain Zohaib"], "duration": "3:04",
        "approved": True, "moods": {"romantic", "emotional", "passionate"},
    },
    "AUDIO_02": {"search": "", "title": "", "artists": [], "duration": "", "approved": False, "moods": {"sad", "heartbreaking", "emotional", "nostalgic"}},
    "AUDIO_03": {"search": "", "title": "", "artists": [], "duration": "", "approved": False, "moods": {"romantic", "passionate", "soulful"}},
    "AUDIO_04": {"search": "", "title": "", "artists": [], "duration": "", "approved": False, "moods": {"intense", "powerful", "attitude", "inspirational"}},
    "AUDIO_05": {"search": "", "title": "", "artists": [], "duration": "", "approved": False, "moods": {"deep", "nostalgic", "soulful", "thoughtful", "sad", "intense"}},
}
