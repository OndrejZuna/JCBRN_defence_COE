"""Budget bookkeeping — generous caps, never abort mid-run.

Tracks AI dollar spend (token-derived) and Tavily query count.  Per
spec the caps are deliberately generous; a healthy run lands well
under.  Crossing 50 % / 80 % / 100 % thresholds triggers warnings in
the log, but the pipeline never kills an in-flight operation.

Anthropic pricing here is the *list* price for Claude Opus / Sonnet
(USD per million tokens).  Adjust if you switch model tiers.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# ── Caps ─────────────────────────────────────────────────────────────
AI_USD_CAP_PER_RUN: float = 10.00
TAVILY_QUERIES_CAP_PER_RUN: int = 1000

# Warning thresholds (fraction of cap)
WARN_THRESHOLDS: tuple[float, ...] = (0.50, 0.80, 1.00)

# ── Anthropic list pricing (USD per *million* tokens, Apr 2026) ──────
# input / output per 1M tokens, by model id prefix.
_PRICE_TABLE_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-4":   (15.00, 75.00),
    "claude-sonnet-4": ( 3.00, 15.00),
    "claude-haiku-4":  ( 0.80,  4.00),
    # Fallback for unknown ids — assume Sonnet pricing.
    "_default":        ( 3.00, 15.00),
}


def _price_for(model_id: str) -> tuple[float, float]:
    for prefix, price in _PRICE_TABLE_USD_PER_MTOK.items():
        if model_id.startswith(prefix):
            return price
    return _PRICE_TABLE_USD_PER_MTOK["_default"]


@dataclass
class BudgetLedger:
    """Mutable in-memory ledger for one pipeline run."""

    ai_input_tokens: int = 0
    ai_output_tokens: int = 0
    ai_calls: int = 0
    ai_usd_spent: float = 0.0

    tavily_queries: int = 0

    # Internal: which thresholds we've already warned about.
    _ai_warned: set[float] = field(default_factory=set)
    _tavily_warned: set[float] = field(default_factory=set)

    # ── AI ──────────────────────────────────────────────────────────
    def record_ai_call(
        self,
        *,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
    ) -> list[str]:
        """Record one Claude call.  Returns any warning strings to log."""
        in_price, out_price = _price_for(model_id)
        cost = (input_tokens * in_price + output_tokens * out_price) / 1_000_000
        self.ai_input_tokens += input_tokens
        self.ai_output_tokens += output_tokens
        self.ai_calls += 1
        self.ai_usd_spent += cost
        return self._maybe_warn(
            "AI",
            self.ai_usd_spent,
            AI_USD_CAP_PER_RUN,
            self._ai_warned,
            unit="USD",
        )

    # ── Tavily ──────────────────────────────────────────────────────
    def record_tavily(self, queries: int = 1) -> list[str]:
        self.tavily_queries += queries
        return self._maybe_warn(
            "Tavily",
            self.tavily_queries,
            TAVILY_QUERIES_CAP_PER_RUN,
            self._tavily_warned,
            unit="queries",
        )

    # ── Internals ───────────────────────────────────────────────────
    def _maybe_warn(
        self,
        kind: str,
        used: float,
        cap: float,
        already: set[float],
        *,
        unit: str,
    ) -> list[str]:
        warnings: list[str] = []
        for threshold in WARN_THRESHOLDS:
            if used / cap >= threshold and threshold not in already:
                already.add(threshold)
                warnings.append(
                    f"{kind} budget at {threshold*100:.0f}% of cap "
                    f"({used:.2f} / {cap:.2f} {unit})"
                )
        return warnings

    # ── Reporting ───────────────────────────────────────────────────
    def summary(self) -> dict[str, float | int]:
        return {
            "ai_calls":         self.ai_calls,
            "ai_input_tokens":  self.ai_input_tokens,
            "ai_output_tokens": self.ai_output_tokens,
            "ai_usd_spent":     round(self.ai_usd_spent, 4),
            "ai_usd_cap":       AI_USD_CAP_PER_RUN,
            "tavily_queries":   self.tavily_queries,
            "tavily_cap":       TAVILY_QUERIES_CAP_PER_RUN,
        }
