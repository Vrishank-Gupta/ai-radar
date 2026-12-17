# AI Radar

A personal AI and tech intelligence app. It **collects** new items from free public sources, **filters** them against your profile, and writes a short **digest** answering: *What shipped? Why does it matter to me? What should I try?*

Every data source is free and needs no key. The only optional cost is the Anthropic API for LLM scoring and the written digest. Without a key the app runs in **free mode**: scoring uses rules only and the digest is built from a template.

## Setup

```powershell
# 1. Install uv (once)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 2. Install dependencies (creates .venv with Python 3.12)
uv sync

# 3. Configure
copy .env.example .env        # set RADAR_CONTACT_EMAIL; optionally ANTHROPIC_API_KEY
notepad config\profile.yaml   # fill in your product, competitors, stack, keywords

# 4. Check every source is reachable
uv run python scripts/smoke_test_sources.py
```

**Fill in `config/profile.yaml` first.** It drives the keyword searches (HN, Google News), the rules filter and the LLM prompt. Values in `<angle brackets>` are placeholders and are ignored.

**OneDrive tip (do this once):** OneDrive locks files inside `.venv` while syncing, which breaks installs and slows startup. Keep the environment outside OneDrive. In PowerShell, run this, then open a new terminal and run `uv sync`:

```powershell
setx UV_PROJECT_ENVIRONMENT "$env:LOCALAPPDATA\ai-radar\venv"
```

The database already lives outside OneDrive, in `%LOCALAPPDATA%\ai-radar\radar.db`, because a synced live SQLite file can be corrupted.

## Daily use

```powershell
uv run radar fetch               # all enabled sources that are due (respects min_interval_min)
uv run radar fetch --force       # ignore intervals
uv run radar fetch --only arxiv  # one source
uv run radar score               # rules filter, then LLM in batches of 20 (or rules only)
uv run radar score --dry-run     # show what would be sent to the LLM, with estimated cost
uv run radar score --rescore 3   # after editing profile.yaml: re-rank the last 3 days too
uv run radar digest              # writes digests/YYYY-MM-DD.md
uv run radar digest --dry-run
uv run radar feedback 123 up     # rate an item; the last 30 ratings feed the scoring prompt
uv run radar status              # item counts, last fetch per source, LLM spend
```

`--no-llm` on `score` or `digest` forces free mode even when a key is set.

## Web app (phone-friendly)

```powershell
uv run radar serve          # http://localhost:8000 on this computer
uv run radar serve --lan    # also prints a http://192.168.x.x:8000 address for your phone (same Wi-Fi)
```

- **Feed:** cards ranked by relevance, one per story, with "+N sources" when several sources covered it. Filter by Today, 3 days, Week or Month, by Unread or Starred, and by category, or search. Each card has star, mark-read and thumbs up/down. Opening an article marks it read.
- **Listen:** the podcast player. It has chapters (tap to jump), ±15/30 s skips and 1×–1.5× speed, and it remembers where you stopped.
- **Digests:** the weekly Markdown digests, rendered for reading.
- **Install it like an app:** in Chrome on Android, ⋮ → *Add to Home screen*. On iPhone in Safari, Share → *Add to Home Screen*.

There's no login, so anyone on your Wi-Fi can open it in `--lan` mode. Windows will ask once to allow it through the firewall; choose *Private networks*.

## Daily podcast (free, offline voice)

```powershell
uv run radar podcast                 # today's episode -> digests/audio/YYYY-MM-DD.mp3
uv run radar podcast --days 3        # cover the last 3 days (e.g. Monday after a weekend)
uv run radar podcast --script-only   # just print what would be read
uv run radar daily                   # fetch + score + podcast in one go (for the scheduler)
```

