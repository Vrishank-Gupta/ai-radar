"""`radar podcast`: build the spoken script, synthesize it locally, write an MP3 + chapter metadata."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

import numpy as np

from radar.config import Profile, Settings
from radar.podcast.script import Script, build_script, for_voice

PAUSE_AFTER = {"intro": 1.0, "heading": 0.8, "story": 1.6, "event": 0.7, "paper": 1.2, "quick": 0.6, "outro": 0.5}
SENTENCE_GAP = 0.32      # a breath between sentences
PARAGRAPH_GAP = 0.75     # a beat between paragraphs
TARGET_RMS = 0.1         # about -20 dBFS: every sentence lands at the same loudness
_SENTENCES = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(])")
_CLAUSES = re.compile(r"(?<=[:;])\s+")
CLAUSE_GAP = 0.2         # the beat after a colon or semicolon ("from the OpenAI blog: Meet Skydive")


class SpeakerLike(Protocol):
    sample_rate: int

    def say(self, text: str) -> np.ndarray: ...


@dataclass
class Episode:
    date: str
    title: str
    mp3: Path
    meta: Path
    duration_s: float


def audio_dir(settings: Settings) -> Path:
    return settings.digests_dir / "audio"


def list_episodes(settings: Settings) -> list[dict]:
    out = []
    d = audio_dir(settings)
    if not d.exists():
        return out
    for meta in sorted(d.glob("*.json"), reverse=True):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        mp3 = meta.with_suffix(".mp3")
        if mp3.exists():
            data["file"] = mp3.name
            data["bytes"] = mp3.stat().st_size
            out.append(data)
    return out


CAR_TITLE_MAX = 60  # Android Auto list rows truncate around here


def car_title(title: str, limit: int = CAR_TITLE_MAX) -> str:
    title = " ".join(title.split())
    return title if len(title) <= limit else title[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def _chapter_title(seg, in_events: bool) -> str | None:  # noqa: ANN001
    """Car-screen chapter plan: every chapter is one thing a driver might want to skip to."""
    if seg.kind == "intro":
        return "Today's rundown"
    if seg.kind in ("story", "paper"):
        return seg.title
    if seg.kind == "event":
        return None if in_events else "Model & pricing moves"
    if seg.kind == "heading" and "quick hits" in seg.text.lower():
        return "Quick hits"
    return None  # other headings attach to the next chapter; outro attaches to the last


def _trim(audio: np.ndarray, sr: int, keep_s: float = 0.04, floor: float = 0.004) -> np.ndarray:
    """Cut the model's own leading/trailing silence so our gaps set the rhythm."""
    idx = np.flatnonzero(np.abs(audio) > floor)
    if not len(idx):
        return audio[:0]
    keep = int(sr * keep_s)
    return audio[max(0, idx[0] - keep): idx[-1] + keep]


