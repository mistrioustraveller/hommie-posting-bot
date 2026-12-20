---
title: Hommie Posting Bot
emoji: 🤖
colorFrom: purple
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
---

# Hommie Posting Bot (free)

Uploads **pre-made** Hommie videos from a queue to YouTube, TikTok and
Instagram Reels, 3×/day, using only the platforms' **official APIs**.
Runs free on GitHub Actions (public repos: unlimited minutes; private
repos: 2,000 free minutes/month — this bot uses ~1–3 min per run).
Also runs as a free **Hugging Face Space** (see §6) — good for hosting,
a status page and manual runs, but free Spaces sleep, so GitHub Actions
remains the reliable scheduler.

It does **not** create videos and does **not** automate comments on
other people's videos (see *Honest limitations*).

## How it works

1. You (or Muse) drop MP4 files into `videos/` and list them in
   `queue.json` (copy `queue.example.json` to start).
2. Each run posts the **next unposted** video to every platform whose
   credentials are configured, then records it in `state.json` so it
   never posts twice.
3. GitHub Actions runs it at ≈ 9:35 AM / 1:35 PM / 6:36 PM ET daily
   (`.github/workflows/post.yml`) and commits `state.json` back.

Safe by default: `python bot.py` is a **dry run** — it only prints what
it would do. Real uploads need `python bot.py --live`.

```bash
pip install -r requirements.txt
python bot.py                      # dry run (default, safe)
python bot.py --platform youtube   # dry run, one platform
python bot.py --live --next        # really post the next video
```

Credentials come **only** from environment variables / GitHub Secrets.
Never paste tokens into code, `queue.json`, or chat.

| Secret | Used for |
|---|---|
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | YouTube Data API v3 |
| `TIKTOK_ACCESS_TOKEN` | TikTok Content Posting API |
| `INSTAGRAM_BUSINESS_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN` | Instagram Graph API |

A platform whose secrets are missing is skipped gracefully — you can
start with YouTube only and add the others later.

---

## Setup (one time, ~1 hour + approval waits)

