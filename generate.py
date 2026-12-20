#!/usr/bin/env python3
"""
Hommie video generator — truly-free auto-generation path (Path A).

Takes the next unused story prompt from prompts.json, generates a
vertical MP4 that feels alive, drops it in videos/, and appends it to
queue.json so bot.py publishes it on schedule.

Each story becomes THREE scenes (hook / conflict / lesson):
  * 3 different photorealistic images (different prompts + seeds),
  * varied Ken Burns motion per scene (zoom-in, pan, zoom-out),
  * crossfades between scenes,
  * big bold animated captions, synced per scene,
  * a real voiceover per scene via edge-tts (free, no key):
    Spanish stories use es-MX-DaliaNeural, English en-US-AriaNeural.
    Scene length follows the narration, ~21s total, 720x1280.
  * Clean voice only — no fake music bed. If edge-tts is unavailable
    the video still builds, silent, 7s per scene.

Image providers:
  1. Default: Pollinations image API — free, NO account, NO API key:
       GET https://image.pollinations.ai/prompt/<urlencoded prompt>
           ?width=720&height=1280&seed=<n>&nologo=true
  2. Optional fallback per scene: Hugging Face text-to-image
     (env HF_TOKEN + HF_IMAGE_MODEL). HF's included free credits
     deplete quickly (HTTP 402), which is why Pollinations is default.
     Set env IMAGE_PROVIDER=hf to try HF first instead.
  3. Optional: if env HF_VIDEO_MODEL is set (and HF_TOKEN present),
     text-to-video is tried first (single clip, caption overlay).
     The hf-inference provider serves NO text-to-video models.

prompts.json format: each item has title/prompt/caption/overlay/tags
and may carry an explicit "scenes" list of
{"prompt": ..., "narration": ..., "caption": ...} (3 entries) plus
"lang": "es"|"en". Without "scenes", the three scenes are derived
from prompt/title/caption/overlay automatically.

Safety:
  * --dry-run is the DEFAULT. Nothing is generated or queued unless
    you pass --live.
  * No credential is required. HF token, if used, comes ONLY from env
    HF_TOKEN. Never hardcode it.
  * prompts.json tracks used prompts ("used": true) so stories don't
    repeat; add new prompts any time.

Honest limits: Pollinations free tier is rate-limited per IP (about
one image at a time, ~45s apart — 3 scenes can take a few minutes),
images may carry a small Pollinations watermark even with
nologo=true, output area is capped (~768x768, aspect kept; ffmpeg
upscales to 720x1280), characters may not look identical across the
3 scenes, and quality is below Muse-made videos. See README.md.
"""

import argparse
import asyncio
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

# edge-tts voices (free, no key). Env TTS_VOICE_ES / TTS_VOICE_EN override.
VOICES = {"es": "es-MX-DaliaNeural", "en": "en-US-AriaNeural"}
# Orlando's realism bar, appended to EVERY scene image prompt.
HYPERREAL_STYLE = (
    ", hyperrealistic candid smartphone photo, photorealistic, shot on "
    "iPhone, natural window light, real skin texture with pores, "
    "imperfect framing, lived-in Hoboken Jersey City apartment, "
    "authentic everyday people, no illustration, no cartoon, no CGI "
    "look, no airbrushed skin, no text in image, no watermark")
FPS = 30
CROSSFADE = 0.6          # seconds of overlap between scenes
MIN_SCENE, MAX_SCENE = 7.0, 9.0   # scene length clamp (narration + pad)
SILENT_SCENE = 7.0       # per-scene length when no voiceover

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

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


def detect_lang(item: dict) -> str:
    if item.get("lang") in ("es", "en"):
        return item["lang"]
    text = f"{item.get('title', '')} {item.get('caption', '')}".lower()
    if re.search(r"[áéíóúñ¿¡]", text) or re.search(
            r"\b(mi|el|la|los|las|una|historia|cuenta|vota|roommate se)\b", text):
        return "es"
    return "en"


