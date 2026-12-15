"""Snapshot diffs, using fixture JSON mutated to simulate the next day."""

import copy
import json
from pathlib import Path

from radar.snapshots import diff_hf_trending, diff_openrouter
from radar.sources.catalogs import parse_hf_trending, parse_openrouter

FX = Path(__file__).parent / "fixtures"


def openrouter():
    return parse_openrouter(json.loads((FX / "openrouter_models.json").read_text(encoding="utf-8")))


def test_first_snapshot_is_baseline():
    assert diff_openrouter(None, openrouter()) == []
    assert diff_hf_trending(None, []) == []


def test_identical_snapshot_no_events():
    s = openrouter()
    assert diff_openrouter(s, copy.deepcopy(s)) == []


def test_openrouter_new_removed_price_context():
    old = openrouter()
    new = copy.deepcopy(old)
    ids = sorted(old)
    removed, repriced, rectx = ids[0], ids[1], ids[2]
    del new[removed]
    new["acme/new-model"] = {"name": "Acme New", "context_length": 200000, "prompt": 1e-6,
                             "completion": 2e-6, "created": 1, "description": "test"}
    new[repriced]["prompt"] = (old[repriced]["prompt"] or 0) + 1e-6
    new[rectx]["context_length"] = (old[rectx]["context_length"] or 0) + 1000

    events = diff_openrouter(old, new)
    kinds = {(e["kind"], e["key"]) for e in events}
    assert ("new_model", "acme/new-model") in kinds
    assert ("removed_model", removed) in kinds
    assert ("price_change", repriced) in kinds
    assert ("context_change", rectx) in kinds
    nm = next(e for e in events if e["kind"] == "new_model")
    assert nm["data"]["prompt_per_m"] == 1.0 and nm["url"] == "https://openrouter.ai/acme/new-model"
    pc = next(e for e in events if e["kind"] == "price_change")
    assert "prompt" in pc["data"] and "completion" not in pc["data"]


def test_hf_entered_trending():
    old = parse_hf_trending(json.loads((FX / "hf_trending.json").read_text(encoding="utf-8")))
    new = [{"id": "acme/fresh", "rank": 1, "likes": 5, "downloads": 9, "pipeline_tag": "text-generation"}] + old[:-1]
    events = diff_hf_trending(old, new)
    assert [e["key"] for e in events] == ["acme/fresh"]
    assert events[0]["kind"] == "entered_trending" and events[0]["data"]["rank"] == 1
    # Dropping off the list or reordering is not an event.
    assert diff_hf_trending(old, list(reversed(old))) == []