The voice is [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), an open-weights model (Apache-2.0) that runs on your CPU. The model (about 350 MB) downloads once to `%LOCALAPPDATA%\ai-radar\models`. After that, nothing goes over the network and nothing costs money. Change the voice in `.env` with `RADAR_VOICE`: `af_heart` (default), `af_bella`, `am_michael`, `bf_emma`, `bm_george` or `bm_fable`. Each voice has its own calm pace, about 140 words a minute; `RADAR_VOICE_SPEED` (for example `1.0`) overrides it. Text is voiced sentence by sentence, with a short breath between sentences, a longer pause between paragraphs and a clear gap between stories, and every sentence is levelled to the same loudness so nothing gets lost under road noise. Text becomes sounds with [misaki](https://github.com/hexgrad/misaki), the converter Kokoro was trained with: a pronunciation dictionary plus grammar-aware choices ("read" past vs present, "$0.61" as sixty-one cents, "2025" as twenty twenty-five), with eSpeak filling in words it doesn't know. A short list of extra fixes (Qwen, model sizes like 27B, "10x", year ranges) is `PRONOUNCE` in `src/radar/podcast/script.py`; it applies only to the audio, and the transcript keeps the original spelling. The cloud site has a *Choose the voice* section with a sample of each (regenerate them with `uv run python scripts/make_voice_samples.py`).

**How long each story is.** For each top story the radar reads the whole article, so stories run as long as their articles (typically 3–15 minutes; a day is often about an hour). It stops at references, footnotes and author bios, and skips code blocks. Each story is its own track, so *next* skips one. A safety cap keeps a whole day under about 1 hour 50 minutes of audio (`RADAR_EPISODE_MAX_WORDS`, default 15000) so the cloud job always finishes: on a normal day nothing is cut; on an unusually heavy day only the longest articles are trimmed, all to the same length. To cap each story, set `RADAR_STORY_WORDS` (for example `800` is about 5 minutes); `0` or `radar podcast --short` gives headline + two sentences. Pages are fetched where the radar runs, never on your phone: about 10 a day, with the same User-Agent, robots.txt respected and one request per site every 2 seconds. Text is cached, so each page is read once. Paywalled, blocked or non-English pages, Google News links and arXiv fall back to the feed's own summary.

Each episode follows this order: intro, top stories (title plus a 1–2 sentence summary and how many sources covered it), model and pricing moves (new OpenRouter models, price changes, newly trending Hugging Face models), up to 3 papers, quick hits, and an outro. Every story is a chapter that links back to its source.

### Android Auto

Android Auto only shows media apps built for it; it can't show web pages. So in the car, use a podcast app:

1. On your phone, install **AntennaPod** (free and open source, from the Play Store or F-Droid). It supports Android Auto and downloads feeds from the phone itself, so it can reach your laptop on home Wi-Fi.
2. Keep `uv run radar serve --lan` running on the laptop (see Scheduling).
3. In AntennaPod, choose **Add podcast → Add podcast by URL** and enter `http://<laptop-ip>:8000/podcast/stories.xml`. The Listen page shows the exact address with a Copy button.
4. In that podcast's settings, turn **Auto download** off (stories stream; nothing is stored on the phone) and send new episodes to the **Queue**. In the Queue, choose **Sort → Date, newest first** and tick **Keep sorted**. Today's stories play 01→13, then older unplayed stories (yesterday's 01→13, and so on).
5. In AntennaPod settings, turn on **Prefer streaming**, allow **Mobile updates → Streaming**, turn on **Continuous playback** and **Smart mark as played**, and turn off **Keep skipped episodes**. Listened and skipped stories then leave the queue. Audio is about 32 kbps, roughly 15 MB of mobile data per hour.
6. In the car, open AntennaPod on the Android Auto screen and press play.

**The stories feed is built for the car screen.** Every story is its own short track, numbered in listening order and titled to fit a car display:

```
01 · Today's rundown
02 · Meet Skydive
03 · Preserving human understanding in the age of…
…
12 · Model & pricing moves
13 · Quick hits
```

- The Android Auto browse list becomes today's headlines, so a glance tells you what's coming.
- The steering-wheel **next** button skips to the next story.
- Each track carries the cover art and its title.
- The source link sits in each track's notes, so you can open it later from the phone.

`/podcast.xml` is the same briefing as a single file with chapters, if you prefer that.

Tips:
- Reserve the laptop's IP address in your router's settings so the feed address doesn't change.
- Podcast apps that fetch feeds on their own servers (Pocket Casts, Spotify, YouTube Music) can't reach a laptop on home Wi-Fi.

**Other ways to listen:** the MP3s are saved in `digests/audio/` inside OneDrive, so the OneDrive phone app can play them, but without the Android Auto screen. You can also use *Download MP3* on the Listen page.

## Run it in the cloud (no laptop needed)

`.github/workflows/daily.yml` runs overnight on GitHub's free servers, at about 00:47, 02:47, 04:47 and 06:17 IST. GitHub's scheduler can start runs hours late, so there are four chances; later runs refresh the episode with newer news, and after 07:30 IST a finished episode is never replaced, so tracks don't change mid-drive (*Run workflow* always rebuilds). Each run fetches and scores the news, voices the episode, and publishes the player and both podcast feeds to GitHub Pages over HTTPS. The phone downloads episodes from anywhere, not just home Wi-Fi.

One-time setup:

1. Push this folder to a GitHub repository. GitHub Pages is free for **public** repos. The repo then shows your `config/profile.yaml` (competitors, keywords). Your `.env`, database and audio are never committed.
2. In the repo, open **Settings → Pages** and set **Source: GitHub Actions**.
3. Open **Settings → Secrets and variables → Actions → Variables** and add `RADAR_CONTACT_EMAIL`. Optionally add `RADAR_VOICE` too.
4. Open **Actions → AI Radar daily → Run workflow** to make the first episode now.
5. In AntennaPod, subscribe to `https://<user>.github.io/<repo>/podcast/stories.xml`.

Between runs, the database and the last 7 days of audio are kept in the Actions cache. If that cache is ever dropped (after 7 days without a run), the radar simply starts fresh. The cloud site is read-only: starring, ratings and Refresh still work in the local app (`radar serve`). To change what the radar watches, edit `config/profile.yaml` and push. Then, to re-rank today's stories straight away, use **Actions → AI Radar daily → Run workflow** with *rescore_days* set to 3.

Build the same site locally with `uv run radar publish --base-url https://<user>.github.io/<repo>`. It's written to `site/`.

## Scheduling

**Windows (Task Scheduler)**. Fetch every 3 hours, score and digest Monday at 08:00:

Run this in PowerShell from the project folder:

```powershell
$dir = (Get-Location).Path
# Morning episode, ready before your drive (adjust the time):
schtasks /Create /TN "AI Radar daily"  /SC DAILY /ST 06:30 /TR "cmd /c cd /d `"$dir`" && uv run radar daily"
# Keep news fresh during the day:
schtasks /Create /TN "AI Radar fetch"  /SC HOURLY /MO 3 /TR "cmd /c cd /d `"$dir`" && uv run radar fetch && uv run radar score"
# Weekly written digest:
schtasks /Create /TN "AI Radar digest" /SC WEEKLY /D MON /ST 08:00 /TR "cmd /c cd /d `"$dir`" && uv run radar digest"
# Web app + podcast feed, started when you log in:
schtasks /Create /TN "AI Radar server" /SC ONLOGON /TR "cmd /c cd /d `"$dir`" && uv run radar serve --lan"
```

The laptop has to be on (not asleep) at 06:30. In *Power Options*, enable *wake timers*, or pick a time when it's usually on.

**Linux VM (cron)**:

```cron
0 */3 * * *  cd ~/ai-radar && ~/.local/bin/uv run radar fetch && ~/.local/bin/uv run radar score >> radar.log 2>&1
0 8 * * 1    cd ~/ai-radar && ~/.local/bin/uv run radar digest >> radar.log 2>&1
```

Use `0 8 * * *` for a daily digest, and set `digest.cadence: daily` in the profile.

## Adding a source

**An RSS or Atom feed (blog, newsletter, changelog, YouTube channel):** add one line to `config/sources.yaml`. No code needed.

```yaml
- { id: my_feed, type: rss, weight: 1.0, min_interval_min: 240, params: { url: "https://example.com/feed.xml", group: newsletter } }
```

- `group` is one of `lab_blog` (always reviewed, +15 boost), `newsletter`, `youtube`, or anything else.
- YouTube URLs look like `https://www.youtube.com/feeds/videos.xml?channel_id=UC...`.
- GitHub repos go in `profile.yaml` under `github_repos_to_watch`.

**A new kind of source:**

1. Add a class in `src/radar/sources/` that subclasses `Source` and implements `async fetch(ctx, since) -> FetchResult`. Make all requests with `ctx.get(...)`, which applies the rate limit, User-Agent, backoff and ETag cache.
2. Keep parsing in a pure `parse_*()` function and register the class in `sources/__init__.py`.
3. Record a fixture with `uv run python scripts/smoke_test_sources.py my_source --record`, trim it into `tests/fixtures/`, and add a parser test.
4. For a source that should be diffed, set `snapshot = True`, return `FetchResult(snapshot=...)`, and add a differ in `snapshots.py`.

Set `enabled: false` to turn any source off.

## How it works

| Step | What happens |
|---|---|
| `fetch` | Sources run concurrently, each with its own rate limiter, 429/5xx backoff, and ETag / `If-Modified-Since`. Items are upserted by `(source, id)` and then by canonical URL (with `utm_*`, `ref` and fragments stripped, and HF Papers mapped to arXiv), so re-runs never duplicate. Every source that reported an item is kept in `item_sources`. OpenRouter and HF trending are stored as snapshots and diffed into `events`. Each run is logged to `fetch_log`, and a failing source never breaks the run. |
| `score` | Near-duplicate titles are clustered (rapidfuzz, threshold 90). Rules come next: competitor, keyword and stack hits, engagement, source weight and number of sources. Items that pass go to `claude-haiku-5-5` in batches of 20, with output checked against a schema and one retry. At most 300 items per run, and items older than 10 days are never sent. |
| `digest` | Takes the top clusters for the period plus every snapshot event, makes one streamed call to `claude-sonnet-5-5` with refusal fallback on, and writes Markdown. The model cites `[I3]`-style refs, which are replaced by real source links. Unknown refs and uncited bullets are dropped, so every line traces back to a fetched URL. |

Token usage and estimated cost are printed on every run and stored in `llm_runs`. Prices are in `src/radar/llm_cost.py`.

## Sources status (smoke test, 2026-12-14)

- **Working (25):** HN Algolia, HN front page, arXiv, HF Daily Papers, HF trending, OpenRouter, Google News, OpenAI, DeepMind, Google AI, HF blog, MSR, NVIDIA, AWS ML, Meta Engineering (ML), Simon Willison, Latent Space, One Useful Thing, Import AI, Lenny's, Product Compass, YouTube (OpenAI, Anthropic, DeepMind), and GitHub releases.
- **Anthropic News:** no RSS (`/rss.xml`, `/news/rss.xml` and `/feed.xml` all return 404). Disabled until you pick an option.
- **Meta AI blog:** no RSS. `engineering.fb.com`'s ML category feed is enabled as an official stand-in.
- **smol.ai AINews:** the feed is valid but stale since 2026-09-09. AINews now publishes through Latent Space (already included). Disabled.

## Tests

```powershell
uv run pytest -q
```

Tests use recorded fixtures in `tests/fixtures/` and are blocked from the network.
