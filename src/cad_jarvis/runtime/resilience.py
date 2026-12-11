"""API error classification, exponential backoff retry, and model cascade helpers."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal, Mapping, Sequence

DEFAULT_MAX_STEPS = 18
MIN_MAX_STEPS = 1
MAX_MAX_STEPS = 30
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
MAX_RETRIES_PER_MODEL = 2
MAX_RETRY_DELAY_SECONDS = 30.0

EventCallback = Callable[[dict[str, Any]], Awaitable[None]]
SleepFn = Callable[[float], Awaitable[Any]]

_RETRY_DELAY_RE = re.compile(
    r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s?|retry\s+(?:after|in)\s+(\d+(?:\.\d+)?)\s*s)",
    re.IGNORECASE,
)
_LIMIT_ZERO_RE = re.compile(r"\blimit\s*[:=]\s*0\b", re.IGNORECASE)
_PER_DAY_RE = re.compile(r"\b(?:PerDay|per\s*day|daily\s+limit|GenerateRequestsPerDay)\b", re.IGNORECASE)
_PER_MINUTE_RE = re.compile(
    r"\b(?:PerMinute|per\s*minute|GenerateRequestsPerMinute|rate\s*limit|too\s+many\s+requests)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ErrorDecision:
    """Action recommendation for a failed LLM API call."""

    action: Literal["retry", "fallback", "fatal"]
    delay_seconds: float = 0.0
    reason: str = ""


def parse_max_steps(
    explicit: int | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Parse CAD_JARVIS_MAX_STEPS (default 18, clamped to 1..30)."""
    if explicit is not None:
        return max(MIN_MAX_STEPS, min(MAX_MAX_STEPS, int(explicit)))
    env_map = os.environ if env is None else env
    raw = (env_map.get("CAD_JARVIS_MAX_STEPS") or "").strip()
    if not raw:
        return DEFAULT_MAX_STEPS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_MAX_STEPS
    return max(MIN_MAX_STEPS, min(MAX_MAX_STEPS, parsed))


def parse_gemini_models(
    explicit_model: str | None = None,
    explicit_models: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Resolve ordered Gemini model cascade from args or GEMINI_MODELS -> GEMINI_MODEL -> default."""
    items: list[str] = []
    if explicit_models:
        items = [str(m).strip() for m in explicit_models if str(m).strip()]
    elif explicit_model and explicit_model.strip():
        items = [explicit_model.strip()]
    else:
        env_map = os.environ if env is None else env
        raw_cascade = (env_map.get("GEMINI_MODELS") or "").strip()
        if raw_cascade:
            items = [part.strip() for part in raw_cascade.split(",") if part.strip()]
        else:
            single = (env_map.get("GEMINI_MODEL") or "").strip()
            items = [single] if single else [DEFAULT_GEMINI_MODEL]

    deduped: list[str] = []
    for m in items:
        if m not in deduped:
            deduped.append(m)
    return deduped or [DEFAULT_GEMINI_MODEL]


def _extract_status_code(exc: Exception) -> int | None:
    for attr in ("code", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        val = getattr(resp, "status_code", None)
        if isinstance(val, int):
            return val
    text = str(exc)
    for code in (429, 404, 503, 500):
        if f" {code} " in f" {text} " or f"status {code}" in text.lower() or f"{code} " in text:
            return code
    return None


def _extract_retry_delay(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    if resp is not None:
        headers = getattr(resp, "headers", None) or {}
        ra = headers.get("Retry-After") or headers.get("retry-after")
        if ra is not None:
            try:
                return float(ra)
            except ValueError:
                pass
    match = _RETRY_DELAY_RE.search(str(exc))
    if match:
        raw_num = match.group(1) or match.group(2)
        if raw_num:
            try:
                return float(raw_num)
            except ValueError:
                pass
    return None


def classify_api_error(exc: Exception) -> ErrorDecision:
    """Classify API errors into retry (short backoff), immediate fallback, or fatal."""
    text = str(exc)
    upper = text.upper()
    code = _extract_status_code(exc)
    retry_delay = _extract_retry_delay(exc)

    if code == 404 or "NOT_FOUND" in upper:
        return ErrorDecision(action="fallback", reason="model not found (404)")

    is_quota = code == 429 or "RESOURCE_EXHAUSTED" in upper or "QUOTA" in upper or "RATE_LIMIT" in upper
    if is_quota:
        if _LIMIT_ZERO_RE.search(text):
            return ErrorDecision(action="fallback", reason="quota limit: 0 (429)")
        if _PER_DAY_RE.search(text):
            return ErrorDecision(action="fallback", reason="daily quota exhausted (429)")
        if retry_delay is not None and retry_delay > MAX_RETRY_DELAY_SECONDS:
            return ErrorDecision(action="fallback", reason=f"retryDelay {retry_delay:.0f}s > 30s (429)")
        if _PER_MINUTE_RE.search(text) or retry_delay is not None or code == 429:
            delay = min(retry_delay if retry_delay is not None else 2.0, MAX_RETRY_DELAY_SECONDS)
            return ErrorDecision(action="retry", delay_seconds=max(0.5, delay), reason="transient 429 rate limit")

    if code == 503 or "UNAVAILABLE" in upper or "OVERLOADED" in upper:
        delay = min(retry_delay if retry_delay is not None else 2.0, MAX_RETRY_DELAY_SECONDS)
        return ErrorDecision(action="retry", delay_seconds=max(0.5, delay), reason="service temporarily unavailable (503)")

    return ErrorDecision(action="fatal", reason=text[:140])


async def call_with_model_cascade(
    models: Sequence[str],
    call_fn: Callable[[str], Awaitable[Any]],
    *,
    on_event: EventCallback | None = None,
    max_retries_per_model: int = MAX_RETRIES_PER_MODEL,
    sleep_fn: SleepFn = asyncio.sleep,
) -> tuple[Any, str]:
    """Execute `call_fn(model)` with transient backoff retries and automatic model fallback."""
    cascade = [m for m in models if m]
    if not cascade:
        raise ValueError("Model cascade must contain at least one model.")

    last_exc: Exception | None = None
    for idx, model_name in enumerate(cascade):
        has_next = idx + 1 < len(cascade)
        for attempt in range(max_retries_per_model + 1):
            try:
                result = await call_fn(model_name)
                return result, model_name
            except Exception as exc:
                last_exc = exc
                decision = classify_api_error(exc)
                if decision.action == "retry" and attempt < max_retries_per_model:
                    delay = min(max(decision.delay_seconds, 1.5 * (2**attempt)), MAX_RETRY_DELAY_SECONDS)
                    if on_event is not None:
                        await on_event(
                            {
                                "type": "retrying",
                                "model": model_name,
                                "attempt": attempt + 1,
                                "max_attempts": max_retries_per_model,
                                "delay_s": round(delay, 1),
                                "reason": decision.reason,
                            }
                        )
                    await sleep_fn(delay)
                    continue
                if decision.action in ("fallback", "retry") and has_next:
                    next_model = cascade[idx + 1]
                    if on_event is not None:
                        await on_event(
                            {
                                "type": "model_switched",
                                "from_model": model_name,
                                "to_model": next_model,
                                "reason": decision.reason,
                            }
                        )
                    break
                raise

    assert last_exc is not None
    raise last_exc
