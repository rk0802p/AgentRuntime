"""Bounded exponential backoff, Retry-After parsing, and retry policy evaluation."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Protocol

from agentruntime.models.common import utc_now
from agentruntime.models.tool import SideEffectCategory
from agentruntime.models.workflow import RetryPolicy
from agentruntime.reliability.errors import (
    DEFAULT_RETRYABLE_CATEGORIES,
    ClassifiedError,
    ErrorCategory,
    is_side_effect_retry_safe,
)

# Guard against floating-point overflow when computing multiplier ** exponent.
_MAX_EXPONENT = 62


class Clock(Protocol):
    """Injectable clock interface for deterministic tests."""

    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...


class SystemClock:
    """Default wall-clock and monotonic-clock implementation."""

    def now(self) -> datetime:
        return utc_now()

    def monotonic(self) -> float:
        import time

        return time.monotonic()


class RandomSource(Protocol):
    """Injectable random source returning values in [0.0, 1.0)."""

    def random(self) -> float: ...


class DefaultRandomSource:
    """Default non-cryptographic jitter source."""

    def __init__(self) -> None:
        self._rng = random.Random()

    def random(self) -> float:
        return self._rng.random()


@dataclass(frozen=True, slots=True)
class RetryAfterParseResult:
    """Explicit result of parsing a ``Retry-After`` header or value."""

    delay_seconds: float | None
    valid: bool
    reason: str = ""


def parse_retry_after(
    value: str | int | float | None,
    *,
    now: datetime,
) -> RetryAfterParseResult:
    """Parse delay-seconds or RFC 7231 HTTP-date ``Retry-After`` values explicitly.

    Invalid, negative, NaN, or infinite values return ``valid=False`` and
    ``delay_seconds=None`` rather than raising or silently substituting zero.
    """
    if value is None:
        return RetryAfterParseResult(delay_seconds=None, valid=True, reason="absent")

    if isinstance(value, bool):
        return RetryAfterParseResult(delay_seconds=None, valid=False, reason="boolean_not_allowed")

    if isinstance(value, int | float):
        seconds = float(value)
        if not math.isfinite(seconds) or seconds < 0.0:
            return RetryAfterParseResult(
                delay_seconds=None,
                valid=False,
                reason="invalid_numeric_delay",
            )
        return RetryAfterParseResult(delay_seconds=seconds, valid=True, reason="delay_seconds")

    stripped = value.strip()
    if not stripped:
        return RetryAfterParseResult(delay_seconds=None, valid=False, reason="empty_value")

    # Try numeric delay-seconds first.
    try:
        seconds = float(stripped)
    except ValueError:
        seconds = float("nan")
    else:
        if not math.isfinite(seconds) or seconds < 0.0:
            return RetryAfterParseResult(
                delay_seconds=None,
                valid=False,
                reason="invalid_numeric_delay",
            )
        return RetryAfterParseResult(delay_seconds=seconds, valid=True, reason="delay_seconds")

    # Fall back to RFC 7231 HTTP-date.
    try:
        parsed_dt = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return RetryAfterParseResult(delay_seconds=None, valid=False, reason="invalid_http_date")

    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=UTC)
    else:
        parsed_dt = parsed_dt.astimezone(UTC)

    now_utc = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    delta = (parsed_dt - now_utc).total_seconds()
    return RetryAfterParseResult(
        delay_seconds=max(0.0, delta),
        valid=True,
        reason="http_date",
    )


@dataclass(frozen=True, slots=True)
class BackoffDecision:
    """Computed retry delay and UTC schedule time for a single retry attempt."""

    delay_seconds: float
    base_delay_seconds: float
    jitter_seconds: float
    retry_after_seconds: float | None
    retry_after_valid: bool
    scheduled_at: datetime
    exceeds_deadline: bool


@dataclass(frozen=True, slots=True)
class RetryDecision:
    """Final policy decision combining error classification, contract, and deadlines."""

    should_retry: bool
    reason: str
    backoff: BackoffDecision | None = None
    outcome_unknown: bool = False
    exhausted: bool = False
    deadline_exceeded: bool = False


def compute_backoff_delay(
    policy: RetryPolicy,
    *,
    attempt_number: int,
    now: datetime,
    rng: RandomSource | None = None,
    retry_after: str | int | float | None = None,
    operation_deadline_at: datetime | None = None,
    workflow_deadline_at: datetime | None = None,
) -> BackoffDecision:
    """Compute bounded exponential backoff with jitter and ``Retry-After`` compliance.

    Server-required ``Retry-After`` delays are **never** capped downward by
    ``policy.max_delay_seconds`` so the runtime cannot retry prematurely.
    """
    exponent = max(0, min(attempt_number - 1, _MAX_EXPONENT))
    try:
        raw_base = policy.initial_delay_seconds * (policy.backoff_multiplier**exponent)
    except OverflowError:
        raw_base = policy.max_delay_seconds

    base_delay = max(0.0, min(raw_base, policy.max_delay_seconds))
    jitter_source = rng if rng is not None else DefaultRandomSource()
    jitter_sample = max(0.0, min(1.0, jitter_source.random()))
    jitter_seconds = base_delay * policy.jitter_ratio * jitter_sample
    calculated_delay = max(0.0, min(base_delay + jitter_seconds, policy.max_delay_seconds))

    parsed_ra = parse_retry_after(retry_after, now=now)
    if parsed_ra.valid and parsed_ra.delay_seconds is not None:
        # Never cap a valid server Retry-After downward.
        final_delay = max(calculated_delay, parsed_ra.delay_seconds)
        effective_retry_after = parsed_ra.delay_seconds
    else:
        final_delay = calculated_delay
        effective_retry_after = None

    scheduled_at = now + timedelta(seconds=final_delay)

    deadlines = [d for d in (operation_deadline_at, workflow_deadline_at) if d is not None]
    exceeds = any(scheduled_at > d for d in deadlines)

    return BackoffDecision(
        delay_seconds=final_delay,
        base_delay_seconds=base_delay,
        jitter_seconds=jitter_seconds,
        retry_after_seconds=effective_retry_after,
        retry_after_valid=parsed_ra.valid,
        scheduled_at=scheduled_at,
        exceeds_deadline=exceeds,
    )


def _allowed_retry_categories(policy: RetryPolicy) -> frozenset[ErrorCategory]:
    if policy.retryable_categories is None:
        return DEFAULT_RETRYABLE_CATEGORIES
    allowed: set[ErrorCategory] = set()
    for raw in policy.retryable_categories:
        try:
            allowed.add(ErrorCategory(raw))
        except ValueError:
            continue
    return frozenset(allowed)


def evaluate_retry_policy(
    *,
    classified: ClassifiedError,
    side_effect: SideEffectCategory,
    policy: RetryPolicy,
    attempt_number: int,
    now: datetime,
    rng: RandomSource | None = None,
    operation_deadline_at: datetime | None = None,
    workflow_deadline_at: datetime | None = None,
) -> RetryDecision:
    """Determine whether another attempt may be scheduled under policy and contract."""
    if classified.outcome_unknown and not is_side_effect_retry_safe(
        side_effect, outcome_unknown=True
    ):
        return RetryDecision(
            should_retry=False,
            reason=(
                f"External outcome is unknown for {side_effect.value} operation; "
                "reconciliation required before retrying."
            ),
            outcome_unknown=True,
        )

    if not is_side_effect_retry_safe(side_effect, outcome_unknown=classified.outcome_unknown):
        return RetryDecision(
            should_retry=False,
            reason=f"Side-effect category '{side_effect.value}' does not permit automatic retries.",
            outcome_unknown=classified.outcome_unknown,
        )

    allowed = _allowed_retry_categories(policy)
    if classified.category not in allowed:
        return RetryDecision(
            should_retry=False,
            reason=f"Error category '{classified.category.value}' is not retryable under policy.",
            outcome_unknown=classified.outcome_unknown,
        )

    if attempt_number >= policy.max_attempts:
        return RetryDecision(
            should_retry=False,
            reason=(
                f"Attempt limit exhausted ({attempt_number}/{policy.max_attempts} attempts used)."
            ),
            exhausted=True,
        )

    backoff = compute_backoff_delay(
        policy,
        attempt_number=attempt_number,
        now=now,
        rng=rng,
        retry_after=classified.retry_after_raw,
        operation_deadline_at=operation_deadline_at,
        workflow_deadline_at=workflow_deadline_at,
    )
    if backoff.exceeds_deadline:
        return RetryDecision(
            should_retry=False,
            reason="Scheduled retry time exceeds the remaining operation or workflow deadline.",
            backoff=backoff,
            deadline_exceeded=True,
        )

    return RetryDecision(
        should_retry=True,
        reason=(
            f"Retry permitted for '{classified.category.value}' "
            f"(attempt {attempt_number}/{policy.max_attempts})."
        ),
        backoff=backoff,
    )