def derive_scenes(item: dict) -> list[dict]:
    """Three scenes from an explicit list, or derived from the story."""
    scenes = item.get("scenes")
    if scenes and len(scenes) >= 3:
        return [dict(s) for s in scenes[:3]]
    lang = detect_lang(item)
    base = item["prompt"].rstrip(". ")
    overlay = item.get("overlay") or item["title"].split("|")[0].strip()
    # First real sentence of the caption = the conflict beat.
    caption = re.sub(r"#\S+", "", item.get("caption", ""))
    caption = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", caption)
    first = re.split(r"(?<=[.!?…])\s+", caption.strip())[0].strip(" .…")
    if lang == "es":
        lesson_narr = "¿Tú qué harías? Vota A o B y cuenta tu historia."
        lesson_cap = "¿A o B? Comenta tu historia"
        conflict_narr = first or overlay
    else:
        lesson_narr = "What would you do? Vote A or B and tell your story."
        lesson_cap = "A or B? Tell your story"
        conflict_narr = first or overlay
    return [
        {"prompt": base + ", dramatic close-up, strong shocked expression, "
                          "cinematic phone photo, no text",
         "narration": overlay.rstrip(".") + ".",
         "caption": overlay},
        {"prompt": base + ", wider shot from a different angle, same people "
                          "and place, tense body language, candid phone "
                          "photo, no text",
         "narration": conflict_narr.rstrip(".") + ".",
         "caption": conflict_narr},
        {"prompt": base + ", calmer moment afterwards, same place, person "
                          "looking at phone thinking, soft evening light, "
                          "candid phone photo, no text",
         "narration": lesson_narr,
         "caption": lesson_cap},
    ]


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
    for attempt in range(10):
        try:
            resp = requests.get(url, timeout=timeout,
                                headers={"User-Agent": "hommie-posting-bot"})
        except requests.RequestException as exc:
            last_error = exc
            time.sleep(20)
            continue
        ctype = resp.headers.get("Content-Type", "")
        if resp.status_code == 200 and resp.content and "image" in ctype:
            return resp.content
        last_error = RuntimeError(
            f"Pollinations -> HTTP {resp.status_code} ({ctype}): "
            f"{resp.text[:200] if 'image' not in ctype else 'bad image'}")
        if resp.status_code not in (402, 429, 500, 502, 503, 504):
            break
        # Free tier: 1 image / 45s per network; body says "Retry after Ns".
        m = re.search(r"[Rr]etry after (\d+)s", resp.text)
        wait = min(int(m.group(1)) + 3, 90) if m else 50
        log.info("Pollinations rate-limited, retry in %ds (attempt %d)",
                 wait, attempt + 1)
        time.sleep(wait)
    raise RuntimeError(f"Pollinations image failed: {last_error}")


def scene_seed(item: dict, index: int) -> int:
    """Stable, different seed per scene so retries reproduce images."""
    return zlib.crc32(
        f"{item['title']}|scene{index}".encode()) % 1_000_000


