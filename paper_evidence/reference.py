"""Independent high-precision reference fusion.

This module deliberately uses mpmath at 80 decimal digits and recomputes the
log-odds sum from stored decimal tokens.  It is separate from the fast float
engine in :mod:`paper_evidence.core` and is used for stage audits and the
near-threshold review decision.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

import mpmath as mp

mp.mp.dps = 80
REFERENCE_PRECISION_DPS = 80
REFERENCE_TOLERANCE = 1e-9
THRESHOLD_MP = mp.mpf("0.8")
LOW_THRESHOLD_CASE = mp.mpf("0.79999999")
HIGH_THRESHOLD_CASE = mp.mpf("0.80000001")


@dataclass(frozen=True)
class ReferenceResult:
    batch_id: str
    log_odds: mp.mpf
    probability: mp.mpf
    evidence_count: int


def probability_from_log_odds(log_odds: mp.mpf) -> mp.mpf:
    """High-precision stable logistic."""
    if log_odds >= 0:
        return 1 / (1 + mp.exp(-log_odds))
    return mp.exp(log_odds) / (1 + mp.exp(log_odds))


def reference_from_pairs(pairs: list[tuple[str, str]], batch_id: str = "") -> ReferenceResult:
    total = mp.mpf("0")
    for normal_text, damp_text in pairs:
        normal = mp.mpf(normal_text)
        damp = mp.mpf(damp_text)
        total += mp.log(damp / normal)
    return ReferenceResult(
        batch_id=batch_id,
        log_odds=total,
        probability=probability_from_log_odds(total),
        evidence_count=len(pairs),
    )


def reference_current_batch(conn: sqlite3.Connection, batch_id: str) -> ReferenceResult:
    """Recompute a batch from its current registered observation values."""
    rows = conn.execute(
        """
        SELECT normal_text, damp_text
        FROM observations
        WHERE batch_id = ? AND valid = 1
        ORDER BY obs_no
        """,
        (batch_id,),
    ).fetchall()
    pairs = [(row["normal_text"], row["damp_text"]) for row in rows]
    return reference_from_pairs(pairs, batch_id)


def reference_prefix_batch(
    conn: sqlite3.Connection, batch_id: str, up_to_input_seq: int
) -> ReferenceResult:
    """Recompute the immutable prefix present at an ingestion checkpoint."""
    rows = conn.execute(
        """
        SELECT normal_text, damp_text
        FROM observations
        WHERE batch_id = ? AND valid = 1 AND input_seq <= ?
        ORDER BY input_seq
        """,
        (batch_id, up_to_input_seq),
    ).fetchall()
    pairs = [(row["normal_text"], row["damp_text"]) for row in rows]
    return reference_from_pairs(pairs, batch_id)


def absolute_error(engine_probability: float, reference_probability: mp.mpf) -> float:
    return abs(engine_probability - float(reference_probability))


def in_reference_audit_range(reference_probability: mp.mpf) -> bool:
    return mp.mpf("0.1") <= reference_probability <= mp.mpf("0.9")


def mp_to_json(value: mp.mpf, digits: int = 30) -> str:
    return mp.nstr(value, digits)
