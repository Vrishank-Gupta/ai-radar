"""Configuration: YAML files validated with Pydantic, plus environment settings."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"

load_dotenv(PROJECT_ROOT / ".env")

_PLACEHOLDER = re.compile(r"^\s*<.*>\s*$")


def _drop_placeholders(values: list[str]) -> list[str]:
    return [v for v in values if v and not _PLACEHOLDER.match(v)]


class SourceConfig(BaseModel):
    id: str
    type: str
    enabled: bool = True
    weight: float = Field(1.0, ge=0.0, le=2.0)
    min_interval_min: int = 60
    rate_per_sec: float = 1.0
    params: dict[str, Any] = Field(default_factory=dict)


class SourcesFile(BaseModel):
    sources: list[SourceConfig]

    @field_validator("sources")
    @classmethod
    def unique_ids(cls, v: list[SourceConfig]) -> list[SourceConfig]:
        ids = [s.id for s in v]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate source ids: {sorted(dupes)}")
        return v


class Keywords(BaseModel):
    high: list[str] = Field(default_factory=list)
    medium: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)

    @field_validator("high", "medium", "exclude")
    @classmethod
    def strip(cls, v: list[str]) -> list[str]:
        return _drop_placeholders(v)


class DigestConfig(BaseModel):
    cadence: Literal["daily", "weekly"] = "weekly"
    max_items: int = 15
    timezone: str = "Asia/Kolkata"


class Profile(BaseModel):
    role: str = "Product manager"
    product_area: str = ""
    users: str = ""
    competitors: list[str] = Field(default_factory=list)
    companies_to_watch: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    github_repos_to_watch: list[str] = Field(default_factory=list)
    keywords: Keywords = Field(default_factory=Keywords)
    digest: DigestConfig = Field(default_factory=DigestConfig)

    @field_validator("competitors", "companies_to_watch", "tech_stack", "github_repos_to_watch")
    @classmethod
    def strip(cls, v: list[str]) -> list[str]:
        return _drop_placeholders(v)

    @field_validator("product_area", "users")
    @classmethod
    def strip_str(cls, v: str) -> str:
        return "" if _PLACEHOLDER.match(v or "") else v


class Settings(BaseModel):
    contact_email: str
    db_path: Path
    digests_dir: Path
    score_model: str
    digest_model: str
    anthropic_enabled: bool
    models_dir: Path = Path(".")
    tts_voice: str = "af_heart"
    tts_speed: float | None = None  # None = the voice's own calm pace (~140 wpm, see podcast/tts.py VOICE_SPEED)
    story_words: int | None = None  # None = read each article in full; N = first N words; 0 = headline + 2 sentences
    episode_words: int = 15_000     # whole-episode cap (~1 h 50 min audio, ~45 min to voice in the cloud): only outliers get trimmed

    @property
    def user_agent(self) -> str:
        return f"AI-Radar/0.1 (personal use; {self.contact_email})"


def load_sources(path: Path | None = None) -> list[SourceConfig]:
    data = yaml.safe_load((path or CONFIG_DIR / "sources.yaml").read_text(encoding="utf-8"))
    return SourcesFile.model_validate(data).sources


def load_profile(path: Path | None = None) -> Profile:
    data = yaml.safe_load((path or CONFIG_DIR / "profile.yaml").read_text(encoding="utf-8")) or {}
    return Profile.model_validate(data)


def _local_data_dir() -> Path:
    # Outside OneDrive on purpose: a synced live SQLite file can be locked or corrupted.
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "ai-radar"


def _default_db_path() -> Path:
    return _local_data_dir() / "radar.db"


def _story_words(value: str) -> int | None:
    value = value.strip().lower()
    return None if value in ("", "full", "all") else int(value)


def load_settings() -> Settings:
    db = os.environ.get("RADAR_DB_PATH")
    digests = os.environ.get("RADAR_DIGESTS_DIR")
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return Settings(
        contact_email=os.environ.get("RADAR_CONTACT_EMAIL", "set-RADAR_CONTACT_EMAIL@example.com"),
        db_path=Path(db) if db else _default_db_path(),
        digests_dir=Path(digests) if digests else PROJECT_ROOT / "digests",
        score_model=os.environ.get("RADAR_SCORE_MODEL", "claude-haiku-5-5"),
        digest_model=os.environ.get("RADAR_DIGEST_MODEL", "claude-sonnet-5-5"),
        anthropic_enabled=has_key and os.environ.get("RADAR_LLM", "on").lower() != "off",
        models_dir=Path(os.environ.get("RADAR_MODELS_DIR") or _local_data_dir() / "models"),
        tts_voice=os.environ.get("RADAR_VOICE", "af_heart"),
        tts_speed=(float(os.environ["RADAR_VOICE_SPEED"]) if os.environ.get("RADAR_VOICE_SPEED") else None),
        story_words=_story_words(os.environ.get("RADAR_STORY_WORDS", "full")),
        episode_words=int(os.environ.get("RADAR_EPISODE_MAX_WORDS", "15000")),
    )