def _level(audio: np.ndarray, sr: int) -> np.ndarray:
    """Even loudness: bring each sentence to the same RMS (within limits), with short fades
    so joins never click. Road noise masks quiet passages; this keeps every word audible."""
    if not len(audio):
        return audio
    rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) or 1.0
    out = audio * float(np.clip(TARGET_RMS / rms, 0.5, 2.5))
    fade = min(int(sr * 0.008), len(out) // 2)
    if fade:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
    return out.astype(np.float32)


def _limit(audio: np.ndarray, ceiling: float = 0.89) -> np.ndarray:
    """Gentle peak limiter: below the knee nothing changes; above it, peaks are rounded off."""
    knee = ceiling * 0.8
    a = np.abs(audio)
    over = a > knee
    out = audio.copy()
    out[over] = np.sign(audio[over]) * (knee + (ceiling - knee) * np.tanh((a[over] - knee) / (ceiling - knee)))
    return out.astype(np.float32)


def speak(text: str, speaker: SpeakerLike) -> np.ndarray:
    """One segment: sentence by sentence (clearer prosody than one long block), with a breath
    between sentences and a longer beat between paragraphs."""
    out: list[np.ndarray] = []
    sr = speaker.sample_rate
    for p, para in enumerate(x for x in text.split("\n") if x.strip()):
        if p:
            out.append(np.zeros(int(sr * (PARAGRAPH_GAP - SENTENCE_GAP)), dtype=np.float32))
        for sent in _SENTENCES.split(para.strip()):
            if not sent.strip():
                continue
            clauses = [c for c in _CLAUSES.split(sent.strip()) if c.strip()]
            for k, clause in enumerate(clauses):
                audio = speaker.say(for_voice(clause))
                sr = speaker.sample_rate
                gap = SENTENCE_GAP if k == len(clauses) - 1 else CLAUSE_GAP
                out += [_level(_trim(audio, sr), sr), np.zeros(int(sr * gap), dtype=np.float32)]
    if out:
        out.pop()   # the segment's own pause follows
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


def synthesize(script: Script, speaker: SpeakerLike, log: Callable[[str], None] = print) -> tuple[np.ndarray, int, list[dict]]:
    chunks: list[np.ndarray] = []
    chapters: list[dict] = []
    samples = 0
    sr = speaker.sample_rate
    pending_heading: int | None = None  # a section heading belongs to the chapter that follows it
    in_events = False
    n = len(script.segments)
    for i, seg in enumerate(script.segments, 1):
        audio = speak(seg.text, speaker)
        sr = speaker.sample_rate
        title = _chapter_title(seg, in_events)
        in_events = seg.kind == "event"
        if seg.kind == "heading" and title is None:
            pending_heading = samples
        if title:
            start = pending_heading if pending_heading is not None else samples
            pending_heading = None
            chapters.append({"start_sample": start, "title": title, "url": seg.url,
                             "item_id": seg.item_id, "kind": seg.kind})
        pause = np.zeros(int(sr * PAUSE_AFTER.get(seg.kind, 0.5)), dtype=np.float32)
        chunks += [audio, pause]
        samples += len(audio) + len(pause)
        log(f"  [{i}/{n}] {seg.kind:<7} {samples / sr:6.1f}s  {seg.text[:70].replace(chr(10), " ")}")
    full = np.concatenate(chunks) if chunks else np.zeros(1, dtype=np.float32)
    full = _limit(full)   # sentences are already level; just round off any stray peaks
    for i, ch in enumerate(chapters):
        ch["end_sample"] = chapters[i + 1]["start_sample"] if i + 1 < len(chapters) else len(full)
        ch["start_s"] = round(ch["start_sample"] / sr, 2)
    return full, sr, chapters


def _write_mp3(path: Path, audio: np.ndarray, sr: int, *, cover: Path | None = None, **tags) -> None:  # noqa: ANN003
    """Write MP3 + ID3 via a temp file and rename, so OneDrive never syncs a half-written file.
    About 32 kbps VBR: plenty for one voice at 24 kHz, and light to stream on mobile data."""
    import soundfile as sf

    from radar.podcast.id3 import tag_file

    tmp = path.with_name(f".{path.name}.tmp")
    sf.write(str(tmp), audio, sr, format="MP3", bitrate_mode="VARIABLE", compression_level=0.8)
    cover = cover or COVER
    cover = cover.read_bytes() if cover.exists() else None
    tag_file(tmp, cover_png=cover, artist="AI Radar", **tags)
    tmp.replace(path)


COVER = Path(__file__).resolve().parents[1] / "web" / "static" / "cover-1400.png"
SMALL_COVER = COVER.with_name("icon-512.png")   # per-story clips: the app shows the feed art anyway


def make_episode(conn: sqlite3.Connection, settings: Settings, profile: Profile, *, days: float = 1,
                 max_stories: int = 10, speaker: SpeakerLike | None = None,
                 log: Callable[[str], None] = print) -> Episode:
    script = build_script(conn, profile, days=days, max_stories=max_stories, story_words=settings.story_words,
                          episode_words=settings.episode_words)
    log(f"script: {len(script.segments)} segments, ~{len(script.transcript.split())} words")
    if speaker is None:
        from radar.podcast.tts import Speaker, ensure_models

        model, voices = ensure_models(settings.models_dir, settings.user_agent, log)
        speaker = Speaker(model, voices, settings.tts_voice, settings.tts_speed)

    started = time.monotonic()
    audio, sr, chapters = synthesize(script, speaker, log)
    duration = len(audio) / sr
    year = script.date[:4]

    out_dir = audio_dir(settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    mp3 = out_dir / f"{script.date}.mp3"
    meta = out_dir / f"{script.date}.json"
    public = [{k: v for k, v in ch.items() if not k.endswith("_sample")} for ch in chapters]
    _write_mp3(mp3, audio, sr, title=script.title, album="AI Radar", year=year,
               chapters=public, total_ms=int(duration * 1000))

    # One short track per chapter: on Android Auto the browse list becomes the news list,
    # and the steering-wheel "next" button skips to the next story.
    clip_dir = out_dir / "clips" / script.date
    clip_dir.mkdir(parents=True, exist_ok=True)
    for old in clip_dir.glob("*.mp3"):
        old.unlink()
    clips = []
    for n, ch in enumerate(chapters, 1):
        piece = audio[ch["start_sample"]:ch["end_sample"]]
        name = f"{n:02d}.mp3"
        title = f"{n:02d} · {car_title(ch['title'])}"
        _write_mp3(clip_dir / name, piece, sr, cover=SMALL_COVER, title=title, album=script.title, year=year,
                   chapters=[], total_ms=int(len(piece) / sr * 1000))
        clips.append({"n": n, "title": title, "full_title": ch["title"], "file": f"clips/{script.date}/{name}",
                      "duration_s": round(len(piece) / sr, 1), "url": ch.get("url"),
                      "bytes": (clip_dir / name).stat().st_size})

    meta.write_text(json.dumps({
        "date": script.date, "title": script.title, "duration_s": round(duration, 1),
        "voice": getattr(speaker, "voice", None), "chapters": public, "clips": clips,
        "transcript": script.transcript,
    }, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"wrote {mp3} + {len(clips)} story tracks ({duration / 60:.1f} min audio, "
        f"synthesized in {time.monotonic() - started:.0f}s)")
    return Episode(script.date, script.title, mp3, meta, duration)
