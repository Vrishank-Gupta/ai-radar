"""Source registry: maps `type:` in sources.yaml to a class."""

from __future__ import annotations

from radar.config import Profile, SourceConfig
from radar.sources.base import Source
from radar.sources.catalogs import HFTrending, OpenRouter
from radar.sources.feeds import RSS, GitHubReleases, GoogleNews
from radar.sources.hn import HNAlgolia, HNTop
from radar.sources.papers import Arxiv, HFPapers

REGISTRY: dict[str, type[Source]] = {
    cls.type_name: cls
    for cls in (HNAlgolia, HNTop, Arxiv, HFPapers, HFTrending, OpenRouter, RSS, GoogleNews, GitHubReleases)
}


def build_source(cfg: SourceConfig, profile: Profile) -> Source:
    try:
        cls = REGISTRY[cfg.type]
    except KeyError:
        raise ValueError(f"source {cfg.id!r}: unknown type {cfg.type!r} (known: {sorted(REGISTRY)})") from None
    return cls(cfg, profile)
