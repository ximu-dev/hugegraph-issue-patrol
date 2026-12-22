"""Check the frozen Demo labels, re-import and non-destructive simulation."""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from patrol.cli import main
from patrol.dataset import import_gold_from_csv, load_dataset_jsonl
from patrol.evaluator import check_dataset_integrity


def test_demo_import_roundtrip(tmp_path: Path) -> None:
    dest = tmp_path / "demo.jsonl"
    csv_path = Path("data/annotation_sheet.csv")
    counts = import_gold_from_csv(Path("data/demo_snapshots.jsonl"), csv_path, dest)
    assert counts == (30, 24, 6)
    samples = load_dataset_jsonl(dest)
    assert samples == load_dataset_jsonl(Path("data/demo.jsonl"))
    assert not check_dataset_integrity(samples)
    with csv_path.open(encoding="utf-8-sig", newline="") as data:
        records = list(csv.DictReader(data))
    assert len({r["snapshot_id"] for r in records}) == len(records) == len(samples)
    assert all(r["annotation_method"] == "ai_assisted" for r in records)
    assert Counter(r["gold_status"] for r in records) == {
        "VALID": 11, "NEEDS_INFO": 6, "LIKELY_FIXED": 7, "": 6
    }
    for sample in samples:
        g = sample.gold
        assert g is not None and g.split == "demo"
        assert g.snapshot_id == sample.snapshot.snapshot_id
        assert g.issue_number == sample.snapshot.issue_number
        if g.disputed:
            assert g.gold_status is None and g.review_status == "excluded" and g.exclude_reason
        else:
            assert g.review_status == "draft" and g.annotation_reason
        if g.gold_good_first_issue is not None:
            assert g.gold_status == "VALID"


def test_simulation_respects_existing_files(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    note = state / "keep.txt"
    note.write_text("keep", encoding="utf-8")
    for flags in ([], ["--reset-state"]):
        args = ["simulate-feedback", "--state-dir", str(state),
                "--output", str(tmp_path / "out.md"), "--cache-dir", str(tmp_path / "cache")]
        assert main(args + flags) == 0
        assert note.read_text(encoding="utf-8") == "keep"
    assert len(list(state.glob("run-*/active_state.json"))) == 2


def test_sample_collection_protects_existing_annotations(tmp_path: Path) -> None:
    data = tmp_path / "saved.csv"
    data.write_text("retained", encoding="utf-8")
    args = ["collect-samples", "--output-snapshots", str(tmp_path / "samples.jsonl"),
            "--output-csv", str(data)]
    assert main(args) == 2
    assert data.read_text(encoding="utf-8") == "retained"
    assert not (tmp_path / "samples.jsonl").exists()
