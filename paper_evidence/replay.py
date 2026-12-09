"""One isolated end-to-end replay of the fixed synthetic corpus."""

from __future__ import annotations

import hashlib
import json
import resource
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import reference
from .core import load_jsonl_decimal
from .generate import generate_all
from .review import ReviewWorkflow
from .store import EvidenceStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data"
DEFAULT_REPORTS = ROOT / "reports"
THRESHOLD = "0.8"
ERROR_LIMIT = 1e-9
DURATION_LIMIT_SECONDS = 15.0
RSS_LIMIT_MIB = 192.0
ORDER_TOLERANCE = 1e-12
SCALE_TOLERANCE = 1e-10
REVISION_TOLERANCE = 1e-10


class Validation:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []

    def expect(self, name: str, condition: bool, detail: Any = "") -> None:
        record = {"name": name, "passed": bool(condition), "detail": detail}
        self.checks.append(record)
        if not condition:
            self.failures.append(record)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _audit_point(
    store: EvidenceStore,
    stage_id: str,
    batch_id: str,
    label: str,
    when_kind: str,
    state: dict[str, Any],
    ref: reference.ReferenceResult,
    phase: str | None = None,
    after_obs_no: str | int | None = None,
    after_input_seq: int | None = None,
) -> dict[str, Any]:
    engine_probability = float(state["probability"])
    error = abs(engine_probability - float(ref.probability))
    in_range = reference.in_reference_audit_range(ref.probability)
    stage = {
        "stage_id": stage_id,
        "batch_id": batch_id,
        "label": label,
        "when_kind": when_kind,
        "after_obs_no": str(after_obs_no) if after_obs_no is not None else None,
        "after_input_seq": after_input_seq,
        "engine_log_odds": state["log_odds"],
        "engine_probability": engine_probability,
        "reference_log_odds": reference.mp_to_json(ref.log_odds, 40),
        "reference_probability": reference.mp_to_json(ref.probability, 40),
        "abs_error": error,
        "in_audit_range": in_range,
        "evidence_count": state["legal_count"],
    }
    store.save_stage(stage)
    return {
        "stage_id": stage_id,
        "batch_id": batch_id,
        "label": label,
        "when_kind": when_kind,
        "phase": phase,
        "after_obs_no": stage["after_obs_no"],
        "after_input_seq": after_input_seq,
        "engine_probability": engine_probability,
        "reference_probability": stage["reference_probability"],
        "engine_log_odds": state["log_odds"],
        "reference_log_odds": stage["reference_log_odds"],
        "abs_error": error,
        "in_audit_range": bool(in_range),
        "evidence_count": state["legal_count"],
    }


def _load_json_rows(path: Path) -> list[dict[str, Any]]:
    return [row for _, row in load_jsonl_decimal(path)]


def _execute_review_script(wf: ReviewWorkflow, script: list[dict[str, Any]], validation: Validation) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for action in script:
        kind = action["action"]
        if kind == "open_round":
            wf.open_round(
                action["desk_id"], action["round_id"], int(action["capacity"]),
                round_no=2 if action["round_id"] == "R-A-2" else None,
            )
            outcome: dict[str, Any] = {"status": "round_opened", **action}
        else:
            outcome = wf.request_acceptance(
                action["batch_id"], action["desk_id"], action.get("round_id"), THRESHOLD
            )
            if kind == "accept":
                validation.expect(
                    f"review_accept_{action['batch_id']}_{action['round_id']}",
                    outcome["status"] == "accepted",
                    outcome,
                )
            elif kind == "accept_expect_waiting":
                expected_reason = action.get("reason")
                validation.expect(
                    f"review_waiting_{action['batch_id']}_{expected_reason}",
                    outcome["status"] == "waiting" and outcome.get("reason") == expected_reason,
                    outcome,
                )
            elif kind == "accept_expect_below":
                validation.expect(
                    f"review_below_{action['batch_id']}",
                    outcome["status"] == "below_threshold",
                    outcome,
                )
            elif kind == "replay_acceptance":
                validation.expect(
                    f"review_replay_duplicate_receipt_{action['batch_id']}",
                    outcome["status"] == "already_accepted"
                    and outcome.get("receipt", {}).get("receipt_id") is not None,
                    outcome,
                )
        actions.append({"action": kind, "spec": action, "outcome": outcome})
    return actions