def fetch_scene_image(item: dict, scene: dict, index: int,
                      token: str | None, dest: Path) -> None:
    """One scene image: Pollinations default, HF fallback (or flipped)."""
    provider = (env("IMAGE_PROVIDER") or "pollinations").lower()
    image_model = env("HF_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL
    prompt = scene["prompt"].rstrip(". ") + HYPERREAL_STYLE

    def via_pollinations() -> bytes:
        log.info("Scene %d: Pollinations free image (no key) ...", index + 1)
        return pollinations_image(prompt, scene_seed(item, index))

    def via_hf() -> bytes:
        if not token:
            raise RuntimeError("HF_TOKEN not set")
        log.info("Scene %d: HF text-to-image %s ...", index + 1, image_model)
        return hf_inference(image_model, prompt, token, timeout=300)

    order = [via_hf, via_pollinations] if provider == "hf" \
        else [via_pollinations, via_hf]
    last_error = None
    for attempt in order:
        try:
            dest.write_bytes(attempt())
            return
        except Exception as exc:
            last_error = exc
            log.warning("Scene %d %s failed (%s); trying next provider",
                        index + 1, attempt.__name__, exc)
    raise RuntimeError(f"Scene {index + 1} image failed: {last_error}")


# ------------------------------------------------------------------ voiceover
def synthesize_voice(text: str, lang: str, dest: Path) -> bool:
    """Free voiceover, no key: edge-tts primary, Google Translate TTS
    fallback (plain HTTPS; edge-tts websockets break behind some
    proxies). False if both unavailable — video still builds silent."""
    voice = env(f"TTS_VOICE_{lang.upper()}") or VOICES[lang]
    try:
        import edge_tts
    except ImportError:
        log.warning("edge-tts not installed; trying fallback TTS")
        edge_tts = None
    if edge_tts is not None:
        try:
            async def _run() -> None:
                # Honor HTTPS_PROXY + SSL_CERT_FILE when present
                # (sandbox egress proxy); on GitHub Actions neither is
                # needed and edge-tts defaults apply.
                proxy = env("HTTPS_PROXY") or env("https_proxy")
                ca_file = env("SSL_CERT_FILE")
                if ca_file and Path(ca_file).exists():
                    import ssl
                    import edge_tts.communicate as _comm
                    _comm.SSL_CTX = ssl.create_default_context(
                        cafile=ca_file)
                comm = edge_tts.Communicate(
                    text, voice, rate="+8%", proxy=proxy,
                    connect_timeout=10, receive_timeout=25)
                await comm.save(str(dest))
            asyncio.run(_run())
            if dest.exists() and dest.stat().st_size > 1000:
                log.info("Voiceover edge-tts %s: %r", voice, text[:60])
                return True
        except Exception as exc:
            log.warning("edge-tts failed (%s); trying fallback TTS", exc)
    try:
        resp = requests.get(
            "https://translate.google.com/translate_tts",
            params={"ie": "UTF-8", "client": "tw-ob", "tl": lang,
                    "q": text[:200]},
            headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
        if resp.status_code == 200 and len(resp.content) > 1000:
            dest.write_bytes(resp.content)
            log.info("Voiceover fallback TTS (%s): %r", lang, text[:60])
            return True
        log.warning("Fallback TTS -> HTTP %s", resp.status_code)
    except Exception as exc:
        log.warning("Fallback TTS failed (%s); scene will be silent", exc)
    return False


def media_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True)
    return float(out.stdout.strip())


# ------------------------------------------------------------------- ffmpeg
def run_ffmpeg(args: list[str]) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
    log.info("ffmpeg %s", " ".join(args[:6]) + " ...")
    subprocess.run(cmd, check=True)


def wrap_caption(text: str, width: int = 22, max_lines: int = 4) -> str:
    text = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", text).strip()
    words, lines, cur = text.split(), [], ""
    for word in words:
        if len(cur) + len(word) + 1 > width and cur:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:max_lines])


# Varied Ken Burns per scene: zoom-in / pan-right / zoom-out.
def ken_burns(index: int, frames: int) -> str:
    if index % 3 == 0:      # push in on the hook
        return (f"zoompan=z='min(zoom+0.0022,1.28)':d={frames}:"
                "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'")
    if index % 3 == 1:      # slow pan across the conflict
        return (f"zoompan=z='1.18':d={frames}:"
                f"x='(iw-iw/zoom)*on/{frames}':y='ih/2-(ih/zoom/2)'")
    # pull back for the lesson / question
    return (f"zoompan=z='if(eq(on,0),1.28,max(zoom-0.0022,1.0))':d={frames}:"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'")


def scene_segment(image: Path, caption: str, seconds: float, index: int,
                  tmp: Path, out: Path) -> None:
    """One silent 720x1280 scene: Ken Burns + animated bold caption."""
    cap_file = tmp / f"caption{index}.txt"
    cap_file.write_text(wrap_caption(caption), encoding="utf-8")
    font = next((f for f in FONT_CANDIDATES if Path(f).exists()), None)
    font_opt = f"fontfile={font}:" if font else ""
    frames = int(seconds * FPS)
    vf = (
        "scale=1440:2560:force_original_aspect_ratio=increase,"
        "crop=1440:2560,"
        f"{ken_burns(index, frames)}:s=720x1280:fps={FPS},"
        # Caption fades + rises in during the first half second.
        f"drawtext=textfile={cap_file}:expansion=none:{font_opt}"
        "fontsize=54:fontcolor=white:borderw=2:bordercolor=black@0.6:"
        "box=1:boxcolor=black@0.55:boxborderw=20:"
        "x=(w-text_w)/2:"
        "y='h-text_h-120+46*exp(-4*t)':"
        "alpha='if(lt(t,0.45),t/0.45,1)':line_spacing=12"
    )
    run_ffmpeg([
        "-loop", "1", "-i", str(image),
        "-vf", vf, "-t", f"{seconds:.3f}", "-an",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS),
        str(out),
    ])


