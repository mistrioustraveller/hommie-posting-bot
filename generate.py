#!/usr/bin/env python3
"""
Hommie video generator — truly-free auto-generation path (Path A).

Takes the next unused story prompt from prompts.json, generates a
vertical MP4, drops it in videos/, and appends it to queue.json so
bot.py publishes it on schedule.

How generation works:
  1. Default: Pollinations image API — free, NO account, NO API key:
       GET https://image.pollinations.ai/prompt/<urlencoded prompt>
           ?width=720&height=1280&seed=<n>&nologo=true
     then build a 720x1280 MP4 locally with ffmpeg: slow zoom +
     caption overlay + silent audio track.
  2. Optional fallback: Hugging Face text-to-image (env HF_TOKEN +
     HF_IMAGE_MODEL, default
     stabilityai/stable-diffusion-3-medium-diffusers) if Pollinations
     fails. Set env IMAGE_PROVIDER=hf to try HF first instead.
     HF's included free credits deplete quickly (HTTP 402), which is
     why Pollinations is the default.
  3. Optional: if env HF_VIDEO_MODEL is set (and HF_TOKEN present),
     text-to-video is tried first. The hf-inference provider serves
     NO text-to-video models; video models live on third-party
     providers with different API shapes, so no video default.

Safety:
  * --dry-run is the DEFAULT. Nothing is generated or queued unless
    you pass --live.
  * No credential is required. HF token, if used, comes ONLY from env
    HF_TOKEN. Never hardcode it.
  * prompts.json tracks used prompts ("used": true) so stories don't
    repeat; add new prompts any time.

Honest limits: Pollinations free tier is rate-limited per IP (about
one image at a time, ~45s apart), images may carry a small
Pollinations watermark even with nologo=true, output area is capped
(~768x768, aspect kept; ffmpeg upscales to 720x1280), and quality is
below Muse-made videos. See README.md.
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
import zlib
from datetime import date
from pathlib import Path
from urllib.parse import quote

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
# Truly-free, no-key image API (verified 2026-12-19 against
# Pollinations Classic API docs). Env POLLINATIONS_BASE overrides.
DEFAULT_POLLINATIONS_BASE = "https://image.pollinations.ai/prompt"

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


# ------------------------------------------------- Pollinations (free, no key)
def pollinations_image(prompt: str, seed: int, timeout: int = 300) -> bytes:
    """GET a free Pollinations image; return JPEG bytes. Raises on failure.

    No account or API key. Free tier: ~1 request at a time per IP,
    ~45s apart, so 429/5xx get patient retries. Output area is capped
    (~768x768, aspect ratio kept) — ffmpeg upscales to 720x1280.
    """
    base = (env("POLLINATIONS_BASE") or DEFAULT_POLLINATIONS_BASE).rstrip("/")
    url = (f"{base}/{quote(prompt, safe='')}"
           f"?width=720&height=1280&seed={seed}&nologo=true")
    last_error = None
    for attempt, wait in enumerate((0, 20, 45)):
        if wait:
            log.info("Pollinations retry in %ds (attempt %d)", wait, attempt + 1)
            time.sleep(wait)
        try:
            resp = requests.get(url, timeout=timeout,
                                headers={"User-Agent": "hommie-posting-bot"})
        except requests.RequestException as exc:
            last_error = exc
            continue
        ctype = resp.headers.get("Content-Type", "")
        if resp.status_code == 200 and resp.content and "image" in ctype:
            return resp.content
        last_error = RuntimeError(
            f"Pollinations -> HTTP {resp.status_code} ({ctype}): "
            f"{resp.text[:200] if 'image' not in ctype else 'bad image'}")
        if resp.status_code not in (429, 500, 502, 503, 504):
            break
    raise RuntimeError(f"Pollinations image failed: {last_error}")


def prompt_seed(item: dict) -> int:
    """Stable seed per story, so retries reproduce the same image."""
    return zlib.crc32(f"{item['title']}|{item['prompt']}".encode()) % 1_000_000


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
def generate(item: dict, token: str | None = None) -> Path:
    """Generate the MP4 for one prompt item; return its path in videos/.

    Default provider is Pollinations (free, no key); HF is the fallback
    when HF_TOKEN is set. IMAGE_PROVIDER=hf flips the order.
    """
    VIDEOS_DIR.mkdir(exist_ok=True)
    video_id = f"{date.today().isoformat()}-{slugify(item['title'])}"
    out = VIDEOS_DIR / f"{video_id}.mp4"
    caption = item.get("overlay") or item["title"]
    video_model = env("HF_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL
    image_model = env("HF_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL
    provider = (env("IMAGE_PROVIDER") or "pollinations").lower()

    def via_pollinations(tmp: Path) -> None:
        log.info("Trying Pollinations free image API (no key) ...")
        raw = pollinations_image(item["prompt"], prompt_seed(item))
        img = tmp / "frame.jpg"
        img.write_bytes(raw)
        image_to_vertical_mp4(img, caption, out)

    def via_hf(tmp: Path) -> None:
        if not token:
            raise RuntimeError("HF_TOKEN not set")
        log.info("Trying HF text-to-image model %s ...", image_model)
        raw = hf_inference(image_model, item["prompt"], token, timeout=300)
        img = tmp / "frame.png"
        img.write_bytes(raw)
        image_to_vertical_mp4(img, caption, out)

    order = [via_hf, via_pollinations] if provider == "hf" \
        else [via_pollinations, via_hf]

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if video_model and token:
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
                            "falling back to image + ffmpeg", exc)
        last_error = None
        for attempt in order:
            try:
                attempt(tmp)
                log.info("Image path succeeded (%s) -> %s",
                         attempt.__name__.replace("via_", ""), out.name)
                return out
            except Exception as exc:
                last_error = exc
                log.warning("%s failed (%s); trying next provider",
                            attempt.__name__, exc)
        raise RuntimeError(f"All image providers failed: {last_error}")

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
    provider = (env("IMAGE_PROVIDER") or "pollinations").lower()
    log.info("Image provider: %s (HF model %s, HF_TOKEN %s) | video model: %s",
             provider, image_model, "set" if token else "not set — Pollinations needs no key",
             video_model or "(none — image+zoom path)")

    if not args.live:
        log.info("DRY-RUN: would generate videos/%s-%s.mp4 and queue it. "
                 "HF_TOKEN %s. Re-run with --live to generate.",
                 date.today().isoformat(), slugify(item["title"]),
                 "is set (HF fallback available)" if token
                 else "is NOT set (fine — Pollinations is free, no key)")
        return 0

    # No credential required: Pollinations is free with no key.
    # HF_TOKEN, when present, only enables the HF fallback.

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
