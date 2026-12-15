"""Token usage -> estimated USD. Prices are $ per million tokens (Anthropic first-party, cached 2026-11).
Update PRICES if Anthropic changes pricing; unknown models report cost as 0 with a warning."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from radar.db import now_iso

# model: (input, output, cache_read)
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
}
CACHE_WRITE_MULT = 1.25


@dataclass
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    calls: int = 0

    def add(self, usage) -> None:  # noqa: ANN001 - anthropic Usage object
        self.calls += 1
        self.input_tokens += usage.input_tokens or 0
        self.output_tokens += usage.output_tokens or 0
        self.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_write_tokens += getattr(usage, "cache_creation_input_tokens", 0) or 0

    @property
    def cost_usd(self) -> float:
        p = PRICES.get(self.model)
        if not p:
            return 0.0
        inp, out, cread = p
        return (self.input_tokens * inp + self.output_tokens * out + self.cache_read_tokens * cread
                + self.cache_write_tokens * inp * CACHE_WRITE_MULT) / 1_000_000

    def summary(self) -> str:
        price_note = "" if self.model in PRICES else " (unknown model price; update llm_cost.PRICES)"
        return (f"{self.model}: {self.calls} calls, in={self.input_tokens:,} out={self.output_tokens:,} "
                f"cache_read={self.cache_read_tokens:,} cache_write={self.cache_write_tokens:,} "
                f"-> ${self.cost_usd:.4f}{price_note}")

    def record(self, conn: sqlite3.Connection, kind: str) -> None:
        if not self.calls:
            return
        conn.execute(
            """INSERT INTO llm_runs (kind, model, input_tokens, output_tokens, cache_read_tokens, cost_usd, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (kind, self.model, self.input_tokens + self.cache_write_tokens, self.output_tokens,
             self.cache_read_tokens, self.cost_usd, now_iso()),
        )
        conn.commit()


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    p = PRICES.get(model)
    return 0.0 if not p else (input_tokens * p[0] + output_tokens * p[1]) / 1_000_000
