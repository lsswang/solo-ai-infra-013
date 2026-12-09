"""Core numerical rules for paper-condition evidence fusion.

The fusion rule is the stated conditional-independence model:

    prior odds(normal:damp) = 1:1
    posterior damp odds = product(damp_support / normal_support)

All accumulation is done in log space.  The operational engine uses stable
double-precision logarithms and ``math.fsum``; the independent high-precision
check lives in :mod:`paper_evidence.reference`.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Iterator

THRESHOLD = Decimal("0.8")
THRESHOLD_TEXT = "0.8"


@dataclass(frozen=True)
class ParsedSupport:
    value: Decimal | None
    text: str | None
    valid: bool
    reason: str | None = None


def parse_support(value: Any) -> ParsedSupport:
    """Parse one support side while retaining the exact decimal input value."""
    if value is None:
        return ParsedSupport(None, None, False, "missing")

    if isinstance(value, bool):
        return ParsedSupport(None, str(value), False, "not_a_number")

    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, int):
        decimal_value = Decimal(value)
    elif isinstance(value, float):
        # This path is mainly for in-process callers.  JSONL loading uses
        # parse_float=Decimal so corpus literals are not first rounded.
        decimal_value = Decimal(str(value))
    elif isinstance(value, str):
        token = value.strip()
        if not token:
            return ParsedSupport(None, value, False, "missing")
        try:
            decimal_value = Decimal(token)
        except InvalidOperation:
            return ParsedSupport(None, token, False, "unparseable")
    else:
        return ParsedSupport(None, str(value), False, "not_a_number")

    text = str(decimal_value)
    if not decimal_value.is_finite():
        return ParsedSupport(decimal_value, text, False, "non_finite")
    if decimal_value <= 0:
        return ParsedSupport(decimal_value, text, False, "non_positive")
    return ParsedSupport(decimal_value, text, True, None)


def load_jsonl_decimal(path: str | Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield ``(sequence_number, row)`` from a JSONL file.

    Decimal parsing is used for JSON numbers so values such as ``1e-280`` are
    represented by the exact input decimal rather than a binary float.
    """
    path = Path(path)
    with path.open("r", encoding="utf-8") as handle:
        sequence = 0
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            sequence += 1
            try:
                row = json.loads(
                    line,
                    parse_float=Decimal,
                    parse_constant=lambda token: Decimal(token),
                )
            except json.JSONDecodeError as exc:
                yield sequence, {
                    "_parse_error": f"line {line_number}: {exc.msg}",
                    "_line_number": line_number,
                    "batch_id": None,
                    "obs_no": None,
                }
                continue
            if not isinstance(row, dict):
                yield sequence, {
                    "_parse_error": f"line {line_number}: top-level JSON is not an object",
                    "_line_number": line_number,
                    "batch_id": None,
                    "obs_no": None,
                }
                continue
            yield sequence, row


def log_odds_contribution(normal: Decimal, damp: Decimal) -> float:
    """Return ``log(damp / normal)`` without forming the possibly tiny ratio."""
    try:
        normal_float = float(normal)
        damp_float = float(damp)
        if not (
            math.isfinite(normal_float)
            and math.isfinite(damp_float)
            and normal_float > 0.0
            and damp_float > 0.0
        ):
            raise ValueError("float conversion did not yield a positive finite value")
        # Separate logs make a common multiplicative scale cancel even when
        # the scaled supports are far apart in magnitude.
        return math.log(damp_float) - math.log(normal_float)
    except (OverflowError, ValueError):
        # The synthetic corpus stays in the normal float range, but keep the
        # library correct for arbitrary decimal exponents.
        with localcontext() as context:
            context.prec = 80
            return float((damp / normal).ln())


def probability_from_log_odds(log_odds: float) -> float:
    """Stable logistic function for damp credibility."""
    if log_odds >= 0.0:
        exponential = math.exp(-log_odds)
        return 1.0 / (1.0 + exponential)
    exponential = math.exp(log_odds)
    return exponential / (1.0 + exponential)


def meets_threshold(probability: float, threshold: float = 0.8) -> bool:
    """Numeric-line comparison with equality included."""
    return probability >= threshold


def probability_to_report(value: float, digits: int = 12) -> str:
    if value == 0.0 or value == 1.0:
        return f"{value:.{digits}f}"
    return f"{value:.{digits}f}"
