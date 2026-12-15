"""Snapshot sources that get diffed: HF trending models (#5) and OpenRouter catalogue (#6)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from radar.models import FetchResult
from radar.sources.base import Source, SourceContext

HF_MODELS = "https://huggingface.co/api/models"
OPENROUTER = "https://openrouter.ai/api/v1/models"


def parse_hf_trending(payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Snapshot = ordered list of trending models with their rank."""
    out = []
    for rank, m in enumerate(payload, start=1):
        mid = m.get("id") or m.get("modelId")
        if not mid:
            continue
        out.append({
            "id": mid,
            "rank": rank,
            "likes": m.get("likes", 0),
            "downloads": m.get("downloads", 0),
            "trending_score": m.get("trendingScore"),
            "pipeline_tag": m.get("pipeline_tag"),
            "created_at": m.get("createdAt"),
        })
    return out


def _price(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_openrouter(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Snapshot = {model_id: {name, context_length, prompt/completion price per token}}."""
    out: dict[str, dict[str, Any]] = {}
    for m in payload.get("data", []):
        mid = m.get("id")
        if not mid:
            continue
        pricing = m.get("pricing") or {}
        out[mid] = {
            "name": m.get("name") or mid,
            "context_length": m.get("context_length"),
            "prompt": _price(pricing.get("prompt")),
            "completion": _price(pricing.get("completion")),
            "created": m.get("created"),
            "description": (m.get("description") or "")[:400],
        }
    return out


class HFTrending(Source):
    type_name = "hf_trending"
    snapshot = True

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        resp = await ctx.get(HF_MODELS, conditional=False, params={
            "sort": "trendingScore", "limit": int(self.params.get("limit", 50)),
        })
        return FetchResult(snapshot=parse_hf_trending(resp.json()))


class OpenRouter(Source):
    type_name = "openrouter"
    snapshot = True

    async def fetch(self, ctx: SourceContext, since: datetime | None) -> FetchResult:
        resp = await ctx.get(OPENROUTER, conditional=False)
        return FetchResult(snapshot=parse_openrouter(resp.json()))
