#!/usr/bin/env python3
"""
Hommie video generator — free Hugging Face generation path (Path A).

Takes the next unused story prompt from prompts.json, generates a
vertical MP4, drops it in videos/, and appends it to queue.json so
bot.py publishes it on schedule.

How generation works:
  1. Primary path: Hugging Face text-to-image (env HF_IMAGE_MODEL,
     default stabilityai/stable-diffusion-3-medium-diffusers — as of
     2026-12-19 the ONLY text-to-image model served by the
     hf-inference provider; FLUX.1-schnell was deprecated there, 410)
     and build a 720x1280 MP4 locally with ffmpeg: slow zoom +
     caption overlay + silent audio track.
  2. Optional: if env HF_VIDEO_MODEL is set, text-to-video is tried
     first. The hf-inference provider serves NO text-to-video models
     (Wan2.1-T2V-1.3B: "Model not supported by provider
     hf-inference"); video models live on third-party providers
     (fal-ai, wavespeed, replicate) with different API shapes, so
     there is no video-model default.

Safety:
  * --dry-run is the DEFAULT. Nothing is generated or queued unless
    you pass --live.
  * HF token comes ONLY from env HF_TOKEN (free account token from
    https://huggingface.co/settings/tokens). Never hardcode it.
  * prompts.json tracks used prompts ("used": true) so stories don't
    repeat; add new prompts any time.

Honest limits: free HF inference is rate-limited, models come and go,
and quality is below Muse-made videos. See README.md.
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
PROMPTS_FILE = BASE / "prompts.json"
QUEUE_FILE = BASE / "queue.json"
VIDEOS_DIR = BASE / "videos"

DEFAULT_HF_API_BASE = "https://router.huggingface.co/hf-inference/models"
# hf-inference serves no text-to-video model (verified 2026-12-19 via
# Hub API); video generation is opt-in via HF_VIDEO_MODEL only.
DEFAULT_VIDEO_MODEL = ""
# Only text-to-image model on hf-inference as of 2026-12-19
# (FLUX.1-schnell deprecated there, HTTP 410).
DEFAULT_IMAGE_MODEL = "stabilityai/stable-diffusion-3-medium-diffusers"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("hommie-generate")


def env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


# ------------------------------------------------------------------- prompts
def load_prompts() -> dict:
    if not PROMPTS_FILE.exists():
        log.error("No prompts.json found in %s", BASE)
        return {"prompts": []}
    with PROMPTS_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


def save_prompts(data: dict) -> None:
    with PROMPTS_FILE.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)


def next_prompt(data: dict) -> dict | None:
    for item in data.get("prompts", []):
        if not item.get("used"):
            return item
    return None


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40] or "story"


# ------------------------------------------------------------- HF inference
def hf_inference(model: str, prompt: str, token: str, timeout: int = 600) -> bytes:
    """POST to HF Inference; return raw media bytes. Raises on failure."""
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"inputs": prompt}
    base = (env("HF_API_BASE") or DEFAULT_HF_API_BASE).rstrip("/")
    url = f"{base}/{model}"
    last_error = None
    for attempt in range(3):
        try:
            resp = requests.post(url, headers=headers, json=payload,
                                 timeout=timeout)
        except requests.RequestException as exc:
            last_error = exc
            break
        if resp.status_code == 200 and resp.content:
            return resp.content
        # 503 = model loading; wait estimated_time and retry.
        if resp.status_code == 503:
            try:
                wait = min(float(resp.json().get("estimated_time", 20)), 60)
            except Exception:
                wait = 20
            log.info("Model %s loading, waiting %.0fs (attempt %d)",
                     model, wait, attempt + 1)
            time.sleep(wait)
            continue
        last_error = RuntimeError(
            f"{url} -> HTTP {resp.status_code}: {resp.text[:200]}")
        break
    raise RuntimeError(f"HF inference failed for {model}: {last_error}")


# ------------------------------------------------------------------- ffmpeg
def run_ffmpeg(args: list[str]) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    log.info("ffmpeg %s", " ".join(args[:6]) + " ...")
    subprocess.run(cmd, check=True)


def escape_drawtext(text: str) -> str:
    # ffmpeg drawtext: escape special chars; colons break the parser.
    text = text.replace("\\", "\\\\").replace(":", " -")
    text = text.replace("'", "’").replace("%", "\\%")
    # Wrap to ~28 chars/line, max 4 lines.
    words, lines, cur = text.split(), [], ""
    for word in words:
        if len(cur) + len(word) + 1 > 28 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:4])


def image_to_vertical_mp4(image: Path, caption: str, out: Path,
                          seconds: int = 12) -> None:
    """Slow-zoom 720x1280 MP4 from a still image + caption + silent audio."""
    text = escape_drawtext(caption)
    vf = (
        "scale=1440:2560:force_original_aspect_ratio=increase,"
        "crop=1440:2560,"
        f"zoompan=z='min(zoom+0.0015,1.15)':d={seconds * 30}:"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=720x1280:fps=30,"
        f"drawtext=text='{text}':fontsize=44:fontcolor=white:"
        "box=1:boxcolor=black@0.55:boxborderw=18:"
        "x=(w-text_w)/2:y=h-text_h-90:line_spacing=10"
    )
    run_ffmpeg([
        "-loop", "1", "-i", str(image),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf", vf, "-t", str(seconds),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-shortest", str(out),
    ])


def normalize_video(src: Path, caption: str, out: Path) -> None:
    """Re-encode a generated clip to 720x1280 with caption overlay."""
    text = escape_drawtext(caption)
    vf = (
        "scale=720:1280:force_original_aspect_ratio=increase,"
        "crop=720:1280,"
        f"drawtext=text='{text}':fontsize=44:fontcolor=white:"
        "box=1:boxcolor=black@0.55:boxborderw=18:"
        "x=(w-text_w)/2:y=h-text_h-90:line_spacing=10"
    )
    run_ffmpeg([
        "-i", str(src),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf", vf, "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-shortest", str(out),
    ])


# --------------------------------------------------------------------- queue
def append_to_queue(item: dict) -> None:
    data = {"videos": []}
    if QUEUE_FILE.exists():
        with QUEUE_FILE.open(encoding="utf-8") as fh:
            data = json.load(fh)
    videos = data.setdefault("videos", [])
    if any(v.get("id") == item["id"] for v in videos):
        log.warning("Queue already has id %s; not appending twice", item["id"])
        return
    videos.append(item)
    with QUEUE_FILE.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    log.info("Queued %s (%d video(s) in queue.json)", item["id"], len(videos))


# ---------------------------------------------------------------------- main
def generate(item: dict, token: str) -> Path:
    """Generate the MP4 for one prompt item; return its path in videos/."""
    VIDEOS_DIR.mkdir(exist_ok=True)
    video_id = f"{date.today().isoformat()}-{slugify(item['title'])}"
    out = VIDEOS_DIR / f"{video_id}.mp4"
    caption = item.get("overlay") or item["title"]
    video_model = env("HF_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL
    image_model = env("HF_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if video_model:
            try:
                log.info("Trying text-to-video model %s ...", video_model)
                raw = hf_inference(video_model, item["prompt"], token)
                src = tmp / "raw.mp4"
                src.write_bytes(raw)
                normalize_video(src, caption, out)
                log.info("Video model succeeded -> %s", out.name)
                return out
            except Exception as exc:
                log.warning("Text-to-video unavailable (%s); "
                            "falling back to text-to-image + ffmpeg", exc)
        log.info("Trying text-to-image model %s ...", image_model)
        raw = hf_inference(image_model, item["prompt"], token, timeout=300)
        img = tmp / "frame.png"
        img.write_bytes(raw)
        image_to_vertical_mp4(img, caption, out)
        log.info("Image fallback succeeded -> %s", out.name)
        return out


def self_test() -> int:
    """Offline check: build a sample MP4 from a generated gradient image."""
    VIDEOS_DIR.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        img = Path(tmp) / "test.png"
        run_ffmpeg(["-f", "lavfi", "-i",
                    "gradients=s=720x1280:c0=0x0f766e:c1=0x111827",
                    "-frames:v", "1", str(img)])
        out = Path(tmp) / "self-test.mp4"
        image_to_vertical_mp4(img, "Self test - roommate story", out, seconds=3)
        size = out.stat().st_size
        log.info("Self-test MP4 built: %d bytes", size)
        return 0 if size > 10_000 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="actually generate (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would happen (default)")
    parser.add_argument("--self-test", action="store_true",
                        help="offline ffmpeg fallback check, no network")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    data = load_prompts()
    item = next_prompt(data)
    if item is None:
        log.info("No unused prompts in prompts.json — add more stories.")
        return 0

    token = env("HF_TOKEN")
    video_model = env("HF_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL
    image_model = env("HF_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL
    log.info("Next prompt: %s", item["title"])
    log.info("Image model: %s | video model: %s",
             image_model, video_model or "(none — image+zoom path)")

    if not args.live:
        log.info("DRY-RUN: would generate videos/%s-%s.mp4 and queue it. "
                 "HF_TOKEN %s. Re-run with --live to generate.",
                 date.today().isoformat(), slugify(item["title"]),
                 "is set" if token else "is NOT set (needed for --live)")
        return 0

    if not token:
        log.error("HF_TOKEN not set. Get a free token at "
                  "https://huggingface.co/settings/tokens and set it as "
                  "env var / GitHub secret HF_TOKEN.")
        return 1

    out = generate(item, token)
    video_id = out.stem
    append_to_queue({
        "id": video_id,
        "file": f"videos/{out.name}",
        "title": item["title"],
        "caption": item["caption"],
        "tags": item.get("tags", []),
    })
    item["used"] = True
    item["generated_file"] = f"videos/{out.name}"
    save_prompts(data)
    log.info("Done. bot.py will publish %s on its next run.", video_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
