# shair.dard Instagram auto-poster — desktop-first rolling Reel scheduler

This project uses a persistent desktop Chromium profile for Instagram. No
password is accepted, stored, requested, or loaded.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Preview state and the rolling queue without opening Instagram:

```powershell
python app.py --dry-run
python app.py --queue
```

Prepare one desktop Reel test and stop before native scheduling:

```powershell
python app.py --test --music 10=EXACT_SONG_NAME
```

Schedule the next batches inside Instagram using 12:00, 18:00, and 22:00
Asia/Karachi. The command generates/validates MP4 Reels, opens Instagram,
pauses for manual native-music selection when needed, and only records
`scheduled_on_instagram` after Instagram visibly confirms the schedule:

```powershell
python app.py --schedule-next 24h --music 10=Alfaaz --music 11=Azmaish --music 12="Main Nashe Mein Hoon"
python app.py --schedule-next 48h
```

Music is user-supplied per Reel. The app never searches Instagram or invents
a replacement track. Missing names remain `MUSIC_REQUIRED` and are not sent
to Instagram. ID 04 remains posted and is never rescheduled.

The source `posts.json` is preserved and SQLite stores the rolling state,
including Instagram schedule confirmation timestamps.
