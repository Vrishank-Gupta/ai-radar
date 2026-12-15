"""Turn the day's radar into a spoken script (free: template-based, no LLM).

The script is a list of segments. Each segment carries the text to speak and, for stories,
the source URL so the episode's chapter list links back to provenance."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from radar.articles import article_text, skip_reason
from radar.config import Profile
from radar.digest.select import Cluster, Event, select

SOURCE_NAMES = {
    "hn_algolia": "Hacker News", "hn_top": "the Hacker News front page", "arxiv": "arXiv",
    "hf_daily_papers": "Hugging Face Papers", "google_news": "Google News", "openai_news": "the OpenAI blog",
    "deepmind_blog": "the DeepMind blog", "google_ai_blog": "the Google AI blog", "hf_blog": "the Hugging Face blog",
    "msr_blog": "Microsoft Research", "nvidia_blog": "the NVIDIA blog", "aws_ml_blog": "the AWS machine learning blog",
    "meta_engineering_ml": "Meta Engineering", "simon_willison": "Simon Willison", "latent_space": "Latent Space",
    "one_useful_thing": "One Useful Thing", "import_ai": "Import AI", "lennys": "Lenny's Newsletter",
    "product_compass": "The Product Compass", "github_releases": "GitHub releases",
    "yt_openai": "OpenAI's YouTube channel", "yt_anthropic": "Anthropic's YouTube channel",
    "yt_google_deepmind": "Google DeepMind's YouTube channel",
    "interconnects": "Interconnects", "ahead_of_ai": "Ahead of AI", "lilian_weng": "Lilian Weng's blog",
    "eugene_yan": "Eugene Yan", "hamel_husain": "Hamel Husain", "pragmatic_engineer": "The Pragmatic Engineer",
    "bens_bites": "Ben's Bites", "langchain_blog": "the LangChain blog", "google_dev_blog": "the Google Developers blog",
    "intercom_blog": "the Intercom blog", "the_decoder": "The Decoder", "techcrunch_ai": "TechCrunch",
}

ORDINALS = ["First", "Next", "Third", "Fourth", "Fifth", "Sixth", "Seventh", "Eighth", "Ninth", "Tenth",
            "Eleventh", "Twelfth", "Thirteenth", "Fourteenth", "Fifteenth"]

# Transcript-level fixes: symbols read as words. (Acronyms and names are handled in for_voice,
# so the transcript keeps "API" and "ChatGPT" as written.)
SAY = [
    (r"\bVLMs?\b", "vision language models"),
    (r"\s&\s", " and "), (r"\bvs\.?\s", "versus "), (r"\be\.g\.", "for example"), (r"\bi\.e\.", "that is"),
    (r"\$(\d+(?:\.\d+)?)\s?[Bb]\b", r"\1 billion dollars"),
    (r"\$(\d+(?:\.\d+)?)\s?[Mm]\b", r"\1 million dollars"), (r"\$(\d+(?:\.\d+)?)", r"\1 dollars"),
    (r"(\d)%", r"\1 percent"), (r"\bv(\d)", r"version \1"), (r"~\s?", "about "),
    (r"\b([A-Za-z][\w.-]*)/([A-Za-z][\w.-]*)",                # owner/repo -> repo (not "input/output")
     lambda m: m.group(2).replace("-", " ") if re.search(r"[-_.\d]", m.group(0)) else m.group(0).replace("/", " or ")),
    (r"\(\s*\)", ""), (r"^At a glance\s+", ""),
]
_URL = re.compile(r"https?://\S+")
_MD = re.compile(r"[*_`#>\[\]|]")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])")

# Acronyms said as words, and capitalised ordinary words: never spelled out letter by letter.
SAID_AS_WORDS = {"NASA", "NATO", "JSON", "CUDA", "GIF", "JPEG", "PNG", "LIDAR", "SIM", "OK", "ASCII", "WASM", "YAML",
                 "TOML", "SWOT", "OKR", "OKRS", "KPI", "KPIS", "NEW", "THE", "AND", "FOR", "NOT", "YOU", "ALL", "NOW",
                 "WHY", "HOW", "WHAT", "ARE", "CAN", "BUT", "OUR", "ITS", "WAS", "HAS", "GET", "TOP", "BIG", "ONE",
                 "TWO", "OUT", "OFF", "USE", "NOTE", "TLDR", "FAQ", "MOE",
                 "POSIX", "SOTA", "REST", "CRUD", "RAM", "ROM", "LAN", "WAN", "NIST", "DARPA", "UNIX", "LINUX",
                 "OPEC", "FIFA", "ASAP", "SAML", "NAND", "DRAM", "CAPTCHA", "COVID", "UNESCO", "IKEA"}
_CAMEL_ACRONYM = re.compile(r"(?<=[a-z])(?=[A-Z]{2,}(?:s|\d|\b))")        # ChatGPT -> Chat GPT
_ACRONYM = re.compile(r"\b([A-Z]{2,6})(s?)(?=\b|\d)")                    # GPT, LLMs, INT4
# Letter names as the voice should say them inside a spelled-out acronym ("A" alone reads as "uh").
_LETTER = {"A": "eh"}

# How the voice should say names it otherwise gets wrong (checked against the phonemizer).
PRONOUNCE = [
    (r"\bQwen", "Kwen"), (r"\barXiv\b", "archive"), (r"\bGGUF\b", "G G U F"), (r"\bMoE\b", "M O E"),
    (r"\bLoRA\b", "Laura"), (r"\bQLoRA\b", "Q Laura"), (r"\bDALL[·-]?E\b", "Dolly"), (r"\bpgvector\b", "P G vector"),
    (r"\bPostgres\b", "Postgress"), (r"\bPostgreSQL\b", "Postgress Q L"), (r"\bSaaS\b", "sass"), (r"\bOAuth\b", "oh auth"),
    (r"\bRAG\b", "rag"), (r"\bNVIDIA\b", "Nvidia"), (r"\bMATH\b", "Math"), (r"\bkubectl\b", "kube control"), (r"\bnginx\b", "engine x"),
    (r"\bGUI\b", "gooey"), (r"\bSQLite\b", "S Q Lite"), (r"\bLaTeX\b", "lay tech"), (r"\bYC\s?([WS])(\d\d)\b", r"Y C \1\2"),
    (r"\b(\d+(?:\.\d+)?)B\b", r"\1 billion"),                 # 27B (parameters) -> 27 billion
    (r"\b((?:19|20)\d\d)\s?[–-]\s?((?:19|20)?\d\d)\b", r"\1 to \2"),  # 2025-2026 -> "2025 to 2026"
    (r"(?<=\d)\s?–\s?(?=\d)", " to "),                            # en dash between numbers: 0.04–0.39
    (r"(?<=[A-Za-z0-9.])-(?=\d)", " "),                            # GPT-6, MATH-500: no "dash"
    (r"(?<=\d)-(?=[A-Za-z])", " "),                                # 3.5-turbo
]


def _spell(m: re.Match[str]) -> str:
    word, plural = m.group(1), m.group(2)
    if word in SAID_AS_WORDS:
        return m.group(0)
    letters = " ".join(_LETTER.get(ch, ch) for ch in word)
    trailing_digit = m.end() < len(m.string) and m.string[m.end()].isdigit()
    return letters + ("'s" if plural else "") + (" " if trailing_digit else "")   # "G P U's", not "G P us"


def for_voice(text: str) -> str:
    """The transcript's text as the voice should read it. Applied only on the way to the voice,
    so the transcript on the site keeps "ChatGPT" and "Qwen" as written."""
    t = text.replace("\u2010", "-").replace("\u2011", "-")      # typographic hyphens (GPT‑6)
    t = re.sub(r"(?<=\d)\s?[x×](?=\W|$)", " times", t)           # 10x, 5× -> "10 times"
    t = re.sub(r"(?<![\w.])/|/(?![\w])", " ", t)                  # stray slashes ("/search", "skills/")
    t = re.sub(r"[{}<>\[\]]", " ", t)                             # code leftovers
    for pat, rep in PRONOUNCE:
        t = re.sub(pat, rep, t)
    # The voice runs an acronym into the next word ("ChatGPT see" -> "GPTsee"): split it off and
    # spell it out, letter by letter, so every letter gets its own beat.
    t = _CAMEL_ACRONYM.sub(" ", t)
    t = _ACRONYM.sub(_spell, t)
    return re.sub(r"[ \t]+", " ", t).strip()


def speakable(text: str | None) -> str:
    if not text:
        return ""
    t = _URL.sub("", text)
    t = _EMOJI.sub("", _MD.sub("", t))
    t = re.sub(r"^(Show|Ask|Launch|Tell) HN\s*:\s*", "", t, flags=re.I)
    for pat, rep in SAY:
        t = re.sub(pat, rep, t)
    t = re.sub(r"\s+[—–-]{1,2}\s+", "; ", t)     # spaced dashes: a real pause, not a run-on
    t = re.sub(r"\s+", " ", t)
    return re.sub(r"\s+([,.;:!?])", r"\1", t).strip()


def first_sentences(text: str | None, n: int = 2, max_chars: int = 320) -> str:
    t = speakable(text)
    if not t:
        return ""
    out = ""
    for s in _SENT.split(t)[:n]:
        if out and len(out) + len(s) > max_chars:
            break
        out = f"{out} {s}".strip()
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0] + "."
    return out if out.endswith((".", "!", "?")) else out + "."


def end_with_period(s: str) -> str:
    s = s.strip()
    return s if not s or s.endswith((".", "!", "?")) else s + "."


def model_name(name: str) -> str:
    """OpenRouter names look like 'DeepSeek: DeepSeek V4 Pro'; say just the model."""
    return name.split(": ", 1)[1] if ": " in name else name


def source_name(source_id: str) -> str:
    return SOURCE_NAMES.get(source_id, source_id.replace("_", " "))


@dataclass
class Segment:
    kind: str                  # intro | heading | story | event | paper | quick | outro
    text: str
    title: str = ""
    url: str | None = None
    item_id: int | None = None


@dataclass
class Script:
    date: str
    title: str
    segments: list[Segment] = field(default_factory=list)

    @property
    def transcript(self) -> str:
        return "\n\n".join(s.text for s in self.segments)

    def to_dict(self) -> dict:
        return {"date": self.date, "title": self.title, "segments": [asdict(s) for s in self.segments]}


def _greeting(local: datetime) -> str:
    h = local.hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def lead_words(text: str | None, words: int | None) -> str:
    """The text as speech, cut at the first sentence end after `words` words (None = all of it).
    Paragraph breaks are kept (as newlines): the voice pauses longer there."""
    paras: list[str] = []
    n = 0
    for para in (text or "").split("\n"):
        out: list[str] = []
        for sent in _SENT.split(speakable(para)):
            if not sent or sent.count(" · ") >= 2:   # nav strips like 'Upgrading · What's new · Install'
                continue
            out.append(sent)
            n += len(sent.split())
            if words is not None and n >= words:
                break
        if out:
            paras.append(" ".join(out))
        if words is not None and n >= words:
            break
    body = "\n".join(paras).strip()
    return body if not body or body.endswith((".", "!", "?")) else body + "."


def _source_text(conn: sqlite3.Connection, c: Cluster) -> str | None:
    text = article_text(conn, c.item_id)
    if not text:
        row = conn.execute("SELECT COALESCE(content_excerpt, summary_raw) FROM items WHERE id=?",
                           (c.item_id,)).fetchone()
        text = row[0] if row else None
    return text


def fair_cap(lengths: list[int], budget: int) -> int | None:
    """Largest per-story cap that keeps the total within budget (None if everything fits).
    Short stories stay whole; only the longest ones are trimmed, all to the same length."""
    if sum(lengths) <= budget:
        return None
    lo, hi = 0, max(lengths)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sum(min(n, mid) for n in lengths) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return max(lo, 150)


def story_body(conn: sqlite3.Connection | None, c: Cluster, words: int | None) -> str:
    """What gets read for a story: the article (in full by default) if we have it, else all the feed text."""
    short = first_sentences(c.excerpt)
    if words == 0 or conn is None:
        return short
    text = _source_text(conn, c)
    body = lead_words(text, words)
    title = speakable(c.title).lower()
    if body.lower().startswith(title[:40]):       # the page repeats its own headline
        body = body[len(speakable(c.title)):].lstrip(" .:-")
    return body if len(body) > len(short) else short


def article_url(c: Cluster) -> str | None:
    """Best page to read for a story: the first of its links that is an actual article."""
    for url in [c.url, *(l.url for l in c.sources)]:
        if url and not skip_reason(url):
            return url
    return None


def _story(i: int, c: Cluster, body: str = "") -> Segment:
    srcs = list(dict.fromkeys(l.source for l in c.sources))
    lead = ORDINALS[i] if i < len(ORDINALS) else "Next"
    parts = [f"{lead}, from {source_name(srcs[0])}: {end_with_period(speakable(c.title))}"]
    summary = body or first_sentences(c.excerpt)
    if summary and summary.lower()[:40] != speakable(c.title).lower()[:40]:
        parts.append(summary)
    if c.reason and not c.reason.startswith("Rules:"):  # LLM-written reasons only; rule reasons aren't prose
        parts.append(f"Why it matters to you: {end_with_period(speakable(c.reason))}")
    if len(srcs) > 1:
        parts.append(f"This was covered by {len(srcs)} sources.")
    return Segment("story", "\n".join(parts), title=c.title, url=c.url, item_id=c.item_id)


def _price_phrase(per_m: float | None) -> str:
    if per_m is None:
        return ""
    if per_m == 0:
        return "free"
    return f"{per_m:.2f} dollars".replace(".00 dollars", " dollars") + " per million input tokens"


def _events_segments(events: list[Event]) -> list[Segment]:
    if not events:
        return []
    new = [e for e in events if e.kind == "new_model"]
    prices = [e for e in events if e.kind == "price_change"]
    trending = [e for e in events if e.kind == "entered_trending"]
    removed = [e for e in events if e.kind == "removed_model"]
    segs = [Segment("heading", "Now, model and pricing moves.")]
    if new:
        names = []
        for e in new[:6]:
            n = speakable(model_name(e.data.get("name") or e.key))
            p = _price_phrase(e.data.get("prompt_per_m"))
            names.append(f"{n}{', at ' + p if p else ''}")
        more = f", and {len(new) - 6} more" if len(new) > 6 else ""
        segs.append(Segment("event", f"{len(new)} new model{'s' if len(new) > 1 else ''} appeared on OpenRouter: "
                            + "; ".join(names) + more + ".", title="New models on OpenRouter",
                            url="https://openrouter.ai/models"))
    for e in prices[:4]:
        changes = []
        for k in ("prompt", "completion"):
            v = e.data.get(k)
            if isinstance(v, dict) and v.get("old_per_m") is not None and v.get("new_per_m") is not None:
                direction = "dropped" if v["new_per_m"] < v["old_per_m"] else "rose"
                label = "input" if k == "prompt" else "output"
                changes.append(f"{label} price {direction} from {v['old_per_m']:.2f} to {v['new_per_m']:.2f} dollars per million tokens")
        if changes:
            segs.append(Segment("event", f"{speakable(model_name(e.data.get('name') or e.key))}: " + ", and ".join(changes) + ".",
                                title=f"Price change: {e.data.get('name') or e.key}", url=e.url))
    if trending:
        names = [speakable(e.key.split("/")[-1].replace("-", " ")) for e in trending[:5]]
        segs.append(Segment("event", "Newly trending on Hugging Face: " + "; ".join(names) + ".",
                            title="New on Hugging Face trending", url="https://huggingface.co/models?sort=trending"))
    if removed:
        segs.append(Segment("event", f"And {len(removed)} model{'s were' if len(removed) > 1 else ' was'} removed from OpenRouter.",
                            title="Removed from OpenRouter", url="https://openrouter.ai/models"))
    return segs if len(segs) > 1 else []


def top_stories(conn: sqlite3.Connection, profile: Profile, *, days: float = 1, max_stories: int = 10,
                now: datetime | None = None) -> list[Cluster]:
    d = select(conn, profile, now=now, max_items=60, extra_items=0, days=days)
    return [c for c in d.clusters if c.category != "research"][:max_stories]


def build_script(conn: sqlite3.Connection, profile: Profile, *, days: float = 1, max_stories: int = 10,
                 now: datetime | None = None, story_words: int | None = 0,
                 episode_words: int | None = None) -> Script:
    d = select(conn, profile, now=now, max_items=60, extra_items=0, days=days)
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo(profile.digest.timezone))
    stories = [c for c in d.clusters if c.category != "research"][:max_stories]
    papers = [c for c in d.clusters if c.category == "research"][:3]
    quick = [c for c in d.clusters if c.category != "research"][max_stories:max_stories + 6]
    day = local.strftime("%A, %B ") + str(local.day)
    title = f"AI Radar · {local:%a} {local.day} {local:%b}"  # short: fits a car display
    s = Script(date=local.date().isoformat(), title=title)

    if not (stories or papers or d.events):
        s.segments.append(Segment("intro", f"{_greeting(local)}. This is your AI Radar for {day}. "
                                  "There's nothing new above your relevance bar today. Drive safe."))
        return s

    counts = [f"{len(stories)} stor{'ies' if len(stories) != 1 else 'y'}"]
    if d.events:
        counts.append(f"{len(d.events)} model and pricing change{'s' if len(d.events) != 1 else ''}")
    if papers:
        counts.append(f"{len(papers)} research paper{'s' if len(papers) != 1 else ''}")
    window = "the last day" if days <= 1 else f"the last {int(days)} days"
    s.segments.append(Segment("intro", f"{_greeting(local)}. This is your AI Radar for {day}, covering {window}. "
                              f"Today: {', '.join(counts[:-1]) + ' and ' + counts[-1] if len(counts) > 1 else counts[0]}."))
    if stories:
        s.segments.append(Segment("heading", "Let's start with the top stories."))
        words: int | None = story_words
        if story_words != 0 and episode_words:
            # Keep the episode short enough to voice before the cloud job's time limit.
            lengths = [len(lead_words(_source_text(conn, c), story_words).split()) for c in stories]
            cap = fair_cap(lengths, episode_words)
            if cap is not None:
                words = cap if story_words is None else min(story_words, cap)
        s.segments += [_story(i, c, story_body(conn, c, words)) for i, c in enumerate(stories)]
    s.segments += _events_segments(d.events)
    if papers:
        s.segments.append(Segment("heading", "From the research side."))
        for c in papers:
            s.segments.append(Segment("paper", f"{end_with_period(speakable(c.title))} {first_sentences(c.excerpt, 2, 260)}",
                                      title=c.title, url=c.url, item_id=c.item_id))
    if quick:
        s.segments.append(Segment("heading", "A few quick hits."))
        for c in quick:
            s.segments.append(Segment("quick", end_with_period(speakable(c.title)), title=c.title, url=c.url,
                                      item_id=c.item_id))
    s.segments.append(Segment("outro", "That's your radar. Every story has a link in the app if you want to dig in later. "
                              "Drive safe, and talk tomorrow."))
    return s
