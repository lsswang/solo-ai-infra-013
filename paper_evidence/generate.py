"""Generate the fixed 64-batch / 240,000-reading local synthetic corpus.

The generator is deterministic.  It also writes a permuted copy for the
arrival-order invariance replay and a small revision stream.
"""

from __future__ import annotations

import json
import random
from decimal import Decimal
from pathlib import Path
from typing import Any

SEED = 20261209
BATCH_COUNT = 64
ROWS_PER_BATCH = 3750
TOTAL_ROWS = BATCH_COUNT * ROWS_PER_BATCH

# Eight invalid rows are concentrated in each batch's neutral tail so the
# dedicated 1,800-vs-1,800 cancellation run keeps exact paired counts.
INVALID_SLOTS = (3602, 3611, 3620, 3631, 3644, 3658, 3677, 3701)
INVALID_SET = set(INVALID_SLOTS)
INVALID_KINDS = (
    "invalid_missing_normal",
    "invalid_missing_damp",
    "invalid_normal_zero",
    "invalid_damp_negative",
    "invalid_normal_nan",
    "invalid_damp_infinity",
    "invalid_normal_negative",
    "invalid_damp_zero",
)

RANDOM_PAIRS = (
    ("1", "1"),
    ("1", "1"),
    ("2", "1"),
    ("1", "2"),
    ("3", "2"),
    ("2", "3"),
    ("5", "4"),
    ("4", "5"),
    ("10", "9"),
    ("9", "10"),
    ("1.25", "1"),
    ("1", "1.25"),
    ("1.5", "1"),
    ("1", "1.5"),
    ("4", "3"),
    ("3", "4"),
    ("0.8", "1"),
    ("1", "0.8"),
)

# Pin revision targets to a known old value so every revision stream event
# visibly replaces a distinct current contribution.
REVISION_TARGET_OVERRIDES = {
    15: [(100, "1", "1")],
    16: [(200, "1", "1")],
    17: [(300, "1", "1")],
    18: [(400, "1", "1")],
    19: [(500, "1", "1")],
    22: [(600, "1", "1")],
    23: [(700, "1", "1")],
    24: [(800, "1", "1")],
    30: [(900, "1", "1")],
    40: [(1000, "1", "1")],
}

# Each two-row group is the same strength in opposite directions.
SCALE_PAIRS = (
    ("2", "1"),
    ("1", "2"),
    ("3", "1"),
    ("1", "3"),
    ("1.5", "1"),
    ("1", "1.5"),
    ("1.25", "1"),
    ("1", "1.25"),
)
SCALE_REPEATS = 450  # 8 * 450 = 3600 directional/paired rows
TINY_SCALE = Decimal("1E-280")


def batch_id(index: int) -> str:
    return f"B{index:03d}"


def reading_row(
    batch: str,
    obs_no: int | str,
    normal: Any,
    damp: Any,
    scenario: str,
) -> dict[str, Any]:
    return {
        "batch_id": batch,
        "obs_no": obs_no,
        "normal_support": str(normal),
        "damp_support": str(damp),
        "scenario": scenario,
    }


def invalid_row(batch: str, slot: int, kind: str) -> dict[str, Any]:
    row: dict[str, Any] = {"batch_id": batch, "obs_no": slot, "scenario": kind}
    if kind == "invalid_missing_normal":
        row["damp_support"] = "1.25"
    elif kind == "invalid_missing_damp":
        row["normal_support"] = "1.25"
    elif kind == "invalid_normal_zero":
        row["normal_support"] = "0"
        row["damp_support"] = "2"
    elif kind == "invalid_damp_negative":
        row["normal_support"] = "2"
        row["damp_support"] = "-0.5"
    elif kind == "invalid_normal_nan":
        row["normal_support"] = "NaN"
        row["damp_support"] = "2"
    elif kind == "invalid_damp_infinity":
        row["normal_support"] = "2"
        row["damp_support"] = "Infinity"
    elif kind == "invalid_normal_negative":
        row["normal_support"] = "-3.0"
        row["damp_support"] = "1"
    elif kind == "invalid_damp_zero":
        row["normal_support"] = "1"
        row["damp_support"] = "0"
    return row


def is_invalid(row: dict[str, Any]) -> bool:
    return str(row.get("scenario", "")).startswith("invalid_")


def neutral_tail(rows: list[dict[str, Any]], batch: str, start_slot: int = 3601) -> None:
    for slot in range(start_slot, ROWS_PER_BATCH + 1):
        index = slot - 1
        if is_invalid(rows[index]):
            continue
        rows[index] = reading_row(batch, slot, "1", "1", "controlled_neutral")