def assemble(segments: list[Path], durations: list[float],
             voices: list[Path | None], out: Path) -> None:
    """Crossfade scenes; delay each narration to its scene; clean voice."""
    args: list[str] = []
    for seg in segments:
        args += ["-i", str(seg)]
    voice_idx = []
    for v in voices:
        if v is not None:
            voice_idx.append(len(segments) + len(voice_idx))
            args += ["-i", str(v)]
        else:
            voice_idx.append(None)

    filters = []
    # Video: chained crossfades.
    label, offset = "0:v", 0.0
    for i in range(1, len(segments)):
        offset += durations[i - 1] - CROSSFADE
        filters.append(
            f"[{label}][{i}:v]xfade=transition=fade:"
            f"duration={CROSSFADE}:offset={offset:.3f}[vx{i}]")
        label = f"vx{i}"
    filters.append(f"[{label}]format=yuv420p[vout]")
    total = sum(durations) - CROSSFADE * (len(segments) - 1)

    # Audio: narration starts 0.3s into its scene; no fake music bed.
    starts, t = [], 0.3
    for i, d in enumerate(durations):
        starts.append(t)
        t += d - CROSSFADE
    audio_labels = []
    for i, idx in enumerate(voice_idx):
        if idx is None:
            continue
        delay = int(starts[i] * 1000)
        filters.append(
            f"[{idx}:a]aresample=44100,adelay={delay}|{delay}[a{i}]")
        audio_labels.append(f"[a{i}]")
    if audio_labels:
        filters.append(
            "".join(audio_labels) +
            f"amix=inputs={len(audio_labels)}:normalize=0,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11,apad[aout]")
    else:
        filters.append("anullsrc=channel_layout=stereo:sample_rate=44100[aout]")

    run_ffmpeg([
        *args,
        "-filter_complex", ";".join(filters),
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{total:.3f}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "160k", "-shortest", str(out),
    ])