def run_replay(
    run_index: int = 1,
    data_dir: str | Path | None = None,
    reports_dir: str | Path | None = None,
    state_dir: str | Path | None = None,
) -> dict[str, Any]:
    data_path = Path(data_dir) if data_dir else DEFAULT_DATA
    reports_path = Path(reports_dir) if reports_dir else DEFAULT_REPORTS
    reports_path.mkdir(parents=True, exist_ok=True)
    state_path = (
        Path(state_dir)
        if state_dir is not None
        else Path(tempfile.gettempdir()) / "paper-evidence"
    )
    state_path.mkdir(parents=True, exist_ok=True)

    readings_path = data_path / "readings.jsonl"
    reordered_path = data_path / "readings_reordered.jsonl"
    revisions_path = data_path / "revisions.jsonl"
    manifest_path = data_path / "manifest.json"
    if not manifest_path.exists():
        generate_all(data_path)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    started = time.perf_counter()
    run_id = f"repeat-{run_index}"
    # Hot SQLite state is kept on the local temporary filesystem.  In this
    # container /workspace is a virtiofs mount and indexed SQLite lookups there
    # are much slower; the JSON report under /workspace/reports remains the
    # durable, queryable end-to-end artifact.
    db_path = str(state_path / f"replay-run-{run_index}.sqlite")
    reorder_db_path = str(state_path / f"reorder-run-{run_index}.sqlite")

    store = EvidenceStore(db_path, run_id=run_id, reset=True)
    validation = Validation()
    reference_checks: list[dict[str, Any]] = []
    phase_times: dict[str, float] = {}
    phase_clock = started

    def mark_phase(name: str) -> None:
        nonlocal phase_clock
        now = time.perf_counter()
        phase_times[name] = now - phase_clock
        phase_clock = now

    try:
        checkpoint_map = {
            (cp["batch_id"], str(cp["obs_no"])): cp for cp in manifest["checkpoints"]
        }
        row_count = 0
        malformed = 0
        for seq, row in load_jsonl_decimal(readings_path):
            if "_parse_error" in row:
                malformed += 1
                continue
            row_count += 1
            result = store.ingest_parsed(row, seq)
            key = (result.batch_id, result.obs_no)
            cp = checkpoint_map.get(key)
            if cp is not None:
                state = store.prefix_state(result.batch_id, result.input_seq)
                ref = reference.reference_prefix_batch(
                    store.conn, result.batch_id, result.input_seq
                )
                check = _audit_point(
                    store,
                    cp["stage_id"],
                    cp["batch_id"],
                    cp["label"],
                    "ingest_checkpoint",
                    state,
                    ref,
                    phase=cp.get("phase"),
                    after_obs_no=cp["obs_no"],
                    after_input_seq=result.input_seq,
                )
                reference_checks.append(check)
        store.commit()
        mark_phase("primary_ingest_and_checkpoints")

        counts = store.counts()
        distinct_batch_count = store.conn.execute(
            "SELECT COUNT(DISTINCT batch_id) AS n FROM observations"
        ).fetchone()["n"]
        validation.expect("corpus_row_count_240000", row_count == 240000, {"row_count": row_count, "malformed": malformed})
        validation.expect("corpus_batch_count_64", distinct_batch_count == 64, {"batch_count": distinct_batch_count})
        validation.expect("registered_counts_exact", counts == {"total": 240000, "legal": 239488, "invalid": 512}, counts)

        # Full-file replay into the same ledger must be a no-op.
        _t = time.perf_counter()
        fingerprint_before = store.state_fingerprint()
        phase_times["idempotent_fingerprint_before"] = time.perf_counter() - _t
        replayed_rows = 0
        replay_actions: Counter[str] = Counter()
        _t = time.perf_counter()
        for seq, row in load_jsonl_decimal(readings_path):
            if "_parse_error" in row:
                continue
            result = store.ingest_parsed(row, seq)
            replayed_rows += 1
            replay_actions[result.action] += 1
        phase_times["idempotent_replay_loop"] = time.perf_counter() - _t
        store.commit()
        _t = time.perf_counter()
        fingerprint_after = store.state_fingerprint()
        phase_times["idempotent_fingerprint_after"] = time.perf_counter() - _t
        validation.expect(
            "same_observation_replay_idempotent",
            fingerprint_before == fingerprint_after and replayed_rows == 240000
            and replay_actions["replayed"] == 240000,
            {"replayed_rows": replayed_rows, "actions": dict(replay_actions)},
        )
        mark_phase("full_replay_idempotency")

        # Independent high-precision audit at every batch's original endpoint.
        original_final_checks: list[dict[str, Any]] = []
        for batch_id in sorted({r["batch_id"] for r in store.conn.execute(
            "SELECT DISTINCT batch_id FROM observations"
        ).fetchall()}):
            state = store.batch_state(batch_id)
            ref = reference.reference_current_batch(store.conn, batch_id)
            check = _audit_point(
                store,
                f"original-final-{batch_id}",
                batch_id,
                f"原始读数终态 {batch_id}",
                "original_final",
                state,
                ref,
                phase="original_final",
            )
            original_final_checks.append(check)
            reference_checks.append(check)
        mark_phase("original_full_reference_audit")

        revision_rows = _load_json_rows(revisions_path)
        revision_results: list[dict[str, Any]] = []
        revision_errors: list[float] = []
        for revision in revision_rows:
            before = store.batch_state(revision["batch_id"])
            applied = store.apply_revision(revision)
            after = store.batch_state(revision["batch_id"])
            item = {"revision": revision, "applied": applied,
                    "before_log_odds": before["log_odds"],
                    "after_log_odds": after["log_odds"]}
            if applied["action"] == "revised":
                expected = (
                    before["log_odds"]
                    - applied["old_log_odds_contribution"]
                    + applied["new_log_odds_contribution"]
                )
                recompute_error = abs(after["log_odds"] - expected)
                revision_errors.append(recompute_error)
                item["recompute_error"] = recompute_error
                validation.expect(
                    f"revision_old_contribution_removed_{revision['revision_id']}",
                    recompute_error <= REVISION_TOLERANCE
                    and applied["new_version"] == applied["old_version"] + 1,
                    item,
                )
            revision_results.append(item)

        # Re-applying the same revision stream must not change anything again.
        reapply_actions: list[str] = []
        for revision in revision_rows:
            again = store.apply_revision(revision)
            reapply_actions.append(again["action"])
        validation.expect(
            "revision_stream_replay_idempotent",
            all(action == "no_change" for action in reapply_actions)
            and len(reapply_actions) == len(revision_rows),
            {"actions": Counter(reapply_actions)},
        )

        post_revision_checks: list[dict[str, Any]] = []
        revised_batch_ids = sorted({str(revision["batch_id"]) for revision in revision_rows})
        for batch_id in revised_batch_ids:
            state = store.batch_state(batch_id)
            ref = reference.reference_current_batch(store.conn, batch_id)
            check = _audit_point(
                store,
                f"post-revision-final-{batch_id}",
                batch_id,
                f"修订后当前终态 {batch_id}",
                "post_revision_final",
                state,
                ref,
                phase="post_revision_final",
            )
            post_revision_checks.append(check)
            reference_checks.append(check)
        store.commit()
        mark_phase("revisions_and_revised_reference_audit")

        # Reordered copy plus same revisions: final credibility/disposition must match.
        reorder_store = EvidenceStore(reorder_db_path, run_id=f"{run_id}-reordered", reset=True)
        try:
            reordered_count = 0
            for seq, row in load_jsonl_decimal(reordered_path):
                if "_parse_error" in row:
                    continue
                reorder_store.ingest_parsed(row, seq)
                reordered_count += 1
            reorder_store.commit()
            for revision in revision_rows:
                reorder_store.apply_revision(revision)
            primary_states = store.all_batch_states()
            reordered_states = reorder_store.all_batch_states()
            order_diffs: list[dict[str, Any]] = []
            disposition_mismatches: list[str] = []
            max_order_p_diff = 0.0
            for batch_id in sorted(primary_states):
                p1 = primary_states[batch_id]["probability"]
                p2 = reordered_states[batch_id]["probability"]
                diff = abs(p1 - p2)
                max_order_p_diff = max(max_order_p_diff, diff)
                d1 = p1 >= float(THRESHOLD)
                d2 = p2 >= float(THRESHOLD)
                if d1 != d2:
                    disposition_mismatches.append(batch_id)
                order_diffs.append({
                    "batch_id": batch_id,
                    "primary_probability": p1,
                    "reordered_probability": p2,
                    "abs_diff": diff,
                    "primary_disposition": "recheck" if d1 else "normal",
                    "reordered_disposition": "recheck" if d2 else "normal",
                })
            validation.expect("reordered_row_count_240000", reordered_count == 240000, reordered_count)
            validation.expect(
                "order_invariant_probability",
                max_order_p_diff <= ORDER_TOLERANCE,
                {"max_abs_probability_diff": max_order_p_diff},
            )
            validation.expect(
                "order_invariant_disposition",
                not disposition_mismatches,
                {"mismatches": disposition_mismatches},
            )
        finally:
            reorder_store.close()
        mark_phase("reordered_ingest_and_order_compare")

        # Scenario invariants.
        b001 = store.batch_state("B001")
        b002 = store.batch_state("B002")
        b003 = store.batch_state("B003")
        b004 = store.batch_state("B004")
        b005 = store.batch_state("B005")
        b007 = store.batch_state("B007")
        b008 = store.batch_state("B008")
        b009 = store.batch_state("B009")
        b010 = store.batch_state("B010")
        b011 = store.batch_state("B011")
        b020 = store.batch_state("B020")
        b021 = store.batch_state("B021")

        scale_diff = abs(b003["probability"] - b004["probability"])
        cancel_error = abs(b007["probability"] - 0.5)
        validation.expect("exact_equal_supports_show_half", b005["probability"] == 0.5 and b005["log_odds"] == 0.0, b005)
        validation.expect("opposite_pair_cancellation_returns_half", cancel_error <= 1e-12, {"probability": b007["probability"], "abs_error": cancel_error})
        validation.expect(
            "common_scale_1e-280_preserves_conclusion",
            scale_diff <= SCALE_TOLERANCE and (b003["probability"] >= 0.8) == (b004["probability"] >= 0.8),
            {"B003": b003["probability"], "B004": b004["probability"], "abs_diff": scale_diff},
        )
        validation.expect("strong_damp_wins", b008["probability"] > 0.999999, b008)
        validation.expect("strong_normal_wins", b009["probability"] < 1e-6, b009)
        validation.expect(
            "threshold_low_side_below_line",
            b001["probability"] < 0.8 and abs(b001["probability"] - 0.79999999) < 1e-9,
            b001,
        )
        validation.expect(
            "threshold_high_side_above_line",
            b002["probability"] > 0.8 and abs(b002["probability"] - 0.80000001) < 1e-9,
            b002,
        )
        validation.expect("threshold_equal_included", abs(b010["probability"] - 0.8) < 1e-12 and b010["probability"] >= 0.8, b010)

        dup_b010 = store.conn.execute(
            "SELECT normal_text,damp_text,version FROM observations WHERE batch_id='B010' AND obs_no='DUP-001'"
        ).fetchone()
        dup_b011 = store.conn.execute(
            "SELECT normal_text,damp_text,version FROM observations WHERE batch_id='B011' AND obs_no='DUP-001'"
        ).fetchone()
        dup_b020 = store.conn.execute(
            "SELECT normal_text,damp_text,version FROM observations WHERE batch_id='B020' AND obs_no='DUP-002'"
        ).fetchone()
        dup_b021 = store.conn.execute(
            "SELECT normal_text,damp_text,version FROM observations WHERE batch_id='B021' AND obs_no='DUP-002'"
        ).fetchone()
        validation.expect(
            "duplicate_obs_numbers_are_batch_independent",
            dict(dup_b010)["normal_text"] == "1" and dict(dup_b010)["damp_text"] == "4"
            and dict(dup_b011)["version"] == 2 and dict(dup_b011)["damp_text"] == "1"
            and dict(dup_b020)["normal_text"] == "1" and dict(dup_b020)["damp_text"] == "4"
            and dict(dup_b021)["version"] == 2,
            {"DUP-001": [dict(dup_b010), dict(dup_b011)], "DUP-002": [dict(dup_b020), dict(dup_b021)]},
        )

        invalid_records = store.invalid_records()
        reason_counts = Counter(record["reason"] for record in invalid_records)
        expected_reason_counts = {
            "normal:missing": 64,
            "damp:missing": 64,
            "normal:non_positive": 128,
            "damp:non_positive": 128,
            "normal:non_finite": 64,
            "damp:non_finite": 64,
        }
        batch_count_state = store.all_batch_states()
        count_consistent = all(
            state["legal_count"] + state["invalid_count"] == state["registered_count"]
            for state in batch_count_state.values()
        )
        validation.expect(
            "invalid_rows_listed_and_isolated",
            len(invalid_records) == 512 and count_consistent
            and dict(reason_counts) == expected_reason_counts,
            {"invalid_count": len(invalid_records), "reason_counts": dict(reason_counts)},
        )

        stage_forward = store.get_stage("cp-cancel-forward-B007")
        stage_reverse = store.get_stage("cp-cancel-reverse-B007")
        validation.expect(
            "confirmed_stage_history_retrievable",
            stage_forward is not None and stage_reverse is not None
            and float(stage_reverse["engine_probability"]) == 0.5
            and float(stage_forward["engine_probability"]) < 1e-6,
            {"forward": stage_forward, "reverse": stage_reverse},
        )

        # Review workflow and receipt/quota scenario.
        wf = ReviewWorkflow(store, run_id=run_id)
        scenario = manifest["review_scenario"]
        desk_a = scenario["desk_a"]
        desk_b = scenario["desk_b"]
        wf.configure_desk(
            desk_a["desk_id"], "当班复检席 A：B001-B032", desk_a["scope_batches"],
            desk_a["round_1"]["round_id"], desk_a["round_1"]["capacity"], round_no=1,
        )
        wf.configure_desk(
            desk_b["desk_id"], "当班复检席 B：B033-B064", desk_b["scope_batches"],
            desk_b["round_1"]["round_id"], desk_b["round_1"]["capacity"], round_no=1,
        )
        all_evaluations = wf.register_all_demands(sorted(batch_count_state))
        eligible_batches = [e.batch_id for e in all_evaluations if e.meets_threshold]
        quota_before_dispatch = {
            row["round_id"]: row["remaining"] for row in wf.rounds()
        }
        validation.expect(
            "demand_registration_does_not_consume_quota",
            quota_before_dispatch == {"R-A-1": 3, "R-B-1": 10},
            quota_before_dispatch,
        )

        review_actions = _execute_review_script(wf, scenario["script"], validation)
        review_history = wf.history()
        mark_phase("review_workflow_script")

        receipts = wf.receipts()
        receipt_by_batch = {receipt["batch_id"]: receipt for receipt in receipts}
        expected_receipt_batches = {"B002", "B008", "B010", "B040", "B012"}
        validation.expect(
            "receipts_only_for_actually_accepted_batches",
            set(receipt_by_batch) == expected_receipt_batches
            and len(receipts) == len(expected_receipt_batches),
            {"receipts": receipts},
        )
        ra1 = [r["batch_id"] for r in wf.receipts("R-A-1")]
        ra2 = [r["batch_id"] for r in wf.receipts("R-A-2")]
        rb1 = [r["batch_id"] for r in wf.receipts("R-B-1")]
        validation.expect("round_A1_receipts", ra1 == ["B002", "B008", "B010"], ra1)
        validation.expect("round_A2_retry_same_B012_once", ra2 == ["B012"], ra2)
        validation.expect("round_B1_scope_receipt_B040", rb1 == ["B040"], rb1)
        b012_receipt_count = sum(1 for r in receipts if r["batch_id"] == "B012")
        validation.expect("B012_quota_deducted_exactly_once", b012_receipt_count == 1, b012_receipt_count)
        rounds_by_id = {r["round_id"]: r for r in wf.rounds()}
        validation.expect(
            "quota_remaining_after_script",
            rounds_by_id["R-A-1"]["remaining"] == 0
            and rounds_by_id["R-A-2"]["remaining"] == 0
            and rounds_by_id["R-B-1"]["remaining"] == 9,
            rounds_by_id,
        )
        validation.expect(
            "waiting_reason_queryable",
            wf.waiting_reason("B012") == "quota_full" and wf.waiting_reason("B014") == "quota_full",
            {"B012": wf.waiting_reason("B012"), "B014": wf.waiting_reason("B014")},
        )

        threshold_receipts: list[dict[str, Any]] = []
        for case in manifest["threshold_cases"]:
            evaluation = wf.evaluate(case["batch_id"])
            receipt = receipt_by_batch.get(case["batch_id"])
            threshold_receipts.append({
                **case,
                "engine_probability": evaluation.engine_probability,
                "reference_probability": evaluation.reference_probability,
                "meets_threshold": evaluation.meets_threshold,
                "engine_meets_threshold": evaluation.engine_meets,
                "receipt_id": receipt["receipt_id"] if receipt else None,
                "receipt_round_id": receipt["round_id"] if receipt else None,
            })
        validation.expect(
            "threshold_side_receipt_records",
            {r["batch_id"]: (r["receipt_id"] is not None) for r in threshold_receipts}
            == {"B001": False, "B002": True, "B010": True},
            threshold_receipts,
        )

        in_range_checks = [check for check in reference_checks if check["in_audit_range"]]
        max_error = max((check["abs_error"] for check in in_range_checks), default=0.0)
        before_long = [
            check for check in reference_checks
            if check.get("phase") == "pre_long" and check["in_audit_range"]
        ]
        after_long = [
            check for check in reference_checks
            if check.get("phase") in {"long_run_after", "post_long", "original_final", "post_revision_final"}
            and check["in_audit_range"]
        ]
        max_before = max((c["abs_error"] for c in before_long), default=0.0)
        max_after = max((c["abs_error"] for c in after_long), default=0.0)
        validation.expect(
            "high_precision_reference_error_within_1e-9",
            max_error <= ERROR_LIMIT,
            {"max_abs_error": max_error, "checks": len(in_range_checks)},
        )

        duration = time.perf_counter() - started
        peak_rss_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        metrics = {
            "run_index": run_index,
            "run_id": run_id,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "passed": not validation.failures,
            "duration_seconds": duration,
            "phase_times_seconds": phase_times,
            "peak_rss_mib": peak_rss_mib,
            "limits": {
                "max_duration_seconds": DURATION_LIMIT_SECONDS,
                "max_peak_rss_mib": RSS_LIMIT_MIB,
                "max_reference_abs_error": ERROR_LIMIT,
            },
            "input": {
                "readings": str(readings_path),
                "reordered": str(reordered_path),
                "revisions": str(revisions_path),
                "state_db": db_path,
                "reordered_state_db": reorder_db_path,
                "state_dir": str(state_path),
                "readings_sha256": _sha256(readings_path),
                "reordered_sha256": _sha256(reordered_path),
                "revision_count": len(revision_rows),
                **counts,
            },
            "reference_audit": {
                "total_checks": len(reference_checks),
                "in_range_checks": len(in_range_checks),
                "max_abs_error_in_range": max_error,
                "max_abs_error_before_long_replay": max_before,
                "max_abs_error_after_long_replay": max_after,
                "checks": reference_checks,
            },
            "invariants": validation.checks,
            "validation_failures": validation.failures,
            "order_invariance": {
                "max_abs_probability_diff": max_order_p_diff,
                "disposition_mismatches": disposition_mismatches,
                "batches": order_diffs,
            },
            "scenario_values": {
                "B001": b001, "B002": b002, "B003": b003, "B004": b004,
                "B005": b005, "B007": b007, "B008": b008, "B009": b009,
                "B010": b010, "B011": b011, "B020": b020, "B021": b021,
                "scale_abs_diff": scale_diff,
                "cancellation_abs_error": cancel_error,
                "eligible_batch_count": len(eligible_batches),
                "eligible_batches": eligible_batches,
            },
            "revisions": revision_results,
            "invalid": {
                "count_by_reason": dict(reason_counts),
                "records": invalid_records,
                "sample": invalid_records[:24],
            },
            "threshold_receipts": threshold_receipts,
            "review_actions": review_actions,
            "review_history": review_history,
        }
        report_path = reports_path / f"replay-run-{run_index}.json"
        report_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        metrics["report_path"] = str(report_path)

        if validation.failures:
            raise RuntimeError(
                f"replay {run_index} failed {len(validation.failures)} checks: "
                + json.dumps(validation.failures, ensure_ascii=False)
            )
        return metrics
    finally:
        store.close()
