"""Independent recheck desks, quotas, waiting reasons and receipts.

A threshold crossing only creates a review demand.  A quota slot is consumed
only when a desk actually accepts the batch and a receipt is inserted.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from . import reference
from .core import THRESHOLD_TEXT

REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_desks (
    desk_id          TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    scope_mode       TEXT NOT NULL,
    scope_values     TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS review_rounds (
    round_id         TEXT PRIMARY KEY,
    desk_id          TEXT NOT NULL,
    round_no         INTEGER NOT NULL,
    capacity         INTEGER NOT NULL,
    remaining        INTEGER NOT NULL,
    opened_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(desk_id, round_no)
);

CREATE TABLE IF NOT EXISTS review_requests (
    run_id           TEXT NOT NULL,
    batch_id         TEXT NOT NULL,
    threshold        TEXT NOT NULL,
    probability      TEXT NOT NULL,
    status           TEXT NOT NULL,
    waiting_reason   TEXT,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, batch_id)
);

CREATE TABLE IF NOT EXISTS review_attempts (
    attempt_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           TEXT NOT NULL,
    round_id         TEXT,
    desk_id          TEXT,
    batch_id         TEXT NOT NULL,
    result           TEXT NOT NULL,
    reason           TEXT,
    probability      TEXT,
    threshold        TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS receipts (
    receipt_id       TEXT PRIMARY KEY,
    run_id           TEXT NOT NULL,
    round_id         TEXT NOT NULL,
    desk_id          TEXT NOT NULL,
    batch_id         TEXT NOT NULL,
    probability      TEXT NOT NULL,
    threshold        TEXT NOT NULL,
    accepted_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(run_id, batch_id)
);

CREATE INDEX IF NOT EXISTS idx_attempts_batch ON review_attempts(batch_id, attempt_id);
CREATE INDEX IF NOT EXISTS idx_receipts_round ON receipts(round_id);
"""


@dataclass(frozen=True)
class ReviewEvaluation:
    batch_id: str
    engine_probability: float
    reference_probability: str
    meets_threshold: bool
    engine_meets: bool