def normalize_video(src: Path, caption: str, out: Path) -> None:
    """Re-encode a generated clip to 720x1280 with caption overlay."""
    cap_file = src.with_suffix(".caption.txt")
    cap_file.write_text(wrap_caption(caption), encoding="utf-8")
    font = next((f for f in FONT_CANDIDATES if Path(f).exists()), None)
    font_opt = f"fontfile={font}:" if font else ""
    vf = (
        "scale=720:1280:force_original_aspect_ratio=increase,"
        "crop=720:1280,"
        f"drawtext=textfile={cap_file}:expansion=none:{font_opt}"
        "fontsize=54:fontcolor=white:borderw=2:bordercolor=black@0.6:"
        "box=1:boxcolor=black@0.55:boxborderw=20:"
        "x=(w-text_w)/2:y=h-text_h-120:line_spacing=12"
    )
    run_ffmpeg([
        "-i", str(src),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf", vf, "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(FPS),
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
    """Generate the 3-scene MP4 for one story; return its path in videos/."""
    VIDEOS_DIR.mkdir(exist_ok=True)
    video_id = f"{date.today().isoformat()}-{slugify(item['title'])}"
    out = VIDEOS_DIR / f"{video_id}.mp4"
    lang = detect_lang(item)
    scenes = derive_scenes(item)
    video_model = env("HF_VIDEO_MODEL") or DEFAULT_VIDEO_MODEL

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        if video_model and token:
            try:
                log.info("Trying text-to-video model %s ...", video_model)
                raw = hf_inference(video_model, item["prompt"], token)
                src = tmp / "raw.mp4"
                src.write_bytes(raw)
                normalize_video(src, item.get("overlay") or item["title"], out)
                log.info("Video model succeeded -> %s", out.name)
                return out
            except Exception as exc:
                log.warning("Text-to-video unavailable (%s); "
                            "falling back to 3-scene path", exc)

        segments, durations, voices = [], [], []
        last_image: Path | None = None
        for i, scene in enumerate(scenes):
            img = tmp / f"scene{i}.jpg"
            try:
                fetch_scene_image(item, scene, i, token, img)
                last_image = img
            except Exception as exc:
                if last_image is None:
                    raise
                # Reuse the previous scene's image (different motion +
                # caption still reads as a new beat) rather than fail.
                log.warning("Scene %d image failed (%s); reusing previous",
                            i + 1, exc)
                img.write_bytes(last_image.read_bytes())
            if i < len(scenes) - 1:
                # Free tier is 1 image / 45s per network; wait it out
                # instead of burning retries.
                log.info("Waiting 46s for Pollinations free-tier window")
                time.sleep(46)

            voice = tmp / f"voice{i}.mp3"
            narration = (scene.get("narration") or "").strip()
            have_voice = bool(narration) and synthesize_voice(
                narration, lang, voice)
            if have_voice:
                seconds = min(max(media_duration(voice) + 1.4,
                                  MIN_SCENE), MAX_SCENE)
                voices.append(voice)
            else:
                seconds = SILENT_SCENE
                voices.append(None)
            durations.append(seconds)
            seg = tmp / f"segment{i}.mp4"
            scene_segment(img, scene.get("caption") or narration,
                          seconds, i, tmp, seg)
            segments.append(seg)
            log.info("Scene %d ready: %.1fs, voice=%s",
                     i + 1, seconds, "yes" if have_voice else "no")

        assemble(segments, durations, voices, out)
        log.info("3-scene video assembled -> %s (%.1fs)",
                 out.name, media_duration(out))
        return out


def self_test() -> int:
    """Offline check: 3 gradient scenes, crossfades, silent audio."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        segments, durations = [], []
        for i, (c0, c1) in enumerate([("0x0f766e", "0x111827"),
                                      ("0x7c2d12", "0x111827"),
                                      ("0x1e3a8a", "0x111827")]):
            img = tmp / f"test{i}.png"
            run_ffmpeg(["-f", "lavfi", "-i",
                        f"gradients=s=720x1280:c0={c0}:c1={c1}",
                        "-frames:v", "1", str(img)])
            seg = tmp / f"seg{i}.mp4"
            scene_segment(img, f"Self test scene {i + 1}", 3.0, i, tmp, seg)
            segments.append(seg)
            durations.append(3.0)
        out = tmp / "self-test.mp4"
        assemble(segments, durations, [None, None, None], out)
        size = out.stat().st_size
        log.info("Self-test MP4 built: %d bytes, %.1fs",
                 size, media_duration(out))
        return 0 if size > 10_000 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="actually generate (default is dry-run)")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would happen (default)")
    parser.add_argument("--self-test", action="store_true",
                        help="offline ffmpeg check, no network")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    data = load_prompts()
    item = next_prompt(data)
    if item is None:
        log.info("No unused prompts in prompts.json — add more stories.")
        return 0

    token = env("HF_TOKEN")
    lang = detect_lang(item)
    scenes = derive_scenes(item)
    log.info("Next prompt: %s (lang=%s, %d scenes)", item["title"], lang,
             len(scenes))
    for i, s in enumerate(scenes):
        log.info("  scene %d caption=%r narration=%r",
                 i + 1, s.get("caption"), s.get("narration"))

    if not args.live:
        log.info("DRY-RUN: would generate videos/%s-%s.mp4 (3 scenes, "
                 "voice %s) and queue it. Re-run with --live.",
                 date.today().isoformat(), slugify(item["title"]),
                 VOICES[lang])
        return 0

    # No credential required: Pollinations + edge-tts are free, no key.
    # HF_TOKEN, when present, only enables the HF image fallback.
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
