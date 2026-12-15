"""Render a short sample of each candidate voice into src/radar/web/static/voices/ (shown on the site).

    uv run python scripts/make_voice_samples.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from radar.config import load_settings  # noqa: E402
from radar.podcast import _limit, _write_mp3, speak  # noqa: E402
from radar.podcast.tts import Speaker, ensure_models  # noqa: E402

TEXT = ("Good morning. This is your AI Radar for Tuesday.\n"
        "First, from the OpenAI blog: Meet Skydive. Skydive lets ChatGPT see and operate your computer in real time. "
        "You give it typed or spoken instructions, and you can guide it while it works.\n"
        "OpenAI says it is over ten times faster than its earlier computer use, and it is rolling out to Pro users first.")
VOICES = ["af_heart", "af_bella", "bf_emma", "am_michael", "bm_george"]


def main() -> None:
    s = load_settings()
    model, voices = ensure_models(s.models_dir, s.user_agent)
    out = ROOT / "src" / "radar" / "web" / "static" / "voices"
    out.mkdir(parents=True, exist_ok=True)
    for v in VOICES:
        sp = Speaker(model, voices, voice=v, speed=s.tts_speed)
        audio = _limit(speak(TEXT, sp))
        _write_mp3(out / f"{v}.mp3", audio, sp.sample_rate, title=f"AI Radar voice: {v}", album="AI Radar",
                   year="2026", chapters=[], total_ms=int(len(audio) / sp.sample_rate * 1000))
        words = len(TEXT.split())
        secs = len(audio) / sp.sample_rate
        print(f"{v:<11} {secs:5.1f}s  {words / secs * 60:5.0f} wpm (incl. pauses)")


if __name__ == "__main__":
    main()
