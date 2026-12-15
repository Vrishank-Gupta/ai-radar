"""Diff consecutive snapshots into events. Pure functions: easy to unit-test with fixtures.

The first snapshot of a source is a baseline and produces no events."""

from __future__ import annotations

from typing import Any, Callable

Event = dict[str, Any]


def _per_million(price: float | None) -> float | None:
    return None if price is None else round(price * 1_000_000, 4)


def diff_openrouter(old: dict[str, dict] | None, new: dict[str, dict]) -> list[Event]:
    if old is None:
        return []
    events: list[Event] = []
    for mid in sorted(new.keys() - old.keys()):
        m = new[mid]
        events.append({"kind": "new_model", "key": mid, "url": f"https://openrouter.ai/{mid}", "data": {
            "name": m.get("name"), "context_length": m.get("context_length"),
            "prompt_per_m": _per_million(m.get("prompt")), "completion_per_m": _per_million(m.get("completion")),
            "description": m.get("description", "")[:300],
        }})
    for mid in sorted(old.keys() - new.keys()):
        events.append({"kind": "removed_model", "key": mid, "url": f"https://openrouter.ai/{mid}",
                       "data": {"name": old[mid].get("name")}})
    for mid in sorted(new.keys() & old.keys()):
        a, b = old[mid], new[mid]
        changes = {}
        for field in ("prompt", "completion"):
            if a.get(field) != b.get(field) and not (a.get(field) is None and b.get(field) is None):
                changes[field] = {"old_per_m": _per_million(a.get(field)), "new_per_m": _per_million(b.get(field))}
        if changes:
            events.append({"kind": "price_change", "key": mid, "url": f"https://openrouter.ai/{mid}",
                           "data": {"name": b.get("name"), **changes}})
        if a.get("context_length") != b.get("context_length"):
            events.append({"kind": "context_change", "key": mid, "url": f"https://openrouter.ai/{mid}", "data": {
                "name": b.get("name"), "old": a.get("context_length"), "new": b.get("context_length")}})
    return events


def diff_hf_trending(old: list[dict] | None, new: list[dict]) -> list[Event]:
    if old is None:
        return []
    before = {m["id"] for m in old}
    return [
        {"kind": "entered_trending", "key": m["id"], "url": f"https://huggingface.co/{m['id']}", "data": {
            "rank": m.get("rank"), "likes": m.get("likes"), "downloads": m.get("downloads"),
            "pipeline_tag": m.get("pipeline_tag")}}
        for m in new if m["id"] not in before
    ]


DIFFERS: dict[str, Callable[[Any, Any], list[Event]]] = {
    "openrouter": diff_openrouter,
    "hf_trending": diff_hf_trending,
}