class ReviewWorkflow:
    def __init__(self, store: Any, run_id: str):
        self.store = store
        self.conn: sqlite3.Connection = store.conn
        self.run_id = run_id
        self.conn.executescript(REVIEW_SCHEMA)
        self.conn.commit()

    def configure_desk(
        self,
        desk_id: str,
        name: str,
        allowed_batches: Iterable[str],
        round_id: str,
        capacity: int,
        round_no: int = 1,
        scope_mode: str = "set",
    ) -> None:
        values = sorted(set(allowed_batches))
        self.conn.execute(
            """
            INSERT INTO review_desks (desk_id, name, scope_mode, scope_values)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(desk_id) DO UPDATE SET
                name=excluded.name, scope_mode=excluded.scope_mode,
                scope_values=excluded.scope_values
            """,
            (desk_id, name, scope_mode, json.dumps(values, ensure_ascii=False, sort_keys=True)),
        )
        self.open_round(desk_id, round_id, capacity, round_no)

    def open_round(self, desk_id: str, round_id: str, capacity: int, round_no: int | None = None) -> None:
        if capacity < 0:
            raise ValueError("capacity must be non-negative")
        if round_no is None:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(round_no), 0) AS n FROM review_rounds WHERE desk_id=?",
                (desk_id,),
            ).fetchone()
            round_no = int(row["n"]) + 1
        self.conn.execute(
            """
            INSERT INTO review_rounds (round_id, desk_id, round_no, capacity, remaining)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(round_id) DO UPDATE SET
                capacity=excluded.capacity, remaining=excluded.remaining
            """,
            (round_id, desk_id, round_no, capacity, capacity),
        )
        self.conn.commit()

    def desk_scope(self, desk_id: str) -> set[str]:
        row = self.conn.execute(
            "SELECT scope_values FROM review_desks WHERE desk_id=?", (desk_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown desk {desk_id}")
        return set(json.loads(row["scope_values"]))

    def evaluate(
        self, batch_id: str, threshold_text: str = THRESHOLD_TEXT,
        high_precision: bool = True,
    ) -> ReviewEvaluation:
        state = self.store.batch_state(batch_id)
        engine_meets = state["probability"] >= float(threshold_text)
        if not high_precision:
            return ReviewEvaluation(
                batch_id=batch_id,
                engine_probability=state["probability"],
                reference_probability=repr(state["probability"]),
                meets_threshold=engine_meets,
                engine_meets=engine_meets,
            )
        ref = reference.reference_current_batch(self.conn, batch_id)
        threshold = reference.mp.mpf(threshold_text)
        meets = ref.probability >= threshold
        return ReviewEvaluation(
            batch_id=batch_id,
            engine_probability=state["probability"],
            reference_probability=reference.mp_to_json(ref.probability, 30),
            meets_threshold=bool(meets),
            engine_meets=bool(engine_meets),
        )

    def register_demand(
        self, batch_id: str, threshold_text: str = THRESHOLD_TEXT,
        high_precision: bool = True,
    ) -> ReviewEvaluation:
        evaluation = self.evaluate(batch_id, threshold_text, high_precision=high_precision)
        status = "eligible" if evaluation.meets_threshold else "below_threshold"
        self.conn.execute(
            """
            INSERT INTO review_requests (run_id, batch_id, threshold, probability, status)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(run_id, batch_id) DO UPDATE SET
                threshold=excluded.threshold,
                probability=excluded.probability,
                status=excluded.status,
                updated_at=CURRENT_TIMESTAMP
            """,
            (
                self.run_id, batch_id, threshold_text,
                evaluation.reference_probability, status,
            ),
        )
        self.conn.commit()
        return evaluation

    def register_all_demands(
        self, batch_ids: Iterable[str], threshold_text: str = THRESHOLD_TEXT,
        high_precision: bool = False,
    ) -> list[ReviewEvaluation]:
        return [
            self.register_demand(batch_id, threshold_text, high_precision=high_precision)
            for batch_id in batch_ids
        ]

    def _record_attempt(
        self,
        batch_id: str,
        result: str,
        reason: str | None,
        evaluation: ReviewEvaluation | None,
        desk_id: str | None,
        round_id: str | None,
        threshold_text: str,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO review_attempts (
                run_id, round_id, desk_id, batch_id, result, reason,
                probability, threshold
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self.run_id, round_id, desk_id, batch_id, result, reason,
                evaluation.reference_probability if evaluation else None,
                threshold_text,
            ),
        )

    def request_acceptance(
        self,
        batch_id: str,
        desk_id: str,
        round_id: str | None = None,
        threshold_text: str = THRESHOLD_TEXT,
    ) -> dict[str, Any]:
        evaluation = self.register_demand(batch_id, threshold_text)
        if not evaluation.meets_threshold:
            self._record_attempt(
                batch_id, "rejected_below_threshold", "probability_below_0.8",
                evaluation, desk_id, round_id, threshold_text,
            )
            self.conn.commit()
            return {
                "status": "below_threshold",
                "batch_id": batch_id,
                "desk_id": desk_id,
                "probability": evaluation.reference_probability,
                "reason": "probability_below_threshold",
                "receipt": None,
            }

        scope = self.desk_scope(desk_id)
        if batch_id not in scope:
            reason = "out_of_scope"
            self.conn.execute(
                """
                UPDATE review_requests SET status='waiting', waiting_reason=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE run_id=? AND batch_id=?
                """,
                (reason, self.run_id, batch_id),
            )
            self._record_attempt(
                batch_id, "waiting_out_of_scope", reason, evaluation,
                desk_id, round_id, threshold_text,
            )
            self.conn.commit()
            return {
                "status": "waiting",
                "reason": reason,
                "batch_id": batch_id,
                "desk_id": desk_id,
                "receipt": None,
            }

        if round_id is None:
            row = self.conn.execute(
                "SELECT round_id FROM review_rounds WHERE desk_id=? ORDER BY round_no DESC LIMIT 1",
                (desk_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"desk {desk_id} has no review round")
            round_id = row["round_id"]
        round_row = self.conn.execute(
            "SELECT * FROM review_rounds WHERE round_id=? AND desk_id=?",
            (round_id, desk_id),
        ).fetchone()
        if round_row is None:
            raise KeyError(f"round {round_id} does not belong to desk {desk_id}")

        existing_receipt = self.conn.execute(
            "SELECT * FROM receipts WHERE run_id=? AND batch_id=?",
            (self.run_id, batch_id),
        ).fetchone()
        if existing_receipt is not None:
            self._record_attempt(
                batch_id, "already_receipted", "one_receipt_per_batch",
                evaluation, desk_id, round_id, threshold_text,
            )
            self.conn.commit()
            return {
                "status": "already_accepted",
                "batch_id": batch_id,
                "desk_id": desk_id,
                "receipt": dict(existing_receipt),
                "reason": None,
            }

        if int(round_row["remaining"]) <= 0:
            reason = "quota_full"
            self.conn.execute(
                """
                UPDATE review_requests SET status='waiting', waiting_reason=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE run_id=? AND batch_id=?
                """,
                (reason, self.run_id, batch_id),
            )
            self._record_attempt(
                batch_id, "waiting_quota_full", reason, evaluation,
                desk_id, round_id, threshold_text,
            )
            self.conn.commit()
            return {
                "status": "waiting",
                "reason": reason,
                "batch_id": batch_id,
                "desk_id": desk_id,
                "round_id": round_id,
                "receipt": None,
            }

        # Conditional decrement makes quota consumption atomic with acceptance.
        decrement = self.conn.execute(
            "UPDATE review_rounds SET remaining = remaining - 1 "
            "WHERE round_id=? AND remaining > 0",
            (round_id,),
        )
        if decrement.rowcount != 1:
            self.conn.rollback()
            return self.request_acceptance(batch_id, desk_id, round_id, threshold_text)

        receipt_id = f"RCP-{self.run_id}-{desk_id}-{round_id}-{batch_id}"
        receipt = {
            "receipt_id": receipt_id,
            "run_id": self.run_id,
            "round_id": round_id,
            "desk_id": desk_id,
            "batch_id": batch_id,
            "probability": evaluation.reference_probability,
            "threshold": threshold_text,
        }
        self.conn.execute(
            """
            INSERT INTO receipts (
                receipt_id, run_id, round_id, desk_id, batch_id,
                probability, threshold
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_id, self.run_id, round_id, desk_id, batch_id,
                evaluation.reference_probability, threshold_text,
            ),
        )
        self.conn.execute(
            """
            UPDATE review_requests SET status='accepted', waiting_reason=NULL,
                updated_at=CURRENT_TIMESTAMP
            WHERE run_id=? AND batch_id=?
            """,
            (self.run_id, batch_id),
        )
        self._record_attempt(
            batch_id, "accepted", None, evaluation, desk_id, round_id, threshold_text
        )
        self.conn.commit()
        return {"status": "accepted", "reason": None, "receipt": receipt, **receipt}

    def waiting_reason(self, batch_id: str) -> str | None:
        row = self.conn.execute(
            """
            SELECT reason FROM review_attempts
            WHERE batch_id=? AND result LIKE 'waiting%'
            ORDER BY attempt_id DESC LIMIT 1
            """,
            (batch_id,),
        ).fetchone()
        return row["reason"] if row else None

    def receipts(self, round_id: str | None = None) -> list[dict[str, Any]]:
        if round_id is None:
            rows = self.conn.execute(
                "SELECT * FROM receipts ORDER BY accepted_at, rowid"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM receipts WHERE round_id=? ORDER BY accepted_at, rowid",
                (round_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def rounds(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT r.*, d.name AS desk_name,
                   (SELECT COUNT(*) FROM receipts rc WHERE rc.round_id = r.round_id)
                     AS receipt_count
            FROM review_rounds r JOIN review_desks d ON d.desk_id = r.desk_id
            ORDER BY r.desk_id, r.round_no
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def attempts(self, batch_id: str | None = None) -> list[dict[str, Any]]:
        if batch_id is None:
            rows = self.conn.execute(
                "SELECT * FROM review_attempts ORDER BY attempt_id"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM review_attempts WHERE batch_id=? ORDER BY attempt_id",
                (batch_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def history(self) -> dict[str, Any]:
        return {
            "desks": [dict(r) for r in self.conn.execute("SELECT * FROM review_desks ORDER BY desk_id")],
            "rounds": self.rounds(),
            "requests": [dict(r) for r in self.conn.execute(
                "SELECT * FROM review_requests ORDER BY batch_id"
            )],
            "attempts": self.attempts(),
            "receipts": self.receipts(),
        }
