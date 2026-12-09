"""SQLite-backed registration and revision ledger.

The database is the local system of record.  Each key is
``(batch_id, obs_no)``; exact replays are idempotent and changed values create
a new revision while the previous version remains in ``observation_versions``.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import ParsedSupport, log_odds_contribution, parse_support, probability_from_log_odds


@dataclass
class IngestResult:
    batch_id: str
    obs_no: str
    input_seq: int
    action: str
    valid: bool
    reason: str | None
    log_odds: float | None
    payload_hash: str


SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    batch_id              TEXT NOT NULL,
    obs_no                TEXT NOT NULL,
    input_seq             INTEGER NOT NULL,
    version               INTEGER NOT NULL DEFAULT 1,
    normal_text           TEXT,
    damp_text             TEXT,
    valid                 INTEGER NOT NULL,
    reason                TEXT,
    log_ratio             TEXT,
    payload_hash          TEXT NOT NULL,
    replay_count          INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (batch_id, obs_no)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS observation_versions (
    batch_id              TEXT NOT NULL,
    obs_no                TEXT NOT NULL,
    version               INTEGER NOT NULL,
    action                TEXT NOT NULL,
    revision_id           TEXT,
    input_seq             INTEGER NOT NULL,
    normal_text           TEXT,
    damp_text             TEXT,
    valid                 INTEGER NOT NULL,
    reason                TEXT,
    log_ratio             TEXT,
    payload_hash          TEXT NOT NULL,
    created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (batch_id, obs_no, version)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS revision_events (
    revision_id           TEXT PRIMARY KEY,
    batch_id              TEXT NOT NULL,
    obs_no                TEXT NOT NULL,
    old_version           INTEGER NOT NULL,
    new_version           INTEGER NOT NULL,
    old_normal_text       TEXT,
    old_damp_text         TEXT,
    new_normal_text       TEXT,
    new_damp_text         TEXT,
    old_log_ratio         TEXT,
    new_log_ratio         TEXT,
    applied_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS stage_snapshots (
    stage_id              TEXT PRIMARY KEY,
    run_id                TEXT NOT NULL,
    batch_id              TEXT NOT NULL,
    label                 TEXT NOT NULL,
    when_kind             TEXT NOT NULL,
    after_obs_no           TEXT,
    after_input_seq       INTEGER,
    engine_log_odds       TEXT NOT NULL,
    engine_probability    TEXT NOT NULL,
    reference_log_odds   TEXT,
    reference_probability TEXT,
    abs_error             REAL,
    in_audit_range        INTEGER,
    evidence_count        INTEGER NOT NULL,
    created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_observations_batch_seq
    ON observations(batch_id, input_seq);
CREATE INDEX IF NOT EXISTS idx_versions_batch
    ON observation_versions(batch_id, obs_no);
CREATE INDEX IF NOT EXISTS idx_stages_batch
    ON stage_snapshots(batch_id);
"""


