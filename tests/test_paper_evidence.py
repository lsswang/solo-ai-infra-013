from __future__ import annotations

import math
from decimal import Decimal

import pytest

from paper_evidence.core import (
    log_odds_contribution,
    parse_support,
    probability_from_log_odds,
)
from paper_evidence.reference import reference_from_pairs
from paper_evidence.review import ReviewWorkflow
from paper_evidence.store import EvidenceStore


def row(batch: str, obs: str | int, normal: str | None, damp: str | None) -> dict:
    data = {"batch_id": batch, "obs_no": obs}
    if normal is not None:
        data["normal_support"] = normal
    if damp is not None:
        data["damp_support"] = damp
    return data


def test_equal_support_and_common_scale_are_invariant():
    assert log_odds_contribution(Decimal("7"), Decimal("7")) == 0.0
    ordinary = log_odds_contribution(Decimal("2"), Decimal("1"))
    tiny = log_odds_contribution(Decimal("2E-280"), Decimal("1E-280"))
    assert ordinary == pytest.approx(-math.log(2), abs=1e-12)
    assert tiny == pytest.approx(ordinary, abs=1e-12)
    assert probability_from_log_odds(0.0) == 0.5


def test_opposite_equal_strength_pairs_cancel():
    contributions = [
        log_odds_contribution(Decimal("2"), Decimal("1")),
        log_odds_contribution(Decimal("1"), Decimal("2")),
    ]
    assert math.fsum(contributions) == pytest.approx(0.0, abs=1e-12)
    ref = reference_from_pairs([("2", "1"), ("1", "2")])
    assert float(ref.probability) == pytest.approx(0.5, abs=1e-70)


@pytest.mark.parametrize(
    "value,reason",
    [
        (None, "missing"),
        ("", "missing"),
        ("0", "non_positive"),
        ("-1", "non_positive"),
        ("NaN", "non_finite"),
        ("Infinity", "non_finite"),
        ("-Infinity", "non_finite"),
        ("not-a-number", "unparseable"),
    ],
)
def test_invalid_supports_are_classified(value, reason):
    parsed = parse_support(value)
    assert parsed.valid is False
    assert parsed.reason == reason


def test_registration_replay_revision_and_invalid_isolation():
    store = EvidenceStore(":memory:", run_id="unit")
    try:
        first = store.ingest_parsed(row("B1", 1, "1", "2"), 1)
        assert first.action == "ingested" and first.valid is True
        state = store.batch_state("B1")
        assert state["probability"] == pytest.approx(2 / 3, abs=1e-12)

        replay = store.ingest_parsed(row("B1", 1, "1", "2"), 2)
        assert replay.action == "replayed"
        assert store.state_fingerprint()["B1"] == state["log_odds"]
        assert store.counts() == {"total": 1, "legal": 1, "invalid": 0}

        invalid = store.ingest_parsed(row("B1", 2, "0", "3"), 3)
        assert invalid.valid is False and invalid.reason.startswith("normal:non_positive")
        assert store.counts() == {"total": 2, "legal": 1, "invalid": 1}
        assert store.batch_state("B1")["log_odds"] == state["log_odds"]

        revised = store.apply_revision({
            "revision_id": "R1", "batch_id": "B1", "obs_no": 1,
            "normal_support": "4", "damp_support": "1",
        })
        assert revised["action"] == "revised"
        assert revised["new_version"] == 2
        revised_state = store.batch_state("B1")
        assert revised_state["probability"] == pytest.approx(0.2, abs=1e-12)

        again = store.apply_revision({
            "revision_id": "R1", "batch_id": "B1", "obs_no": 1,
            "normal_support": "4", "damp_support": "1",
        })
        assert again["action"] == "no_change"
        assert store.batch_state("B1")["log_odds"] == revised_state["log_odds"]

        versions = store.conn.execute(
            "SELECT version, action FROM observation_versions WHERE batch_id='B1' AND obs_no=1 ORDER BY version"
        ).fetchall()
        assert [(r["version"], r["action"]) for r in versions] == [(1, "ingest"), (2, "revision")]
        events = store.revision_events()
        assert len(events) == 1 and events[0]["old_log_ratio"] != events[0]["new_log_ratio"]
    finally:
        store.close()


