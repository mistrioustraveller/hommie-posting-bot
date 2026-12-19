#!/usr/bin/env python3
"""
Hommie Posting Bot — Hugging Face Space wrapper.

Serves a small status page (port 7860, the Hugging Face default) and runs
bot.py on a schedule inside the Space: ~9:35 AM / 1:35 PM / 6:36 PM
America/New_York, matching the GitHub Actions schedule.

Credentials come from Space Secrets (Settings -> Variables and secrets),
using the SAME environment variable names as GitHub Actions:
  YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN
  TIKTOK_ACCESS_TOKEN
  INSTAGRAM_BUSINESS_ACCOUNT_ID, INSTAGRAM_ACCESS_TOKEN

Safety:
  * Scheduled/manual runs are DRY RUNS unless the Space Secret
    HOMMIE_LIVE=1 is set. Set it only when you are ready to really post.
  * The /run endpoint can be protected with a HOMMIE_RUN_TOKEN secret;
    then call /run?token=YOUR_TOKEN. Without it, anyone who finds the
    Space URL could trigger a run (still only posts the next queued
    video, and only live if HOMMIE_LIVE=1).

Honest limits (see README.md): free Spaces SLEEP when idle, so this
schedule is best-effort and can miss runs. GitHub Actions remains the
reliable scheduler; the Space is good for hosting, status, manual runs.
State (state.json) lives on the Space filesystem, which is EPHEMERAL on
free Spaces — it can reset on rebuild/restart, risking a re-post. If you
attach persistent storage, set HOMMIE_STATE_DIR to its mount path
(e.g. /data) and state.json will be kept there via symlink.
"""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "7860"))
TZ = ZoneInfo("America/New_York")
# (hour, minute) ET — same times as .github/workflows/post.yml
SCHEDULE = [(9, 35), (13, 35), (18, 36)]
SECRET_NAMES = [
    "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN",
    "TIKTOK_ACCESS_TOKEN",
    "INSTAGRAM_BUSINESS_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN",
]

_lock = threading.Lock()
_last_run = {"at": None, "mode": None, "output": "(no run yet)"}
_last_slot = None  # "YYYY-MM-DD HH:MM" of last scheduled slot fired


def live_mode() -> bool:
    return os.environ.get("HOMMIE_LIVE", "").strip() == "1"


def setup_state_dir() -> None:
    """If HOMMIE_STATE_DIR is set (persistent storage), keep state.json there."""
    state_dir = os.environ.get("HOMMIE_STATE_DIR", "").strip()
    if not state_dir:
        return
    try:
        target_dir = Path(state_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "state.json"
        link = BASE / "state.json"
        if link.is_symlink() or not link.exists():
            if link.is_symlink():
                link.unlink()
            link.symlink_to(target)
            print(f"state.json -> {target} (persistent)", flush=True)
    except OSError as exc:
        print(f"WARNING: could not set up persistent state: {exc}", flush=True)


def run_bot(reason: str) -> str:
    """Run bot.py once (next video). Returns captured output."""
    mode = "live" if live_mode() else "dry-run"
    cmd = [sys.executable, str(BASE / "bot.py"), "--next"]
    if live_mode():
        cmd.append("--live")
    print(f"Running bot ({reason}, {mode}): {' '.join(cmd)}", flush=True)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=1800, cwd=BASE)
        output = (proc.stdout or "") + (proc.stderr or "")
        output += f"\n[exit code {proc.returncode}]"
    except Exception as exc:  # never let a run kill the Space
        output = f"ERROR running bot: {exc}"
    with _lock:
        _last_run.update(
            at=datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S %Z"),
            mode=f"{reason} / {mode}",
            output=output[-8000:],
        )
    print(output, flush=True)
    return output


def scheduler() -> None:
    global _last_slot
    while True:
        now = datetime.now(TZ)
        slot = now.strftime("%Y-%m-%d %H:%M")
        if (now.hour, now.minute) in SCHEDULE and slot != _last_slot:
            _last_slot = slot
            run_bot("scheduled")
        time.sleep(30)


def queue_status() -> tuple[int, int]:
    """(queued videos, posted records) — best effort, never raises."""
    queued = posted = 0
    for name in ("queue.json", "queue.example.json"):
        path = BASE / name
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                items = data.get("videos", data) if isinstance(data, dict) else data
                queued = len(items)
            except Exception:
                pass
            break
    state = BASE / "state.json"
    if state.exists():
        try:
            posted = len(json.loads(state.read_text(encoding="utf-8"))
                         .get("posted", {}))
        except Exception:
            pass
    return queued, posted


def status_html() -> bytes:
    queued, posted = queue_status()
    secrets = "".join(
        f"<tr><td><code>{name}</code></td>"
        f"<td>{'✅ set' if os.environ.get(name, '').strip() else '— missing'}</td></tr>"
        for name in SECRET_NAMES
    )
    with _lock:
        last = dict(_last_run)
    mode = "LIVE (HOMMIE_LIVE=1)" if live_mode() else \
        "DRY RUN (set HOMMIE_LIVE=1 secret to really post)"
    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Hommie Posting Bot</title>
<style>body{{font-family:system-ui,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem}}
pre{{background:#111;color:#eee;padding:1rem;overflow:auto;white-space:pre-wrap}}
table{{border-collapse:collapse}}td{{padding:.25rem .75rem .25rem 0}}</style></head>
<body>
<h1>🤖 Hommie Posting Bot</h1>
<p>Mode: <strong>{mode}</strong><br>
Schedule (best-effort — free Spaces sleep): 9:35 AM / 1:35 PM / 6:36 PM ET<br>
Queued videos: {queued} · Posted records: {posted}</p>
<h2>Secrets</h2>
<table>{secrets}</table>
<h2>Manual run</h2>
<p><a href="/run">Run bot now</a> (next queued video; dry run unless HOMMIE_LIVE=1)</p>
<h2>Last run</h2>
<p>{last['at'] or '—'} · {last['mode'] or '—'}</p>
<pre>{last['output']}</pre>
</body></html>"""
    return html.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server API)
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
        elif parsed.path == "/run":
            token = os.environ.get("HOMMIE_RUN_TOKEN", "").strip()
            given = parse_qs(parsed.query).get("token", [""])[0]
            if token and given != token:
                body = b"Forbidden: add ?token=YOUR_HOMMIE_RUN_TOKEN"
                self.send_response(403)
                self.send_header("Content-Type", "text/plain")
            else:
                threading.Thread(target=run_bot, args=("manual",),
                                 daemon=True).start()
                body = (b"Run started. Refresh the status page in a "
                        b"minute to see the log.")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
        elif parsed.path == "/":
            body = status_html()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        else:
            body = b"Not found"
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # keep Space logs readable
        print(f"{self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    setup_state_dir()
    threading.Thread(target=scheduler, daemon=True).start()
    print(f"Hommie bot Space listening on port {PORT} "
          f"({'LIVE' if live_mode() else 'dry-run'} mode)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