class EvidenceStore:
    def __init__(self, path: str | Path = ":memory:", run_id: str = "local", reset: bool = False):
        self.path = str(path)
        self.run_id = run_id
        if self.path != ":memory:":
            path_obj = Path(self.path)
            path_obj.parent.mkdir(parents=True, exist_ok=True)
            if reset and path_obj.exists():
                path_obj.unlink()
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(str(path_obj) + suffix)
                    if sidecar.exists():
                        sidecar.unlink()
        self.conn = sqlite3.connect(self.path, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA temp_store = MEMORY")
        self.conn.execute("PRAGMA cache_size = -24576")  # about 24 MiB page cache
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('run_id', ?)", (run_id,)
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    @staticmethod
    def _identity(row: dict[str, Any]) -> tuple[str, str]:
        batch_id = row.get("batch_id")
        obs_no = row.get("obs_no")
        if batch_id is None or obs_no is None:
            raise ValueError("each reading must contain batch_id and obs_no")
        return str(batch_id), str(obs_no)

    @staticmethod
    def _payload_hash(batch_id: str, obs_no: str, normal: ParsedSupport,
                      damp: ParsedSupport) -> str:
        material = "\n".join(
            [
                batch_id,
                obs_no,
                normal.text or "",
                damp.text or "",
                "1" if normal.valid and damp.valid else "0",
                (normal.reason or "") + "|" + (damp.reason or ""),
            ]
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def ingest_parsed(self, row: dict[str, Any], input_seq: int) -> IngestResult:
        batch_id, obs_no = self._identity(row)
        normal = parse_support(row.get("normal_support", row.get("normal")))
        damp = parse_support(row.get("damp_support", row.get("damp")))
        valid = normal.valid and damp.valid
        if valid:
            reason = None
            log_ratio = log_odds_contribution(normal.value, damp.value)  # type: ignore[arg-type]
            log_text = repr(log_ratio)
        else:
            reasons = [
                f"normal:{normal.reason}" if not normal.valid else "",
                f"damp:{damp.reason}" if not damp.valid else "",
            ]
            reason = ";".join(part for part in reasons if part)
            log_ratio = None
            log_text = None

        payload_hash = self._payload_hash(batch_id, obs_no, normal, damp)
        existing = self.conn.execute(
            """
            SELECT version, payload_hash, replay_count FROM observations
            WHERE batch_id = ? AND obs_no = ?
            """,
            (batch_id, obs_no),
        ).fetchone()

        if existing is not None and existing["payload_hash"] == payload_hash:
            # Exact replay is a read-only no-op: it must not add evidence,
            # change aggregates, or increment any effect counter.
            return IngestResult(
                batch_id, obs_no, input_seq, "replayed", valid, reason,
                log_ratio, payload_hash,
            )

        if existing is None:
            version = 1
            action = "ingest"
            self.conn.execute(
                """
                INSERT INTO observations (
                    batch_id, obs_no, input_seq, version, normal_text, damp_text,
                    valid, reason, log_ratio, payload_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id, obs_no, input_seq, version, normal.text, damp.text,
                    1 if valid else 0, reason, log_text, payload_hash,
                ),
            )
            self.conn.execute(
                """
                INSERT INTO observation_versions (
                    batch_id, obs_no, version, action, revision_id, input_seq,
                    normal_text, damp_text, valid, reason, log_ratio, payload_hash
                ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id, obs_no, version, action, input_seq, normal.text, damp.text,
                    1 if valid else 0, reason, log_text, payload_hash,
                ),
            )
            action_name = "ingested"
        else:
            # A changed payload arriving through the registration stream is a
            # revision; explicit revision events use apply_revision below.
            old_version = int(existing["version"])
            version = old_version + 1
            action = "updated"
            self.conn.execute(
                """
                UPDATE observations SET
                    input_seq = ?, version = ?, normal_text = ?, damp_text = ?,
                    valid = ?, reason = ?, log_ratio = ?, payload_hash = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE batch_id = ? AND obs_no = ?
                """,
                (
                    input_seq, version, normal.text, damp.text,
                    1 if valid else 0, reason, log_text, payload_hash,
                    batch_id, obs_no,
                ),
            )
            self.conn.execute(
                """
                INSERT INTO observation_versions (
                    batch_id, obs_no, version, action, revision_id, input_seq,
                    normal_text, damp_text, valid, reason, log_ratio, payload_hash
                ) VALUES (?, ?, ?, 'stream_update', NULL, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id, obs_no, version, input_seq, normal.text, damp.text,
                    1 if valid else 0, reason, log_text, payload_hash,
                ),
            )
            action_name = "revised"

        return IngestResult(
            batch_id, obs_no, input_seq, action_name, valid, reason,
            log_ratio, payload_hash,
        )

    def apply_revision(self, revision: dict[str, Any]) -> dict[str, Any]:
        batch_id = str(revision["batch_id"])
        obs_no = str(revision["obs_no"])
        revision_id = str(revision.get("revision_id", f"REV-{batch_id}-{obs_no}"))
        normal = parse_support(revision.get("normal_support", revision.get("normal")))
        damp = parse_support(revision.get("damp_support", revision.get("damp")))
        if not normal.valid or not damp.valid:
            raise ValueError(
                f"revision {revision_id} for {batch_id}/{obs_no} is invalid: "
                f"{normal.reason};{damp.reason}"
            )
        payload_hash = self._payload_hash(batch_id, obs_no, normal, damp)
        current = self.conn.execute(
            "SELECT * FROM observations WHERE batch_id = ? AND obs_no = ?",
            (batch_id, obs_no),
        ).fetchone()
        if current is None:
            raise KeyError(f"cannot revise unknown observation {batch_id}/{obs_no}")
        if current["payload_hash"] == payload_hash:
            return {
                "revision_id": revision_id,
                "batch_id": batch_id,
                "obs_no": obs_no,
                "action": "no_change",
                "old_version": current["version"],
                "new_version": current["version"],
            }

        new_log = log_odds_contribution(normal.value, damp.value)  # type: ignore[arg-type]
        new_log_text = repr(new_log)
        old_log_text = current["log_ratio"]
        old_log = float(old_log_text) if old_log_text is not None else 0.0
        new_version = int(current["version"]) + 1

        self.conn.execute(
            """
            UPDATE observations SET
                version = ?, normal_text = ?, damp_text = ?, valid = 1,
                reason = NULL, log_ratio = ?, payload_hash = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE batch_id = ? AND obs_no = ?
            """,
            (
                new_version, normal.text, damp.text, new_log_text, payload_hash,
                batch_id, obs_no,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO observation_versions (
                batch_id, obs_no, version, action, revision_id, input_seq,
                normal_text, damp_text, valid, reason, log_ratio, payload_hash
            ) VALUES (?, ?, ?, 'revision', ?, ?, ?, ?, 1, NULL, ?, ?)
            """,
            (
                batch_id, obs_no, new_version, revision_id, current["input_seq"],
                normal.text, damp.text, new_log_text, payload_hash,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO revision_events (
                revision_id, batch_id, obs_no, old_version, new_version,
                old_normal_text, old_damp_text, new_normal_text, new_damp_text,
                old_log_ratio, new_log_ratio
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(revision_id) DO NOTHING
            """,
            (
                revision_id, batch_id, obs_no, current["version"], new_version,
                current["normal_text"], current["damp_text"], normal.text, damp.text,
                old_log_text, new_log_text,
            ),
        )
        self.commit()
        return {
            "revision_id": revision_id,
            "batch_id": batch_id,
            "obs_no": obs_no,
            "action": "revised",
            "old_version": current["version"],
            "new_version": new_version,
            "old_log_odds_contribution": old_log,
            "new_log_odds_contribution": new_log,
        }

    def save_stage(self, stage: dict[str, Any]) -> None:
        self.conn.execute(
            """
            INSERT INTO stage_snapshots (
                stage_id, run_id, batch_id, label, when_kind, after_obs_no,
                after_input_seq, engine_log_odds, engine_probability,
                reference_log_odds, reference_probability, abs_error,
                in_audit_range, evidence_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stage_id) DO UPDATE SET
                engine_log_odds=excluded.engine_log_odds,
                engine_probability=excluded.engine_probability,
                reference_log_odds=excluded.reference_log_odds,
                reference_probability=excluded.reference_probability,
                abs_error=excluded.abs_error,
                in_audit_range=excluded.in_audit_range,
                evidence_count=excluded.evidence_count
            """,
            (
                stage["stage_id"], self.run_id, stage["batch_id"], stage["label"],
                stage["when_kind"], stage.get("after_obs_no"),
                stage.get("after_input_seq"),
                repr(stage["engine_log_odds"]), repr(stage["engine_probability"]),
                stage.get("reference_log_odds"), stage.get("reference_probability"),
                stage.get("abs_error"),
                1 if stage.get("in_audit_range") else 0,
                stage["evidence_count"],
            ),
        )

    def get_stage(self, stage_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM stage_snapshots WHERE stage_id = ?", (stage_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_stages(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM stage_snapshots ORDER BY rowid"
        ).fetchall()
        return [dict(row) for row in rows]

    def batch_state(self, batch_id: str) -> dict[str, Any]:
        rows = self.conn.execute(
            """
            SELECT log_ratio FROM observations
            WHERE batch_id = ? AND valid = 1 AND log_ratio IS NOT NULL
            """,
            (batch_id,),
        ).fetchall()
        log_odds = math.fsum(float(row["log_ratio"]) for row in rows)
        invalid_row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM observations WHERE batch_id = ? AND valid = 0",
            (batch_id,),
        ).fetchone()
        total_row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM observations WHERE batch_id = ?",
            (batch_id,),
        ).fetchone()
        return {
            "batch_id": batch_id,
            "log_odds": log_odds,
            "probability": probability_from_log_odds(log_odds),
            "legal_count": len(rows),
            "invalid_count": int(invalid_row["n"]),
            "registered_count": int(total_row["n"]),
        }

    def prefix_state(self, batch_id: str, up_to_input_seq: int) -> dict[str, Any]:
        rows = self.conn.execute(
            """
            SELECT log_ratio FROM observations
            WHERE batch_id = ? AND valid = 1 AND log_ratio IS NOT NULL
              AND input_seq <= ?
            ORDER BY input_seq
            """,
            (batch_id, up_to_input_seq),
        ).fetchall()
        log_odds = math.fsum(float(row["log_ratio"]) for row in rows)
        return {
            "batch_id": batch_id,
            "log_odds": log_odds,
            "probability": probability_from_log_odds(log_odds),
            "legal_count": len(rows),
            "after_input_seq": up_to_input_seq,
        }

    def all_batch_states(self) -> dict[str, dict[str, Any]]:
        batch_rows = self.conn.execute(
            "SELECT DISTINCT batch_id FROM observations ORDER BY batch_id"
        ).fetchall()
        return {row["batch_id"]: self.batch_state(row["batch_id"]) for row in batch_rows}

    def counts(self) -> dict[str, int]:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN valid = 1 THEN 1 ELSE 0 END) AS legal,
                   SUM(CASE WHEN valid = 0 THEN 1 ELSE 0 END) AS invalid
            FROM observations
            """
        ).fetchone()
        return {"total": int(row["total"]), "legal": int(row["legal"]), "invalid": int(row["invalid"])}

    def invalid_records(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """
            SELECT batch_id, obs_no, normal_text, damp_text, reason, input_seq
            FROM observations WHERE valid = 0
            ORDER BY batch_id, input_seq
        """
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        rows = self.conn.execute(sql).fetchall()
        return [dict(row) for row in rows]

    def state_fingerprint(self) -> dict[str, float]:
        return {bid: state["log_odds"] for bid, state in self.all_batch_states().items()}

    def revision_events(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM revision_events ORDER BY applied_at, rowid"
        ).fetchall()
        return [dict(row) for row in rows]
