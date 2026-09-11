from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config
import db


class ReelError(RuntimeError):
    pass


def ffmpeg_executable() -> str:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise ReelError("FFmpeg is unavailable. Install requirements.txt or install FFmpeg.") from exc


def ffprobe_executable() -> str | None:
    return shutil.which("ffprobe")


def _probe_with_ffprobe(path: Path) -> dict:
    executable = ffprobe_executable()
    if not executable:
        return {}
    result = subprocess.run(
        [executable, "-v", "error", "-show_entries", "format=duration:stream=codec_name,width,height,codec_type", "-of", "json", str(path)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return {}
    return json.loads(result.stdout or "{}")


def validate_reel(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return False, "file missing"
    if path.stat().st_size <= 0:
        return False, "file is empty"
    probe = _probe_with_ffprobe(path)
    if probe:
        streams = [stream for stream in probe.get("streams", []) if stream.get("codec_type") == "video"]
        if not streams:
            return False, "no video stream"
        stream = streams[0]
        duration = float(probe.get("format", {}).get("duration", 0) or 0)
        if not 8 <= duration <= 12:
            return False, f"duration {duration:.2f}s outside 8-12s"
        if stream.get("width") != 1080 or stream.get("height") != 1920:
            return False, f"dimensions {stream.get('width')}x{stream.get('height')} are not 1080x1920"
        if stream.get("codec_name") != "h264":
            return False, f"codec {stream.get('codec_name')} is not h264"
        return True, "ready"

    # Fallback validation when ffprobe is unavailable: ask FFmpeg to decode it
    # and parse its stream summary. This still rejects empty/unreadable files.
    executable = ffmpeg_executable()
    result = subprocess.run([executable, "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return False, result.stderr.strip() or "FFmpeg could not decode the video"
    info = subprocess.run([executable, "-i", str(path)], capture_output=True, text=True, check=False).stderr
    duration_match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", info)
    dimension_match = re.search(r"(\d{3,4})x(\d{3,4})", info)
    if not duration_match or not dimension_match:
        return False, "could not inspect duration/dimensions without ffprobe"
    duration = int(duration_match.group(1)) * 3600 + int(duration_match.group(2)) * 60 + float(duration_match.group(3))
    dimensions = (int(dimension_match.group(1)), int(dimension_match.group(2)))
    if not 8 <= duration <= 12 or dimensions != (1080, 1920) or "h264" not in info.lower():
        return False, f"video metadata failed validation: duration={duration}, dimensions={dimensions}"
    return True, "ready"


def generate_reel(post: dict, force: bool = False) -> Path:
    source = config.IMAGE_DIR / post["image"]
    output = config.REELS_DIR / (Path(post["image"]).stem + ".mp4")
    if not source.exists():
        raise ReelError(f"source image missing: {source}")
    if not force:
        valid, _ = validate_reel(output)
        if valid:
            db.update_reel(post["id"], path=str(output), status="ready", generated_at=None, error=None)
            return output

    config.REELS_DIR.mkdir(parents=True, exist_ok=True)
    temp = config.REELS_DIR / f".{output.stem}.{uuid.uuid4().hex}.tmp.mp4"
    db.update_reel(post["id"], path=str(output), status="generating", error=None)
    try:
        executable = ffmpeg_executable()
        filter_graph = (
            "scale=1080:1920:force_original_aspect_ratio=increase," 
            "crop=1080:1920," 
            "zoompan=z='min(zoom+0.0008,1.05)':d=240:s=1080x1920:fps=24," 
            "format=yuv420p"
        )
        result = subprocess.run(
            [executable, "-y", "-loop", "1", "-i", str(source), "-vf", filter_graph, "-t", "10",
             "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temp)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            raise ReelError(result.stderr.strip()[-1200:] or "FFmpeg generation failed")
        valid, reason = validate_reel(temp)
        if not valid:
            raise ReelError(f"generated Reel failed validation: {reason}")
        temp.replace(output)
        generated_at = datetime.now(ZoneInfo(config.TIMEZONE)).isoformat()
        db.update_reel(post["id"], path=str(output), status="ready", generated_at=generated_at, error=None)
        return output
    except Exception as exc:
        db.update_reel(post["id"], path=str(output), status="failed", error=str(exc))
        raise
    finally:
        temp.unlink(missing_ok=True)

