"""Local, free text-to-speech with Kokoro (open-weights, Apache-2.0) via kokoro-onnx.
Runs fully offline on CPU after a one-time ~350 MB model download."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import httpx
import numpy as np

MODEL_BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL_FILE = "kokoro-v1.0.onnx"
VOICES_FILE = "voices-v1.0.bin"

# Kokoro voice ids. Prefix: a=American, b=British; f=female, m=male.
VOICES = {
    "af_heart": "American, female (warmest; default)",
    "af_bella": "American, female",
    "am_michael": "American, male",
    "am_fenrir": "American, male",
    "bf_emma": "British, female",
    "bm_george": "British, male",
    "bm_fable": "British, male",
}


def ensure_models(models_dir: Path, user_agent: str, log: Callable[[str], None] = print) -> tuple[Path, Path]:
    models_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in (MODEL_FILE, VOICES_FILE):
        dest = models_dir / name
        if not dest.exists():
            log(f"downloading {name} (one-time) to {models_dir} …")
            tmp = dest.with_suffix(dest.suffix + ".part")
            with httpx.stream("GET", f"{MODEL_BASE}/{name}", follow_redirects=True, timeout=120,
                              headers={"User-Agent": user_agent}) as r:
                r.raise_for_status()
                with tmp.open("wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
            tmp.replace(dest)
        paths.append(dest)
    return paths[0], paths[1]


# Speed per voice so every voice lands near 140-145 words a minute: calm and easy to follow on the road.
VOICE_SPEED = {"af_heart": 0.85, "af_bella": 0.87, "bf_emma": 0.85, "am_michael": 0.94, "am_fenrir": 0.94,
               "bm_george": 0.96, "bm_fable": 0.94}


class Speaker:
    """Thin wrapper so the episode builder can be tested with a fake speaker."""

    def __init__(self, model: Path, voices: Path, voice: str = "af_heart", speed: float | None = None) -> None:
        from kokoro_onnx import Kokoro

        self.kokoro = Kokoro(str(model), str(voices))
        self.voice = voice
        self.speed = speed or VOICE_SPEED.get(voice, 0.9)
        self.sample_rate = 24000

    def say(self, text: str) -> np.ndarray:
        audio, sr = self.kokoro.create(text, voice=self.voice, speed=self.speed, lang="en-us")
        self.sample_rate = sr
        return audio.astype(np.float32)