def test_reorder_and_revision_do_not_change_final_result():
    rows = [
        row("B1", 1, "2", "1"),
        row("B1", 2, "1", "3"),
        row("B1", 3, "1.25", "1"),
        row("B1", 4, "1", "1.25"),
        row("B2", 1, "1", "4"),
    ]
    rev = {"revision_id": "R", "batch_id": "B1", "obs_no": 2, "normal_support": "1", "damp_support": "2"}

    def build(order):
        store = EvidenceStore(":memory:", run_id="order")
        try:
            for seq, item in enumerate(order, 1):
                store.ingest_parsed(item, seq)
            store.commit()
            store.apply_revision(rev)
            return store.all_batch_states()
        finally:
            store.close()

    import random

    shuffled = rows.copy()
    random.Random(123).shuffle(shuffled)
    a = build(rows)
    b = build(shuffled)
    for batch_id in a:
        assert a[batch_id]["probability"] == pytest.approx(b[batch_id]["probability"], abs=1e-12)


def test_review_desk_scope_quota_wait_retry_and_single_receipt():
    store = EvidenceStore(":memory:", run_id="review-unit")
    try:
        store.ingest_parsed(row("B1", 1, "1", "4"), 1)  # p=0.8 equality
        store.ingest_parsed(row("B2", 1, "1", "9"), 2)  # p=0.9 outside desk scope
        store.ingest_parsed(row("B3", 1, "1", "4"), 3)  # p=0.8, waits for quota
        store.ingest_parsed(row("B4", 1, "4", "1"), 4)  # p=0.2 below line
        store.commit()

        wf = ReviewWorkflow(store, run_id="unit-review")
        wf.configure_desk(
            "D1", "unit desk", ["B1", "B3", "B4"],
            "R1", capacity=1, round_no=1,
        )

        first = wf.request_acceptance("B1", "D1", "R1")
        assert first["status"] == "accepted"
        assert first["receipt"]["batch_id"] == "B1"
        assert wf.rounds()[0]["remaining"] == 0

        outside = wf.request_acceptance("B2", "D1", "R1")
        assert outside["status"] == "waiting" and outside["reason"] == "out_of_scope"

        full = wf.request_acceptance("B3", "D1", "R1")
        assert full["status"] == "waiting" and full["reason"] == "quota_full"
        assert wf.waiting_reason("B3") == "quota_full"
        assert wf.receipts() == wf.receipts()  # no B3 receipt yet
        assert all(r["batch_id"] != "B3" for r in wf.receipts())

        below = wf.request_acceptance("B4", "D1", "R1")
        assert below["status"] == "below_threshold" and below["receipt"] is None

        wf.open_round("D1", "R2", capacity=1, round_no=2)
        retry = wf.request_acceptance("B3", "D1", "R2")
        assert retry["status"] == "accepted"
        duplicate = wf.request_acceptance("B3", "D1", "R2")
        assert duplicate["status"] == "already_accepted"

        b3_receipts = [r for r in wf.receipts() if r["batch_id"] == "B3"]
        assert len(b3_receipts) == 1 and b3_receipts[0]["round_id"] == "R2"
        rounds = {r["round_id"]: r for r in wf.rounds()}
        assert rounds["R1"]["remaining"] == 0 and rounds["R2"]["remaining"] == 0
        assert [r["batch_id"] for r in wf.receipts()] == ["B1", "B3"]

        history = wf.history()
        assert len(history["rounds"]) == 2
        assert any(a["result"] == "waiting_quota_full" and a["batch_id"] == "B3" for a in history["attempts"])
        assert any(a["result"] == "waiting_out_of_scope" and a["batch_id"] == "B2" for a in history["attempts"])
    finally:
        store.close()
