"""Command-line entry points for generation, replay and history queries."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .generate import generate_all
from .replay import run_replay
from .review import ReviewWorkflow
from .store import EvidenceStore


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Paper evidence adjudication and recheck workflow")
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser("generate", help="generate the fixed local corpus")
    generate.add_argument("--output", default=None)

    replay = subparsers.add_parser("replay-once", help="run one isolated end-to-end replay")
    replay.add_argument("--run-index", type=int, default=1)
    replay.add_argument("--data-dir", default=None)
    replay.add_argument("--reports-dir", default=None)
    replay.add_argument("--state-dir", default=None)

    stage = subparsers.add_parser("query-stage", help="retrieve a confirmed stage snapshot")
    stage.add_argument("--db", required=True)
    stage.add_argument("--stage-id", required=True)

    batch = subparsers.add_parser("query-batch", help="recompute and show one batch current conclusion")
    batch.add_argument("--db", required=True)
    batch.add_argument("--batch-id", required=True)

    history = subparsers.add_parser("review-history", help="show desks, rounds, attempts and receipts")
    history.add_argument("--db", required=True)
    history.add_argument("--batch-id", default=None)

    invalid = subparsers.add_parser("invalid-list", help="list isolated invalid observations")
    invalid.add_argument("--db", required=True)
    invalid.add_argument("--limit", type=int, default=100)

    report_query = subparsers.add_parser(
        "query-report", help="query a persisted JSON replay report for stages/history"
    )
    report_query.add_argument("--report", required=True)
    report_query.add_argument("--stage-id", default=None)
    report_query.add_argument("--batch-id", default=None)
    report_query.add_argument("--review-history", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "generate":
        output = args.output or str(Path(__file__).resolve().parents[1] / "data")
        paths = generate_all(output)
        _print_json({name: str(path) for name, path in paths.items()})
        return 0

    if args.command == "replay-once":
        metrics = run_replay(
            run_index=args.run_index,
            data_dir=args.data_dir,
            reports_dir=args.reports_dir,
            state_dir=args.state_dir,
        )
        summary = {
            "run_index": metrics["run_index"],
            "passed": metrics["passed"],
            "duration_seconds": round(metrics["duration_seconds"], 4),
            "peak_rss_mib": round(metrics["peak_rss_mib"], 2),
            "max_reference_abs_error_in_range": metrics["reference_audit"][
                "max_abs_error_in_range"
            ],
            "max_before_long": metrics["reference_audit"]["max_abs_error_before_long_replay"],
            "max_after_long": metrics["reference_audit"]["max_abs_error_after_long_replay"],
            "report_path": metrics["report_path"],
        }
        _print_json(summary)
        return 0 if metrics["passed"] else 1

    if args.command == "query-stage":
        store = EvidenceStore(args.db, reset=False)
        try:
            stage = store.get_stage(args.stage_id)
            if stage is None:
                print(f"stage not found: {args.stage_id}", file=sys.stderr)
                return 2
            _print_json(stage)
        finally:
            store.close()
        return 0

    if args.command == "query-batch":
        store = EvidenceStore(args.db, reset=False)
        try:
            state = store.batch_state(args.batch_id)
            from . import reference

            ref = reference.reference_current_batch(store.conn, args.batch_id)
            _print_json({
                "batch_id": args.batch_id,
                "engine": state,
                "reference": {
                    "log_odds": reference.mp_to_json(ref.log_odds, 40),
                    "damp_probability": reference.mp_to_json(ref.probability, 40),
                    "evidence_count": ref.evidence_count,
                },
                "disposition": "recheck" if state["probability"] >= 0.8 else "normal",
            })
        finally:
            store.close()
        return 0

    if args.command == "review-history":
        store = EvidenceStore(args.db, reset=False)
        try:
            workflow = ReviewWorkflow(store, run_id="query")
            if args.batch_id:
                _print_json({
                    "attempts": workflow.attempts(args.batch_id),
                    "receipts": [r for r in workflow.receipts() if r["batch_id"] == args.batch_id],
                    "waiting_reason": workflow.waiting_reason(args.batch_id),
                })
            else:
                _print_json(workflow.history())
        finally:
            store.close()
        return 0

    if args.command == "invalid-list":
        store = EvidenceStore(args.db, reset=False)
        try:
            _print_json(store.invalid_records(limit=args.limit))
        finally:
            store.close()
        return 0

    if args.command == "query-report":
        report_path = Path(args.report)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if args.stage_id:
            matches = [
                check for check in report.get("reference_audit", {}).get("checks", [])
                if check.get("stage_id") == args.stage_id
            ]
            if not matches:
                print(f"stage not found in report: {args.stage_id}", file=sys.stderr)
                return 2
            _print_json(matches[0])
            return 0

        if args.review_history:
            history = report.get("review_history", {})
            if args.batch_id:
                _print_json({
                    "attempts": [
                        a for a in history.get("attempts", [])
                        if a.get("batch_id") == args.batch_id
                    ],
                    "receipts": [
                        r for r in history.get("receipts", [])
                        if r.get("batch_id") == args.batch_id
                    ],
                })
            else:
                _print_json(history)
            return 0

        if args.batch_id:
            batch_id = args.batch_id
            checks = report.get("reference_audit", {}).get("checks", [])
            latest_stage_id = f"post-revision-final-{batch_id}"
            latest = next((c for c in checks if c.get("stage_id") == latest_stage_id), None)
            if latest is None:
                latest = next(
                    (c for c in checks if c.get("stage_id") == f"original-final-{batch_id}"),
                    None,
                )
            order_entry = next(
                (b for b in report.get("order_invariance", {}).get("batches", [])
                 if b.get("batch_id") == batch_id),
                None,
            )
            threshold_case = next(
                (c for c in report.get("threshold_receipts", []) if c.get("batch_id") == batch_id),
                None,
            )
            _print_json({
                "batch_id": batch_id,
                "latest_audited_stage": latest,
                "reorder_comparison": order_entry,
                "threshold_review": threshold_case,
            })
            return 0

        _print_json({
            "report_path": str(report_path),
            "run_index": report.get("run_index"),
            "passed": report.get("passed"),
            "duration_seconds": report.get("duration_seconds"),
            "peak_rss_mib": report.get("peak_rss_mib"),
            "stage_count": len(report.get("reference_audit", {}).get("checks", [])),
            "receipt_count": len(report.get("review_history", {}).get("receipts", [])),
        })
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
