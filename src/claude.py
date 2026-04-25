"""Thin Anthropic client wrapper with budget debits.

One entry point, :func:`call_json`, that:
  * constructs an Anthropic ``Messages`` call with deterministic
    ``response_format``-equivalent behaviour (we ask the model for
    JSON directly and parse it),
  * retries-then-halts on transient API errors (rate limit, 5xx),
  * records the token-derived cost on ``ctx.budget``,
  * returns the parsed JSON body plus the raw usage block.

The caller supplies the *system* prompt (instructions) and a *user*
prompt (data).  Model ID defaults to Haiku (cheap, more than capable
for schema mapping and row normalisation); row-builder / correctness
stages pass an explicit override when they want Sonnet or Opus.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from src.retry import fetch_with_retry

DEFAULT_MODEL = "claude-haiku-4-5-20251001"
MAX_OUTPUT_TOKENS_DEFAULT = 4096


class ClaudeKeyMissing(RuntimeError):
    """Raised when ``ANTHROPIC_API_KEY`` is unset in the environment."""


@dataclass
class AIResponse:
    parsed: Any
    input_tokens: int
    output_tokens: int
    model: str


def call_json(
    ctx,
    *,
    system: str,
    user: str,
    model: str = DEFAULT_MODEL,
    max_output_tokens: int = MAX_OUTPUT_TOKENS_DEFAULT,
    temperature: float = 0.0,
) -> AIResponse:
    """Send one message to Claude, expect a single JSON object back.

    Debits the observed token usage against ``ctx.budget`` regardless
    of whether the JSON was parseable — tokens are spent either way.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise ClaudeKeyMissing("ANTHROPIC_API_KEY is not set")

    # Import lazily so module import cost stays cheap for non-AI runs.
    from anthropic import Anthropic, APIError, APIStatusError

    client = Anthropic(api_key=api_key)

    def _send():
        return client.messages.create(
            model=model,
            max_tokens=max_output_tokens,
            temperature=temperature,
            system=system,
            messages=[{"role": "user", "content": user}],
        )

    # Retry on APIError / APIStatusError (rate limits, 5xx, timeouts).
    msg = fetch_with_retry(
        f"claude[{model}]", _send,
        retry_on=(APIError, APIStatusError),
    )

    usage = getattr(msg, "usage", None)
    input_tokens = getattr(usage, "input_tokens", 0) or 0
    output_tokens = getattr(usage, "output_tokens", 0) or 0

    for warning in ctx.budget.record_ai_call(
        model_id=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    ):
        ctx.log.warning(warning)

    text = "".join(
        getattr(block, "text", "") for block in getattr(msg, "content", []) or []
    )
    parsed = _extract_json(text)

    return AIResponse(
        parsed=parsed,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model=model,
    )


def _extract_json(text: str) -> Any:
    """Pull a JSON object/array out of ``text`` — tolerates code fences."""
    if not text:
        return None
    stripped = text.strip()
    # Code-fence tolerance.
    if stripped.startswith("```"):
        # Drop the opening fence (and optional language tag).
        first_nl = stripped.find("\n")
        if first_nl != -1:
            stripped = stripped[first_nl + 1 :]
        if stripped.endswith("```"):
            stripped = stripped[: -3]
        stripped = stripped.strip()
    # Find the outermost JSON object / array.
    for opener, closer in (("{", "}"), ("[", "]")):
        i = stripped.find(opener)
        j = stripped.rfind(closer)
        if i != -1 and j != -1 and j > i:
            try:
                return json.loads(stripped[i : j + 1])
            except ValueError:
                continue
    try:
        return json.loads(stripped)
    except ValueError:
        return None
