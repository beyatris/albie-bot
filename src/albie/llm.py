"""Model calls: JSON out, Pydantic-validated, one retry on Sonnet, every call logged.

Haiku goes first. If its output is not valid JSON for the schema, or fails the caller's
own `check`, the same request goes once to Sonnet. If that is invalid too, we return None
and the caller asks the user instead of writing anything.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import anthropic
from pydantic import BaseModel, ValidationError

from albie.sheets import SheetsClient
from albie.sheets.models import Usage

log = logging.getLogger(__name__)

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"

# USD per million tokens: (input, output, cache read). Check against Anthropic's pricing page
# when models or prices change (last checked 2026-11). Haiku's higher rate applies to prompts
# over 100K tokens, which receipts never reach, but it is cheap to be right.
PRICES = {
    HAIKU: (Decimal("0.10"), Decimal("0.50"), Decimal("0.01")),
    SONNET: (Decimal("2.00"), Decimal("10.00"), Decimal("0.10")),
}
HAIKU_LONG_PROMPT = (Decimal("0.50"), Decimal("2.50"), Decimal("0.05"))


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> Decimal | None:
    """Cost of one call, or None for a model we have no price for. Output includes thinking tokens."""
    rates = PRICES.get(model)
    if rates is None:
        return None
    if model == HAIKU and input_tokens + cache_read_tokens > 100_000:
        rates = HAIKU_LONG_PROMPT
    inp, out, cached = rates
    total = (input_tokens * inp + output_tokens * out + cache_read_tokens * cached) / Decimal(1_000_000)
    return total.quantize(Decimal("0.000001"))


@dataclass
class Extracted[T: BaseModel]:
    value: T
    model: str
    flagged: bool  # the caller's check still failed on the best answer we got


class LLM:
    def __init__(self, client: anthropic.AsyncAnthropic, sheets: SheetsClient) -> None:
        self._client = client
        self._sheets = sheets
        self._schemas: dict[type[BaseModel], dict[str, Any]] = {}

    def _schema(self, model: type[BaseModel]) -> dict[str, Any]:
        if model not in self._schemas:
            self._schemas[model] = anthropic.transform_schema(model)
        return self._schemas[model]

    async def extract[T: BaseModel](
        self,
        schema: type[T],
        *,
        purpose: str,
        system: str,
        content: list[dict[str, Any]],
        max_tokens: int = 4000,
        effort: str = "low",
        check: Callable[[T], str | None] | None = None,
    ) -> Extracted[T] | None:
        first = await self._attempt(HAIKU, schema, purpose, system, content, max_tokens, effort)
        if first is not None and (check is None or check(first) is None):
            return Extracted(first, HAIKU, False)

        reason = "invalid output" if first is None else "failed check"
        log.info("retrying on Sonnet", extra={"purpose": purpose, "reason": reason})
        second = await self._attempt(SONNET, schema, purpose, system, content, max_tokens, "medium")
        if second is not None:
            return Extracted(second, SONNET, check is not None and check(second) is not None)
        if first is not None:
            return Extracted(first, HAIKU, True)
        return None

    async def _attempt[T: BaseModel](
        self,
        model: str,
        schema: type[T],
        purpose: str,
        system: str,
        content: list[dict[str, Any]],
        max_tokens: int,
        effort: str,
    ) -> T | None:
        started = time.monotonic()
        response = None
        value: T | None = None
        try:
            response = await self._client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": self._schema(schema)},
                },
            )
            text = next((b.text for b in response.content if b.type == "text"), "")
            if response.stop_reason in ("end_turn", "stop_sequence"):
                value = schema.model_validate_json(text)
            else:
                log.warning("model stopped early", extra={"model": model, "stop": response.stop_reason})
        except (ValidationError, json.JSONDecodeError):
            log.warning("model output failed validation", extra={"model": model, "purpose": purpose})
        except anthropic.APIError as exc:
            log.error("model call failed", extra={"model": model, "error": type(exc).__name__})
        await self._log_usage(model, purpose, response, started, value is not None)
        return value

    async def turn(
        self,
        model: str,
        *,
        purpose: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        schema: type[BaseModel],
        max_tokens: int,
    ) -> Any | None:
        """One round of a tool-use conversation. The final answer must fit `schema`; the caller
        validates it. Returns the raw response, or None if the API call failed. Always logged."""
        started = time.monotonic()
        response = None
        try:
            response = await self._client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                tools=tools,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": self._schema(schema)}},
            )
        except anthropic.APIError as exc:
            log.error("model call failed", extra={"model": model, "error": type(exc).__name__})
        ok = response is not None and response.stop_reason in ("end_turn", "tool_use")
        await self._log_usage(model, purpose, response, started, ok)
        return response

    async def _log_usage(self, model: str, purpose: str, response: Any, started: float, ok: bool) -> None:
        usage = getattr(response, "usage", None)
        tokens_in = getattr(usage, "input_tokens", 0) or 0
        tokens_out = getattr(usage, "output_tokens", 0) or 0
        tokens_cached = getattr(usage, "cache_read_input_tokens", 0) or 0
        row = Usage(
            model=model,
            purpose=purpose,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cache_read_tokens=tokens_cached,
            latency_ms=int((time.monotonic() - started) * 1000),
            ok=ok,
            cost_usd=cost_usd(model, tokens_in, tokens_out, tokens_cached),
        )
        try:
            await self._sheets.commit(appends=[row])
        except Exception:
            # Cost tracking must never block the user's work.
            log.exception("failed to log model usage")
