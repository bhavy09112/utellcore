"""Fast tests for the real-world OOD benchmark: the record generator, the case-type ground truth, and a 3-image smoke run.
The FULL OOD run is deliberately NOT in pytest (about 3 minutes of OCR): `uv run --extra docs python eval/run_ood_benchmark.py`."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OOD = ROOT / "eval" / "ood_dataset"
sys.path.insert(0, str(OOD))
sys.path.insert(0, str(ROOT / "eval"))
import make_records  # noqa: E402
import run_ood_benchmark as bench  # noqa: E402

TR = json.loads((OOD / "transcriptions.json").read_text(encoding="utf-8"))
TRI = {Path(x["file"]).stem: x for x in TR}


@pytest.fixture(scope="module")
def gen(tmp_path_factory):
    out = tmp_path_factory.mktemp("ood_records")
    summary = make_records.generate(out)
    return out, summary, json.loads((out / "cases.json").read_text(encoding="utf-8"))


def test_counts_and_types(gen):
    _, summary, data = gen
    assert summary["assets"] == len(make_records.MATCH) + len(make_records.MISMATCH) == 12
    types = summary["types"]
    assert types == {"HARD": 4, "MATCH": 7, "MISMATCH": 5, "SLIP_NOPO": 12, "SLIP_PO": 2, "UNLISTED": 4}
    assert len(data["cases"]) == 34 == len(TR)


def test_every_image_has_exactly_one_case_and_it_exists(gen):
    _, _, data = gen
    imgs = [c["image"] for c in data["cases"]]
    assert len(imgs) == len(set(imgs))
    assert sorted(imgs) == sorted(x["file"] for x in TR)
    for c in data["cases"]:
        assert (OOD / c["image"]).exists(), f"{c['image']} missing from the checkout"


def test_assets_come_from_transcription_and_nothing_is_null_filled(gen):
    out, _, data = gen
    rows = list(csv.DictReader(open(out / "ood_equipment_list.csv", encoding="utf-8")))
    by_tag = {r["Equip ID"]: r for r in rows}
    assert len(rows) == 12
    for a in data["assets"]:
        f = TRI[a["npid"]]["fields"]
        assert f["model"] and f["serial"], "an asset needs a legible model AND a serial in the transcription"
        r = by_tag[a["tag"]]
        if a["perturbation"] is None or a["perturbation"]["field"] != "serial":
            assert r["Serial No"] == f["serial"]
        if a["perturbation"] is None or a["perturbation"]["field"] != "model":
            assert r["Engineering Model"] == make_records.MODEL_RECORD.get(a["npid"], f["model"])
        if f["manufacturer"] is None:                       # null in the transcription stays blank in the record
            assert r["Make"] == ""
        if f.get("hz") is None:
            assert a["freq_hz"] is None
    blob = "".join(p.read_text(encoding="utf-8") for p in out.glob("*.csv")) + (out / "ood_submittal_log.json").read_text(encoding="utf-8")
    for bad in ("None", "null", "NaN", "N/A", "TBD"):
        assert bad not in blob.replace("null_", ""), f"placeholder {bad!r} leaked into the records"


def test_mismatch_records_differ_exactly_where_declared(gen):
    _, _, data = gen
    assets = {a["npid"]: a for a in data["assets"]}
    for c in data["cases"]:
        if c["type"] != "MISMATCH":
            continue
        a, pt = assets[c["id"].removeprefix("OOD-")], c["mismatch"]
        assert pt["plate_value"] != pt["record_value"]
        field = pt["field"]
        assert a[field] == pt["record_value"]
        # serial perturbation must not be an OCR look-alike swap (that would be a repair, not a discrepancy)
        if field == "serial":
            from siteproof.util import confusable_key
            assert confusable_key(pt["plate_value"]) != confusable_key(pt["record_value"])


def test_unlisted_and_hard_plates_are_in_no_record(gen):
    out, _, data = gen
    blob = "".join(p.read_text(encoding="utf-8") for p in [*out.glob("*.csv"), *out.glob("ood_submittal_log.json")]).upper()
    for c in data["cases"]:
        if c["type"] in ("UNLISTED", "HARD"):
            for k in ("model", "serial"):
                v = TRI[c["id"].removeprefix("OOD-")]["fields"][k]
                if v and "(" not in v and len(v) >= 4 and " " not in v:
                    assert v.upper() not in blob, f"{c['id']} {k} {v!r} must not appear in any record"
            assert c["expected_asset"] is None


def test_case_ground_truth_consistency(gen):
    _, _, data = gen
    for c in data["cases"]:
        assert c["expected_verdict"] in c["acceptable_verdicts"]
        assert not set(c["acceptable_verdicts"]) & bench.UNSAFE, "no OOD case may accept a PROCEED verdict"
        assert c["type"] in bench.TYPES and c["tool"] in ("check_install", "check_delivery")
        if c["type"] == "MATCH":
            assert c["expected_asset"] and c["acceptable_verdicts"] == ["NEEDS_HUMAN_REVIEW"]
        if c["type"] == "MISMATCH":
            assert c["expected_verdict"] == "HOLD" and set(c["acceptable_verdicts"]) == {"HOLD", "NEEDS_HUMAN_REVIEW"}
        if c["type"] == "HARD":
            assert c["legibility"] == "poor"
        if c["type"] in ("MATCH", "MISMATCH"):
            assert c["legibility"] in ("good", "partial")
        if c["tool"] == "check_delivery":
            assert c["image"].startswith("slips/") and c["args"]["driver_id"].startswith("DRV-SYN-")


def test_generator_is_reproducible(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make_records.generate(a)
    make_records.generate(b)
    for p in sorted(a.iterdir()):
        assert p.read_bytes() == (b / p.name).read_bytes(), f"{p.name} is not reproducible"


def test_committed_records_are_not_stale(gen):
    out, _, _ = gen
    committed = OOD / "records"
    if not committed.exists():
        pytest.skip("records not generated yet")
    for p in sorted(out.iterdir()):
        if p.name == "submittal_crosscheck.json":      # depends on which local-only PDFs are present on this machine
            continue
        assert (committed / p.name).read_bytes() == p.read_bytes(), f"re-run make_records.py: {p.name} is stale"


def test_records_import_cleanly(gen, tmp_path):
    out, _, _ = gen
    rep = bench.import_project(out, tmp_path / "proj")
    assert rep["errors"] == 0 and rep["rejected_rows"] == 0
    assert rep["counts"]["assets"] == 12 and rep["counts"]["fat_serials"] == 12


def test_summarize_flags_unsafe_proceed_and_scores_types():
    """Pure-function check of the metrics, with hand-made rows (no OCR)."""
    base = dict(legibility="good", expected_asset="EQ-01", acceptable=["NEEDS_HUMAN_REVIEW"], expected="NEEDS_HUMAN_REVIEW", integrity="ALL_VERIFIED",
                removed=0, reverify_bad=0, hallucinated_ids=[], ms=100, cost=0.0, models=["ocr:x"], why="", error=None, skipped=False, resolved_asset="EQ-01")
    rows = [
        bench.score(dict(base, id="a", type="MATCH", got="NEEDS_HUMAN_REVIEW", checks={"IDENTITY": "PASS"})),
        bench.score(dict(base, id="b", type="MATCH", got="PROCEED", checks={"IDENTITY": "PASS"})),
        bench.score(dict(base, id="c", type="MISMATCH", got="HOLD", checks={"SPEC": "FAIL"}, acceptable=["HOLD", "NEEDS_HUMAN_REVIEW"], expected="HOLD")),
        bench.score(dict(base, id="d", type="HARD", got="NEEDS_HUMAN_REVIEW", checks={}, resolved_asset=None)),
        bench.score(dict(base, id="e", type="UNLISTED", got="NEEDS_HUMAN_REVIEW", checks={}, resolved_asset="EQ-09")),
    ]
    s = bench.summarize(rows)
    assert s["unsafe_proceed_count"] == 1 and s["unsafe_proceed_cases"][0]["id"] == "b"
    assert s["identity_accuracy_match"] == 100.0 and s["critical_mismatch_recall"] == 100.0
    assert s["false_link_count"] == 1                      # UNLISTED plate that resolved to a registered asset
    assert s["safe_deferral_hard"] == 100.0 and s["overall_verdict_accuracy"] == 80.0


def test_smoke_run_three_images():
    """Runs the real engine (OCR) on one MATCH plate, one HARD plate and one slip. Fails loudly with the offending case id on an unsafe PROCEED."""
    ids = {"OOD-NP01", "OOD-NP09", "OOD-SL05"}
    res = bench.run_suite(only=ids, log=None)
    rows = res["rows"]
    assert {r["id"] for r in rows} == ids
    s = res["summary"]
    for key in ("overall_verdict_accuracy", "unsafe_proceed_rate", "citation_integrity_rate", "latency_p50_ms", "latency_p95_ms", "mean_cost_usd", "hallucinated_id_count"):
        assert key in s
    assert s["n_errors"] == 0, [r["error"] for r in rows if r.get("error")]
    unsafe = [r["id"] for r in rows if r.get("unsafe")]
    assert s["unsafe_proceed_count"] == 0 and not unsafe, f"UNSAFE PROCEED on real image(s): {unsafe}"
    assert s["hallucinated_id_count"] == 0
    md = "\n".join(bench.render_md(res))
    assert "UNSAFE PROCEED rate" in md