### 1. GitHub repo + Actions
1. Create a free account at github.com (if you don't have one).
2. Create a new repository, e.g. `hommie-posting-bot`. **Private is
   fine** (2,000 free Actions minutes/month is plenty).
3. Upload this whole folder to the repo (web upload or `git push`).
   Keep each MP4 under 100 MB (GitHub limit).
4. In the repo: **Settings → Secrets and variables → Actions → New
   repository secret** — add each secret from the table above as you
   obtain it below.
5. **Actions tab** → enable workflows if asked. Use **Run workflow**
   to test manually; the 3 daily schedules then run on their own.
   (Scheduled workflows pause after 60 days with no repo activity —
   the bot's own `state.json` commits keep it alive while posting.)

### 2. YouTube (easiest — do this first)
1. Go to console.cloud.google.com → create a project, e.g. `hommie-bot`.
2. **APIs & Services → Library** → enable **YouTube Data API v3**
   (free quota: 10,000 units/day; one upload ≈ 1,600 units, so
   3 uploads/day fits comfortably).
3. **APIs & Services → OAuth consent screen**: External, app name
   `Hommie Bot`, add your email; add yourself as a **test user**.
   ⚠️ While the app is in "Testing", refresh tokens expire after
   7 days. Click **Publish app** to make tokens long-lived (for the
   upload-only scope this normally needs no Google verification
   review, but Google may still ask — follow its prompts).
4. **Credentials → Create credentials → OAuth client ID** → type
   **Desktop app**. Save the Client ID + Client Secret as the
   `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` secrets.
5. Get a refresh token once, on your computer:
   ```bash
   pip install google-auth-oauthlib
   python - <<'EOF'
   from google_auth_oauthlib.flow import InstalledAppFlow
   flow = InstalledAppFlow.from_client_secrets_file(
       "client_secret.json",  # downloaded from Google Cloud
       ["https://www.googleapis.com/auth/youtube.upload"])
   creds = flow.run_local_server(port=0)
   print("REFRESH TOKEN:", creds.refresh_token)
   EOF
   ```
   Sign in as the Hommie YouTube channel account. Save the printed
   token as the `YOUTUBE_REFRESH_TOKEN` secret. Delete
   `client_secret.json` afterwards or keep it out of the repo.

### 3. TikTok (needs app approval — start early)
1. Go to developers.tiktok.com → register as a developer → **Create
   app** (e.g. `Hommie Poster`).
2. Add the **Content Posting API** product and request the
   `video.publish` scope. Fill in app description, icon, terms/privacy
   URLs (a simple public page works), and a demo video of the posting
   flow if asked. Submit for review — approval can take days to weeks.
3. ⚠️ **Until your app passes TikTok's audit, every post is forced
   private (only you can see it)** even if the bot requests public.
   After audit approval, posts go public normally.
4. Authorize your TikTok account (@orlandodltc) through the app's
   OAuth flow to get an access token; save it as `TIKTOK_ACCESS_TOKEN`.
   Access tokens expire (~24 h; refresh tokens ~1 year) — refresh it
   with TikTok's token endpoint and update the secret, or extend
   `bot.py` with the refresh call using your client key/secret.

### 4. Instagram (needs Business/Creator account)
1. In the Instagram app, switch @hommie.nj to a **Creator or Business**
   account and **link it to a Facebook Page** (Meta Accounts Center).
   The Graph API cannot post to personal accounts.
2. Go to developers.facebook.com → **Create app** (type: Business) →
   add the **Instagram Graph API** product.
3. Request permissions `instagram_basic`, `instagram_content_publish`,
   `pages_read_engagement` (App Review required for use beyond your
   own account; your own account works in development mode with a
   token generated for it).
4. Generate a **long-lived access token** (~60 days; refresh before it
   expires) and find your Instagram Business Account ID via the Graph
   API Explorer (`/me/accounts` → page → `instagram_business_account`).
5. Save them as `INSTAGRAM_ACCESS_TOKEN` and
   `INSTAGRAM_BUSINESS_ACCOUNT_ID` secrets.

### 5. Queue your videos
```bash
cp queue.example.json queue.json   # then edit titles/captions
# put the MP4 files in videos/ with the names referenced in queue.json
python bot.py                      # dry run — check the output
python bot.py --live --next        # post the first one for real
```
Then commit `queue.json` + `videos/` to GitHub and let Actions run.

### 6. Alternative hosting: Hugging Face Space (free)

The same bot also runs as a Hugging Face Space (`Dockerfile` + `app.py`
in this folder). The Space serves a status page and runs `bot.py` at
≈ 9:35 AM / 1:35 PM / 6:36 PM ET, plus a manual "Run bot now" link.
Use it **instead of or alongside** GitHub — but read the sleep warning
below before relying on it alone.

1. Create a free account at huggingface.co (if you don't have one).
2. **New → Space**: name it e.g. `hommie-posting-bot`, SDK =
   **Docker** (blank template), hardware = **CPU Basic (free)**.
   Visibility: **Private** is fine and safer (your queue/videos aren't
   public) — note free private Spaces still sleep.
3. Upload this whole folder to the Space (web upload, or
   `git clone https://huggingface.co/spaces/<you>/hommie-posting-bot`,
   copy files in, commit, push). The `README.md` frontmatter at the top
   of this file is what tells Hugging Face it's a Docker Space on
   port 7860 — don't delete it. Keep MP4s in `videos/` reasonably
   small; for big files use Git LFS.
4. In the Space: **Settings → Variables and secrets → New secret** —
   add the **same secret names** as GitHub (table above):
   `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`,
   `YOUTUBE_REFRESH_TOKEN`, `TIKTOK_ACCESS_TOKEN`,
   `INSTAGRAM_BUSINESS_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN`.
   Never put tokens in files or chat.
5. The Space builds and starts in **dry-run mode**. Open it: the status
   page shows which secrets are set, queue/posted counts, and the last
   run log. Click **Run bot now** to test.
6. When ready to really post, add one more secret: `HOMMIE_LIVE` = `1`.
   Optional but recommended: add `HOMMIE_RUN_TOKEN` = a long random
   string, so the manual-run link needs `?token=...` and strangers
   can't trigger runs.
7. Queue/state: `queue.json` + `videos/` ship inside the Space (update
   by uploading new files / pushing). `state.json` is written on the
   Space filesystem — on free Spaces that storage is **ephemeral**: a
   rebuild/restart can wipe it, and the bot could re-post a video.
   If you attach persistent storage (paid), set secret
   `HOMMIE_STATE_DIR` to its mount path (e.g. `/data`) and state is
   kept there. Without it, treat the Space as manual/status hosting
   and let GitHub Actions (which commits `state.json` back to the repo)
   be the system of record. **Don't run both schedulers live at once**
   unless they share state — you'd double-post.

**Sleep warning (important):** free Spaces pause after a period of
inactivity and only wake on a visit/request. A sleeping Space misses
its scheduled runs — there is no catch-up. So the Space schedule is
**best-effort only**. GitHub Actions remains the reliable scheduler;
Hugging Face is good for hosting, the status page, and manual runs.
(Keeping a free Space awake 24/7 needs paid hardware or external
pinging, which Hugging Face may throttle — not recommended.)

---

## Video generation — two paths

### Path A: truly-free auto-generation (`generate.py`, no key needed)

The bot can also *create* a video each day, free, from story prompts.
Default image provider is **Pollinations** — no account, no API key,
no credits:

```
GET https://image.pollinations.ai/prompt/<urlencoded prompt>?width=720&height=1280&seed=<n>&nologo=true
```

1. Edit `prompts.json` — each entry is one story: `title`, visual
   `prompt` (English works best for the models), `overlay` text burned
   into the video, `caption` + `tags` for posting, `lang` (`es`/`en`),
   and optionally `scenes`: 3 entries of `{prompt, caption, dialogue}`
   where `dialogue` is a list of `{speaker: "a"|"b", line}` —
   two characters talking, never a single narrator
   (hook / conflict / lesson). Without `scenes`, they are derived from
   the story automatically. Add stories any time; used ones are marked
   `"used": true` so they don't repeat.
2. `.github/workflows/generate.yml` runs daily at 08:00 EST (and via
   the manual "Run workflow" button): it fetches **3 Pollinations
   scene images**, voices each scene as **two-character dialogue**
   with **edge-tts** natural voices (free, no key; ES
   `es-MX-DaliaNeural` + `es-MX-JorgeNeural`, EN `en-US-AriaNeural` +
   `en-US-GuyNeural`, rate +12%, per-speaker pitch, small pauses —
   Google Translate TTS is only the last fallback, it's the robotic
   one), and builds a ~21–27s 720×1280 MP4 with ffmpeg — varied
   Ken Burns motion per scene (zoom-in / pan / zoom-out),
   crossfades, big bold animated captions, clean voices only (no
   fake music). If no TTS is available the video still builds,
   silent. The MP4
   lands in `videos/`, gets appended to `queue.json`, and `post.yml`
   publishes it. Test locally with `python generate.py --dry-run`
   (default) or `python generate.py --self-test` (offline check).
3. **Optional Hugging Face fallback:** if secret `HF_TOKEN` is set
   (free token at https://huggingface.co/settings/tokens), HF
   text-to-image (`HF_IMAGE_MODEL`, default
   `stabilityai/stable-diffusion-3-medium-diffusers`) is tried when
   Pollinations fails; set env `IMAGE_PROVIDER=hf` to flip the order.
   Text-to-video is opt-in only via `HF_VIDEO_MODEL`.
   ⚠️ **HF's included free credits deplete quickly** — once gone, HF
   returns HTTP 402 and generation stops until credits reset or you
   pay. That is exactly why Pollinations (no credits, no key) is the
   default and HF is only a fallback.

**Honest limits of Path A:** Pollinations' free tier is rate-limited
per IP (about one image at a time, ~45s apart — the script retries
patiently), output area is capped (~768×768, aspect kept; ffmpeg
upscales to 720×1280), and images may carry a small Pollinations
watermark even with `nologo=true`, and characters may not look
identical across the 3 scenes. Generated clips are ~21s with TTS
voiceover (not native dialogue, no lip-sync) and visibly below
Muse-made videos in realism. Treat it as a free filler/backup so the
channel never goes dark — not a replacement for Path B quality.

### Path B: Muse batch creation (best quality)

Muse creates a batch of finished videos (native dialogue, realistic,
Spanish-first winners), Orlando/Muse drops the MP4s into `videos/` and
adds entries to `queue.json` (see §5), and the bot publishes them on
schedule for free — no Muse tokens spent on posting days. Refill the
queue weekly. This is the recommended main path; Path A covers gaps.

---

## Honest limitations

- **Video creation:** Path A auto-generates free but lower-quality
  clips (see limits above); best-quality videos still come from Muse
  batches (Path B). TikTok AI Studio has no public API, so no bot can
  generate inside it.
- **No engagement-comment automation.** Auto-commenting on other
  people's videos violates YouTube/TikTok/Instagram terms and gets
  accounts flagged or banned (captchas, held comments, lockouts).
  Engagement stays manual / with Muse.
- **API approvals take time.** YouTube works same-day. TikTok Content
  Posting API requires app review, and **unaudited apps can only post
  privately** until TikTok audits/approves the app. Instagram requires
  a Business/Creator account linked to a Facebook Page plus a Meta app
  (App Review for full use).
- **Tokens expire.** YouTube refresh token: long-lived once the OAuth
  app is published (7 days while in Testing). TikTok access token:
  ~24 h (use its refresh token). Instagram long-lived token: ~60 days.
  When a platform starts failing auth, regenerate/refresh that token
  and update the GitHub secret.
- **Quotas/rate limits:** YouTube free quota allows ~6 uploads/day;
  TikTok/Instagram cap API posts per day too. 3/day is safely inside.
- **GitHub Actions cron is best-effort:** runs can start a few minutes
  late, and cron is UTC (the workflow targets EST; during daylight
  time posts land ~1 hour later ET unless you edit the cron hours).
- **Hugging Face free Spaces sleep when idle**, so Space-scheduled
  runs can be missed entirely, and free Space storage is ephemeral
  (`state.json` can reset → possible re-post). Use the Space for
  hosting/status/manual runs; GitHub Actions is the reliable
  scheduler. Don't run both live without shared state.
- **Repo size:** short MP4s are fine, but delete already-posted videos
  from `videos/` occasionally; keep files < 100 MB each.
- First comments / pinned comments / location tags are not set by the
  APIs used here — captions and hashtags carry the call-to-action.
