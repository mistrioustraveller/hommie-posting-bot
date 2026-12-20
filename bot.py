#!/usr/bin/env python3
"""
Hommie Posting Bot — free, official-API-only uploader for pre-made videos.

Posts the next unposted video from queue.json to YouTube, TikTok and
Instagram Reels. Designed to run free on GitHub Actions cron or locally.

Safety:
  * --dry-run is the DEFAULT. Nothing is uploaded unless you pass --live.
  * Credentials come ONLY from environment variables / GitHub Secrets.
    Never hardcode tokens in this file or in queue.json.
  * state.json records what was posted where, so nothing posts twice.
  * A platform with missing credentials is skipped gracefully and
    non-fatally: exit 0 if at least one platform posted, exit 1 only
    if every configured platform failed (or none is configured).

This bot does NOT create videos and does NOT automate engagement
comments on other people's content (that violates platform ToS and
gets accounts banned). See README.md.
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
QUEUE_FILE = BASE / "queue.json"
EXAMPLE_QUEUE_FILE = BASE / "queue.example.json"
STATE_FILE = BASE / "state.json"
VIDEOS_DIR = BASE / "videos"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("hommie-bot")


# ---------------------------------------------------------------- queue/state
def load_queue() -> list[dict]:
    """Load queue.json; fall back to queue.example.json (for dry-run demos)."""
    path = QUEUE_FILE if QUEUE_FILE.exists() else EXAMPLE_QUEUE_FILE
    if not path.exists():
        log.error("No queue.json or queue.example.json found in %s", BASE)
        return []
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)
    items = data.get("videos", data) if isinstance(data, dict) else data
    log.info("Loaded %d video(s) from %s", len(items), path.name)
    return items


def load_state() -> dict:
    if STATE_FILE.exists():
        with STATE_FILE.open(encoding="utf-8") as fh:
            return json.load(fh)
    return {"posted": {}}


def save_state(state: dict) -> None:
    with STATE_FILE.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def next_unposted(queue: list[dict], state: dict, platforms: list[str]) -> dict | None:
    """First queue item not yet posted to ALL requested platforms."""
    for item in queue:
        done = state["posted"].get(item["id"], {})
        if any(p not in done for p in platforms):
            return item
    return None


# ------------------------------------------------------------------- helpers
def env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def video_path(item: dict) -> Path:
    p = Path(item["file"])
    return p if p.is_absolute() else BASE / p


# ------------------------------------------------------------------ YouTube
def post_youtube(item: dict, dry_run: bool) -> str | None:
    """Upload via YouTube Data API v3 (resumable upload, OAuth refresh token).

    Env: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN
    Returns the watch URL, or None if skipped/failed.
    """
    creds = {k: env(k) for k in
             ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")}
    path = video_path(item)
    if dry_run:
        log.info("[dry-run] YouTube: would upload %s as Short '%s'",
                 path.name, item["title"])
        return "dry-run"
    if not all(creds.values()):
        log.warning("YouTube: credentials missing (%s) — skipping.",
                    ", ".join(k for k, v in creds.items() if not v))
        return None
    if not path.exists():
        log.error("YouTube: video file not found: %s", path)
        return None
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except ImportError:
        log.error("YouTube: run `pip install -r requirements.txt` first.")
        return None

    credentials = Credentials(
        token=None,
        refresh_token=creds["YOUTUBE_REFRESH_TOKEN"],
        client_id=creds["YOUTUBE_CLIENT_ID"],
        client_secret=creds["YOUTUBE_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    youtube = build("youtube", "v3", credentials=credentials)
    body = {
        "snippet": {
            "title": item["title"][:100],
            "description": item.get("caption", ""),
            "tags": item.get("tags", []),
            "categoryId": "22",  # People & Blogs
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(str(path), mimetype="video/mp4",
                            resumable=True, chunksize=8 * 1024 * 1024)
    request = youtube.videos().insert(part="snippet,status", body=body,
                                      media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            log.info("YouTube: upload %d%%", int(status.progress() * 100))
    url = f"https://youtube.com/shorts/{response['id']}"
    log.info("YouTube: posted %s", url)
    return url


# ------------------------------------------------------------------- TikTok
def post_tiktok(item: dict, dry_run: bool) -> str | None:
    """Upload via TikTok Content Posting API (direct post, FILE_UPLOAD).

    Env: TIKTOK_ACCESS_TOKEN
    NOTE: until your TikTok app passes audit, posts are forced private
    (SELF_ONLY) by TikTok. See README.md.
    """
    token = env("TIKTOK_ACCESS_TOKEN")
    path = video_path(item)
    if dry_run:
        log.info("[dry-run] TikTok: would upload %s with caption '%s…'",
                 path.name, item.get("caption", "")[:60])
        return "dry-run"
    if not token:
        log.warning("TikTok: TIKTOK_ACCESS_TOKEN missing — skipping.")
        return None
    if not path.exists():
        log.error("TikTok: video file not found: %s", path)
        return None
    import requests

    size = path.stat().st_size
    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "application/json; charset=UTF-8"}
    init = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers=headers,
        json={
            "post_info": {
                "title": item.get("caption", "")[:2200],
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "disable_comment": False,
                "disable_duet": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            },
        },
        timeout=60,
    )
    init.raise_for_status()
    data = init.json()["data"]
    upload_url, publish_id = data["upload_url"], data["publish_id"]

    with path.open("rb") as fh:
        put = requests.put(
            upload_url,
            headers={"Content-Type": "video/mp4",
                     "Content-Length": str(size),
                     "Content-Range": f"bytes 0-{size - 1}/{size}"},
            data=fh, timeout=600,
        )
    put.raise_for_status()

    # Poll publish status (processing can take a minute or two).
    for _ in range(30):
        time.sleep(10)
        status = requests.post(
            "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
            headers=headers, json={"publish_id": publish_id}, timeout=60,
        ).json()["data"]
        state = status.get("status")
        log.info("TikTok: publish status %s", state)
        if state == "PUBLISH_COMPLETE":
            post_id = (status.get("publicaly_available_post_id") or [None])[0]
            return f"https://www.tiktok.com/@me/video/{post_id}" if post_id \
                else f"tiktok publish_id {publish_id}"
        if state in ("FAILED", "PUBLISH_FAILED"):
            log.error("TikTok: publish failed: %s", status)
            return None
    log.warning("TikTok: still processing; publish_id %s", publish_id)
    return f"tiktok publish_id {publish_id} (processing)"


# ----------------------------------------------------------------- Instagram
def post_instagram(item: dict, dry_run: bool) -> str | None:
    """Post a Reel via Instagram Graph API (resumable upload protocol).

    Env: INSTAGRAM_BUSINESS_ACCOUNT_ID, INSTAGRAM_ACCESS_TOKEN
    Requires a Business/Creator account linked to a Facebook Page.
    """
    account_id = env("INSTAGRAM_BUSINESS_ACCOUNT_ID")
    token = env("INSTAGRAM_ACCESS_TOKEN")
    path = video_path(item)
    if dry_run:
        log.info("[dry-run] Instagram: would post Reel %s with caption '%s…'",
                 path.name, item.get("caption", "")[:60])
        return "dry-run"
    if not account_id or not token:
        log.warning("Instagram: INSTAGRAM_BUSINESS_ACCOUNT_ID / "
                    "INSTAGRAM_ACCESS_TOKEN missing — skipping.")
        return None
    if not path.exists():
        log.error("Instagram: video file not found: %s", path)
        return None
    import requests

    graph = "https://graph.facebook.com/v21.0"
    # 1) Create resumable-upload container.
    container = requests.post(
        f"{graph}/{account_id}/media",
        data={"media_type": "REELS", "upload_type": "resumable",
              "caption": item.get("caption", ""), "access_token": token},
        timeout=60,
    )
    container.raise_for_status()
    container_id = container.json()["id"]
    upload_uri = container.json().get(
        "uri", f"https://rupload.facebook.com/ig-api-upload/v21.0/{container_id}")

    # 2) Upload the file bytes.
    size = path.stat().st_size
    with path.open("rb") as fh:
        up = requests.post(
            upload_uri,
            headers={"Authorization": f"OAuth {token}", "offset": "0",
                     "file_size": str(size)},
            data=fh, timeout=600,
        )
    up.raise_for_status()

    # 3) Wait for processing, then publish.
    for _ in range(30):
        time.sleep(10)
        check = requests.get(
            f"{graph}/{container_id}",
            params={"fields": "status_code", "access_token": token},
            timeout=60,
        ).json()
        code = check.get("status_code")
        log.info("Instagram: container status %s", code)
        if code == "FINISHED":
            break
        if code == "ERROR":
            log.error("Instagram: container error %s", check)
            return None
    publish = requests.post(
        f"{graph}/{account_id}/media_publish",
        data={"creation_id": container_id, "access_token": token},
        timeout=60,
    )
    publish.raise_for_status()
    media_id = publish.json()["id"]
    permalink = requests.get(
        f"{graph}/{media_id}",
        params={"fields": "permalink", "access_token": token}, timeout=60,
    ).json().get("permalink", f"instagram media {media_id}")
    log.info("Instagram: posted %s", permalink)
    return permalink


POSTERS = {"youtube": post_youtube, "tiktok": post_tiktok,
           "instagram": post_instagram}

# Env vars each platform needs. A platform missing any of these is
# "not configured": it is skipped non-fatally (never counted as a
# failure) and does not block the queue from advancing.
PLATFORM_ENV = {
    "youtube": ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET",
                "YOUTUBE_REFRESH_TOKEN"),
    "tiktok": ("TIKTOK_ACCESS_TOKEN",),
    "instagram": ("INSTAGRAM_BUSINESS_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"),
}


def is_configured(platform: str) -> bool:
    return all(env(name) for name in PLATFORM_ENV[platform])


# ---------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(
        description="Hommie posting bot (official APIs, pre-made videos).")
    parser.add_argument("--live", action="store_true",
                        help="Actually upload. Without this flag the bot "
                             "runs in safe --dry-run mode.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview only (this is the default).")
    parser.add_argument("--platform", choices=[*POSTERS, "all"], default="all",
                        help="Post to one platform only (default: all).")
    parser.add_argument("--next", action="store_true",
                        help="Post only the next unposted video (default "
                             "behavior; one video per run).")
    parser.add_argument("--all-queued", action="store_true",
                        help="Post every unposted video in the queue "
                             "(use sparingly — platform rate limits).")
    args = parser.parse_args()

    dry_run = not args.live
    if dry_run:
        log.info("DRY-RUN mode: nothing will be uploaded. "
                 "Pass --live to really post.")
    platforms = list(POSTERS) if args.platform == "all" else [args.platform]

    # Platforms without credentials are skipped, never fatal. Only
    # configured platforms are attempted, and only they decide whether
    # a video still needs posting — otherwise a never-configured
    # platform would block the queue on the same video forever.
    # (Dry-run previews every requested platform regardless.)
    configured = [p for p in platforms if is_configured(p)]
    for platform in platforms:
        if platform not in configured:
            log.warning("%s: credentials missing (%s) — skipping "
                        "(not a failure).", platform,
                        ", ".join(n for n in PLATFORM_ENV[platform]
                                  if not env(n)))
    effective = platforms if dry_run else configured
    if not effective:
        log.error("No requested platform is configured — nothing can "
                  "post. Set the missing secrets and retry.")
        return 1

    queue = load_queue()
    if not queue:
        return 1
    state = load_state()

    if args.all_queued:
        todo = [i for i in queue
                if any(p not in state["posted"].get(i["id"], {})
                       for p in effective)]
    else:
        nxt = next_unposted(queue, state, effective)
        todo = [nxt] if nxt else []
    if not todo:
        log.info("Queue empty / everything already posted. Nothing to do.")
        return 0

    successes = 0
    failures = 0
    for item in todo:
        log.info("Video '%s' (%s)", item["id"], item["title"])
        done = state["posted"].setdefault(item["id"], {})
        for platform in effective:
            if platform in done:
                log.info("%s: already posted (%s) — skipping.",
                         platform, done[platform]["url"])
                continue
            try:
                url = POSTERS[platform](item, dry_run)
            except Exception as exc:  # keep going on other platforms
                log.exception("%s failed: %s", platform, exc)
                url = None
            if url:
                successes += 1
                if not dry_run:
                    done[platform] = {
                        "url": url,
                        "posted_at": datetime.now(timezone.utc).isoformat(),
                    }
                    # Persist immediately, so a later platform's
                    # failure/crash can never cause a repost.
                    save_state(state)
            else:
                failures += 1
    if dry_run:
        log.info("Dry-run complete. No state changed, nothing uploaded.")
        return 0
    if successes:
        save_state(state)  # final flush; already saved per success above
        if failures:
            log.warning("Posted to %d platform(s); %d configured "
                        "platform(s) failed and will retry next run. "
                        "Exiting 0 so state is committed.",
                        successes, failures)
        return 0
    log.error("All configured platforms failed (%d failure(s), "
              "0 posted).", failures)
    return 1


if __name__ == "__main__":
    sys.exit(main())