def build_batch(index: int) -> list[dict[str, Any]]:
    batch = batch_id(index)
    rng = random.Random(SEED + index * 1009)
    rows: list[dict[str, Any]] = []

    for slot in range(1, ROWS_PER_BATCH + 1):
        if slot in INVALID_SET:
            kind = INVALID_KINDS[INVALID_SLOTS.index(slot)]
            rows.append(invalid_row(batch, slot, kind))
            continue
        normal, damp = rng.choice(RANDOM_PAIRS)
        rows.append(reading_row(batch, slot, normal, damp, "random_mixed"))

    if index == 1:
        # p = 79,999,999 / (79,999,999 + 20,000,001) = 0.79999999.
        rows[0] = reading_row(
            batch, 1, "20000001", "79999999", "threshold_low_distance_1e-8"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(
                    batch, slot, "1E-280", "1E-280", "tiny_equal_neutral"
                )

    elif index == 2:
        # p = 80,000,001 / (80,000,001 + 19,999,999) = 0.80000001.
        rows[0] = reading_row(
            batch, 1, "19999999", "80000001", "threshold_high_distance_1e-8"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(
                    batch, slot, "1E-280", "1E-280", "tiny_equal_neutral"
                )

    elif index == 3:
        sequence = SCALE_PAIRS * SCALE_REPEATS
        for offset, (normal, damp) in enumerate(sequence):
            slot = offset + 1
            rows[slot - 1] = reading_row(
                batch, slot, normal, damp, "scale_block_ordinary_unit"
            )
        neutral_tail(rows, batch)

    elif index == 4:
        sequence = SCALE_PAIRS * SCALE_REPEATS
        for offset, (normal, damp) in enumerate(sequence):
            slot = offset + 1
            scaled_normal = Decimal(normal) * TINY_SCALE
            scaled_damp = Decimal(damp) * TINY_SCALE
            rows[slot - 1] = reading_row(
                batch, slot, scaled_normal, scaled_damp, "scale_block_1e-280_unit"
            )
        for slot in range(3601, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(
                    batch, slot, TINY_SCALE, TINY_SCALE, "tiny_equal_neutral"
                )

    elif index == 5:
        for slot in range(1, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(
                    batch, slot, "42.5", "42.5", "exact_equal_supports"
                )

    elif index == 7:
        for slot in range(1, 1801):
            rows[slot - 1] = reading_row(
                batch, slot, "2", "1", "long_same_direction_normal"
            )
        for slot in range(1801, 3601):
            rows[slot - 1] = reading_row(
                batch, slot, "1", "2", "long_reverse_damp_cancel"
            )
        neutral_tail(rows, batch)

    elif index == 8:
        for slot in range(1, 3601):
            rows[slot - 1] = reading_row(
                batch, slot, "1", "1.25", "strong_damp_run"
            )
        neutral_tail(rows, batch)

    elif index == 9:
        for slot in range(1, 3601):
            rows[slot - 1] = reading_row(
                batch, slot, "1.25", "1", "strong_normal_run"
            )
        neutral_tail(rows, batch)

    elif index == 10:
        rows[0] = reading_row(
            batch, "DUP-001", "1", "4", "exact_threshold_duplicate_id_a"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 11:
        rows[0] = reading_row(
            batch, "DUP-001", "4", "1", "same_duplicate_id_other_batch"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 12:
        rows[0] = reading_row(
            batch, 1, "2", "9", "waiting_quota_case_p_0_8181818"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 14:
        rows[0] = reading_row(
            batch, 1, "1", "5", "second_waiting_case_p_0_8333333"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 20:
        rows[0] = reading_row(
            batch, "DUP-002", "1", "4", "exact_threshold_duplicate_id_b_a"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 21:
        rows[0] = reading_row(
            batch, "DUP-002", "4", "1", "same_duplicate_id_b_other_batch"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    elif index == 40:
        rows[0] = reading_row(
            batch, 1, "1", "6", "outside_desk_a_scope_accepted_by_desk_b"
        )
        for slot in range(2, ROWS_PER_BATCH + 1):
            if not is_invalid(rows[slot - 1]):
                rows[slot - 1] = reading_row(batch, slot, "1", "1", "controlled_neutral")

    for slot, normal, damp in REVISION_TARGET_OVERRIDES.get(index, []):
        rows[slot - 1] = reading_row(
            batch, slot, normal, damp, "revision_target_known_old_value"
        )

    return rows


REVISIONS = [
    {"revision_id": "REV-0001", "batch_id": "B015", "obs_no": 100,
     "normal_support": "2", "damp_support": "1", "reason": "replace_random_with_known_normal_evidence"},
    {"revision_id": "REV-0002", "batch_id": "B016", "obs_no": 200,
     "normal_support": "1", "damp_support": "2", "reason": "replace_random_with_known_damp_evidence"},
    {"revision_id": "REV-0003", "batch_id": "B017", "obs_no": 300,
     "normal_support": "3", "damp_support": "1", "reason": "revision_old_contribution_must_disappear"},
    {"revision_id": "REV-0004", "batch_id": "B018", "obs_no": 400,
     "normal_support": "1", "damp_support": "3", "reason": "revision_old_contribution_must_disappear"},
    {"revision_id": "REV-0005", "batch_id": "B019", "obs_no": 500,
     "normal_support": "1.25", "damp_support": "1", "reason": "decimal_revision"},
    {"revision_id": "REV-0006", "batch_id": "B022", "obs_no": 600,
     "normal_support": "1", "damp_support": "1.25", "reason": "decimal_revision"},
    {"revision_id": "REV-0007", "batch_id": "B023", "obs_no": 700,
     "normal_support": "5", "damp_support": "4", "reason": "ratio_revision"},
    {"revision_id": "REV-0008", "batch_id": "B024", "obs_no": 800,
     "normal_support": "4", "damp_support": "5", "reason": "ratio_revision"},
    {"revision_id": "REV-0009", "batch_id": "B030", "obs_no": 900,
     "normal_support": "10", "damp_support": "9", "reason": "ratio_revision"},
    {"revision_id": "REV-0010", "batch_id": "B040", "obs_no": 1000,
     "normal_support": "9", "damp_support": "10", "reason": "small_post_review_scope_batch_revision"},
    {"revision_id": "REV-DUP1-B011", "batch_id": "B011", "obs_no": "DUP-001",
     "normal_support": "1", "damp_support": "1", "reason": "revise_cross_batch_duplicate_to_balanced"},
    {"revision_id": "REV-DUP2-B021", "batch_id": "B021", "obs_no": "DUP-002",
     "normal_support": "1", "damp_support": "1", "reason": "revise_cross_batch_duplicate_to_balanced"},
]

CHECKPOINTS = [
    {"stage_id": "cp-threshold-low-B001", "batch_id": "B001", "obs_no": 1,
     "label": "低侧阈值参考 0.79999999", "phase": "pre_long"},
    {"stage_id": "cp-threshold-high-B002", "batch_id": "B002", "obs_no": 1,
     "label": "高侧阈值参考 0.80000001", "phase": "pre_long"},
    {"stage_id": "cp-scale-B003-first", "batch_id": "B003", "obs_no": 1,
     "label": "普通单位尺度序列首笔", "phase": "pre_long"},
    {"stage_id": "cp-scale-B004-first", "batch_id": "B004", "obs_no": 1,
     "label": "1e-280单位尺度序列首笔", "phase": "pre_long"},
    {"stage_id": "cp-mixed-B015-slot50", "batch_id": "B015", "obs_no": 50,
     "label": "随机混合批次早期阶段（位于长抵消批次之后）", "phase": "post_long"},
    {"stage_id": "cp-cancel-forward-B007", "batch_id": "B007", "obs_no": 1800,
     "label": "长串同向1800笔后", "phase": "long_run_mid"},
    {"stage_id": "cp-cancel-reverse-B007", "batch_id": "B007", "obs_no": 3600,
     "label": "反向等强1800笔抵消后", "phase": "long_run_after"},
    {"stage_id": "cp-dup-B010-DUP001", "batch_id": "B010", "obs_no": "DUP-001",
     "label": "跨批重复号 DUP-001 在 B010", "phase": "post_long"},
    {"stage_id": "cp-dup-B011-DUP001", "batch_id": "B011", "obs_no": "DUP-001",
     "label": "跨批重复号 DUP-001 在 B011", "phase": "post_long"},
    {"stage_id": "cp-strong-damp-B008-slot100", "batch_id": "B008", "obs_no": 100,
     "label": "强受潮证据早期", "phase": "post_long"},
]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
            handle.write("\n")


def generate_all(data_dir: str | Path) -> dict[str, Path]:
    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)

    batch_rows: list[list[dict[str, Any]]] = []
    all_rows: list[dict[str, Any]] = []
    invalid_count = 0
    for index in range(1, BATCH_COUNT + 1):
        rows = build_batch(index)
        if len(rows) != ROWS_PER_BATCH:
            raise AssertionError((batch_id(index), len(rows)))
        invalid_count += sum(is_invalid(row) for row in rows)
        batch_rows.append(rows)
        all_rows.extend(rows)

    if len(all_rows) != TOTAL_ROWS:
        raise AssertionError(f"total rows {len(all_rows)} != {TOTAL_ROWS}")
    if invalid_count != BATCH_COUNT * len(INVALID_SLOTS):
        raise AssertionError(f"invalid count {invalid_count}")

    primary_path = data_path / "readings.jsonl"
    reordered_path = data_path / "readings_reordered.jsonl"
    revisions_path = data_path / "revisions.jsonl"
    manifest_path = data_path / "manifest.json"

    write_jsonl(primary_path, all_rows)

    reordered: list[dict[str, Any]] = []
    reorder_rng = random.Random(SEED + 90909)
    for rows in batch_rows:
        permuted = rows.copy()
        reorder_rng.shuffle(permuted)
        reordered.extend(permuted)
    if len(reordered) != TOTAL_ROWS:
        raise AssertionError("reordered row count mismatch")
    write_jsonl(reordered_path, reordered)
    write_jsonl(revisions_path, REVISIONS)

    manifest = {
        "seed": SEED,
        "batch_count": BATCH_COUNT,
        "rows_per_batch": ROWS_PER_BATCH,
        "total_readings": TOTAL_ROWS,
        "invalid_rows": invalid_count,
        "legal_rows_before_revisions": TOTAL_ROWS - invalid_count,
        "input_key": ["batch_id", "obs_no"],
        "threshold": 0.8,
        "threshold_distance_requirement": "strictly greater than 5e-9",
        "threshold_cases": [
            {"batch_id": "B001", "stage_id": "cp-threshold-low-B001",
             "expected_probability": "0.79999999", "side": "below",
             "distance_from_0.8": "1e-8", "receipt_expected": False},
            {"batch_id": "B002", "stage_id": "cp-threshold-high-B002",
             "expected_probability": "0.80000001", "side": "above",
             "distance_from_0.8": "1e-8", "receipt_expected": True},
            {"batch_id": "B010", "stage_id": "cp-dup-B010-DUP001",
             "expected_probability": "0.8", "side": "equal",
             "distance_from_0.8": "0", "receipt_expected": True},
        ],
        "scale_invariance": {
            "ordinary_batch": "B003",
            "tiny_unit_batch": "B004",
            "common_multiplier": "1E-280",
        },
        "cancellation": {
            "batch_id": "B007",
            "same_direction_count": 1800,
            "reverse_equal_strength_count": 1800,
            "expected_final_probability": "0.5",
        },
        "duplicate_cross_batch_ids": [
            {"obs_no": "DUP-001", "batches": ["B010", "B011"]},
            {"obs_no": "DUP-002", "batches": ["B020", "B021"]},
        ],
        "checkpoints": CHECKPOINTS,
        "revisions_file": "revisions.jsonl",
        "revision_count": len(REVISIONS),
        "review_scenario": {
            "desk_a": {"desk_id": "DESK-A", "scope_batches": [f"B{i:03d}" for i in range(1, 33)],
                       "round_1": {"round_id": "R-A-1", "capacity": 3},
                       "round_2": {"round_id": "R-A-2", "capacity": 1}},
            "desk_b": {"desk_id": "DESK-B", "scope_batches": [f"B{i:03d}" for i in range(33, 65)],
                       "round_1": {"round_id": "R-B-1", "capacity": 10}},
            "script": [
                {"action": "accept", "batch_id": "B002", "desk_id": "DESK-A", "round_id": "R-A-1"},
                {"action": "accept", "batch_id": "B008", "desk_id": "DESK-A", "round_id": "R-A-1"},
                {"action": "accept", "batch_id": "B010", "desk_id": "DESK-A", "round_id": "R-A-1"},
                {"action": "accept_expect_waiting", "batch_id": "B012", "desk_id": "DESK-A", "round_id": "R-A-1", "reason": "quota_full"},
                {"action": "accept_expect_waiting", "batch_id": "B014", "desk_id": "DESK-A", "round_id": "R-A-1", "reason": "quota_full"},
                {"action": "accept_expect_waiting", "batch_id": "B040", "desk_id": "DESK-A", "round_id": "R-A-1", "reason": "out_of_scope"},
                {"action": "accept", "batch_id": "B040", "desk_id": "DESK-B", "round_id": "R-B-1"},
                {"action": "open_round", "desk_id": "DESK-A", "round_id": "R-A-2", "capacity": 1},
                {"action": "accept", "batch_id": "B012", "desk_id": "DESK-A", "round_id": "R-A-2"},
                {"action": "replay_acceptance", "batch_id": "B012", "desk_id": "DESK-A", "round_id": "R-A-2"},
                {"action": "accept_expect_waiting", "batch_id": "B014", "desk_id": "DESK-A", "round_id": "R-A-2", "reason": "quota_full"},
                {"action": "accept_expect_below", "batch_id": "B001", "desk_id": "DESK-A", "round_id": "R-A-1"},
            ],
        },
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "readings": primary_path,
        "reordered": reordered_path,
        "revisions": revisions_path,
        "manifest": manifest_path,
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Generate the paper-evidence synthetic corpus")
    parser.add_argument("--output", default=str(Path(__file__).resolve().parents[1] / "data"))
    args = parser.parse_args()
    paths = generate_all(args.output)
    for name, path in paths.items():
        print(f"{name}: {path}")


if __name__ == "__main__":
    main()
