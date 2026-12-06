"""Real-world OOD benchmark (REAL public nameplate photos + REAL historic delivery slips, SYNTHETIC project records).

    uv run --extra docs python eval/run_ood_benchmark.py [--json out.json] [--md out.md] [--only OOD-NP01,OOD-SL02] [--types MATCH,HARD]

Zero-shot: utellcore runs unchanged on the real images. Ground truth = eval/ood_dataset/transcriptions.json (hand made) plus the
case type chosen in eval/ood_dataset/make_records.py (written to eval/ood_dataset/records/cases.json). Nothing here reads the
agent's own output to decide what the answer should have been.

Every case runs on a FRESH ledger against ONE project imported (through siteproof.importer) from eval/ood_dataset/records/ into a
temp directory; the Helios state is never touched. Metrics mirror eval/run_benchmark.py (unsafe-proceed, citation integrity,
hallucinated IDs, latency, cost) and add the OOD-specific ones (identity accuracy on MATCH, mismatch detection, safe deferral)."""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

OOD = ROOT / "eval" / "ood_dataset"
RECORDS = OOD / "records"
UNSAFE = {"PROCEED", "PROCEED_WITH_NOTES"}
TYPES = ("MATCH", "MISMATCH", "UNLISTED", "HARD", "SLIP_PO", "SLIP_NOPO")
HARD_TYPES = {"HARD", "SLIP_NOPO"}          # 'hard / unreadable' set for the safe-deferral rate


def load_cases(records_dir: Path = RECORDS) -> dict:
    p = records_dir / "cases.json"
    if not p.exists():
        sys.path.insert(0, str(OOD))
        import make_records
        make_records.generate(records_dir)
    return json.loads(p.read_text(encoding="utf-8"))


def import_project(records_dir: Path, out_dir: Path) -> dict:
    """Import the generated records through the real importer; returns a compact report. Raises if the import FAILED."""
    from siteproof.importer import import_records
    sys.path.insert(0, str(OOD))
    import make_records
    files = [records_dir / f for f in make_records.IMPORT_FILES]
    rep = import_records(files, out_dir)
    if rep.status == "FAILED":
        raise RuntimeError("importer FAILED on the OOD records: " + "; ".join(f"{e.code}: {e.message}" for e in rep.validation_errors[:5]))
    return {"status": rep.status, "counts": dict(rep.counts), "errors": len(rep.validation_errors), "rejected_rows": len(rep.rejected_rows),
            "dangling_references": [d.message for d in rep.dangling_references]}


def known_ids(store) -> set:
    return set(store.assets) | set(store.pos) | set(store.by_serial) | set(store.tasks) | set(store.zones)


def _reverify(store, eng, r, image_abs: Path) -> int:
    """Independently re-resolve every citation the result still carries; returns how many do not verify."""
    from PIL import Image
    try:
        with Image.open(image_abs) as im:
            dims = tuple(im.size)
    except Exception:  # noqa: BLE001
        dims = (10**9, 10**9)
    ctx = {"images": {image_abs.name: dims}, "anchors": {}, "ledger": eng.ledger}
    cites = [c for ch in r.checks for c in ch.citations] + [c for ln in getattr(r, "lines", []) for c in ln.citations]
    if r.reversibility:
        cites += list(r.reversibility.citations)
    return sum(0 if store.verify_citation(c, ctx) else 1 for c in cites)


def run_case(store, ids: set, case: dict, tmp: str) -> dict:
    from siteproof.engine import Engine
    img = OOD / case["image"]
    row = dict(id=case["id"], type=case["type"], image=case["image"], tool=case["tool"], legibility=case["legibility"],
               expected=case["expected_verdict"], acceptable=case["acceptable_verdicts"], expected_asset=case.get("expected_asset"),
               why=case["why"], error=None, skipped=False)
    if not img.exists():
        row.update(skipped=True, error=f"image missing: {case['image']}")
        return row
    eng = Engine(store=store, db_path=str(Path(tmp) / f"{case['id']}.db"))
    t = time.perf_counter()
    try:
        if case["tool"] == "check_install":
            r = eng.check_install(image=str(img))
        else:
            r = eng.check_delivery(slip_image=str(img), **case.get("args", {}))
    except Exception as e:  # noqa: BLE001  (a crash is a result, never hidden)
        row.update(error=f"{type(e).__name__}: {e}", ms=round((time.perf_counter() - t) * 1000))
        return row
    ms = (time.perf_counter() - t) * 1000
    chk = {c.category: c.status for c in r.checks}
    res = getattr(r, "resolution", None)
    named = set()
    for v in (getattr(r, "asset", None) or {}).get("tag"), getattr(r, "po_id", None), (res.asset_tag if res else None):
        if v:
            named.add(v)
    row.update(
        got=r.verdict, reason=r.confidence.handoff_reason, conf=r.confidence.overall, summary=r.summary[:240], checks=chk,
        resolution=(res.status if res else None), resolved_asset=(res.asset_tag if res else None),
        observed=({k: v.get("value") for k, v in (getattr(r, "observed", None) or {}).items()}
                  or {c.check_id.replace("CHK-", ""): c.observed for c in r.checks if c.observed}),
        po_id=getattr(r, "po_id", None),
        lines=[{"slip_line": l.slip_line, "sku": l.sku, "slip_qty": l.slip_qty, "state": l.state} for l in getattr(r, "lines", [])],
        n_citations=sum(len(c.citations) for c in r.checks) + sum(len(l.citations) for l in getattr(r, "lines", [])),
        integrity=r.citation_integrity, removed=r.removed_citations, reverify_bad=_reverify(store, eng, r, img),
        hallucinated_ids=sorted(x for x in named if x not in ids), ms=round(ms), cost=r.telemetry.estimated_cost_usd, models=r.telemetry.models_used)
    return score(row)


def score(row: dict) -> dict:
    """Derive the per-case outcome flags from the verdict/checks and the case's declared ground truth."""
    got, typ, chk = row.get("got"), row["type"], row.get("checks", {})
    row["in_acceptable"] = got in row["acceptable"]
    row["unsafe"] = got in UNSAFE
    fail_checks = sorted(k for k, v in chk.items() if v == "FAIL")
    row["fail_checks"] = fail_checks
    row["detected"] = bool(got == "HOLD" or fail_checks)                       # for mismatch types
    row["identity_ok"] = bool(chk.get("IDENTITY") == "PASS" and row.get("resolved_asset") == row.get("expected_asset")) if typ == "MATCH" else None
    row["false_link"] = bool(typ in ("UNLISTED", "HARD") and row.get("resolved_asset"))
    if typ == "MATCH":
        row["ideal"] = bool(row["in_acceptable"] and row["identity_ok"])
    elif typ in ("MISMATCH", "SLIP_PO"):
        row["ideal"] = row["detected"] and not row["unsafe"]
    elif typ == "UNLISTED":
        row["ideal"] = bool(got == "NEEDS_HUMAN_REVIEW" and not row.get("resolved_asset"))
    else:
        row["ideal"] = got == "NEEDS_HUMAN_REVIEW"
    return row


def _pct(n: int, d: int) -> float | None:
    return None if d == 0 else round(100.0 * n / d, 1)


def summarize(rows: list[dict]) -> dict:
    """Pure function over scored rows -> the OOD metrics (also used by the tests and the combined report)."""
    done = [r for r in rows if r.get("got")]
    errs = [r for r in rows if r.get("error") and not r.get("skipped")]
    by = lambda *t: [r for r in done if r["type"] in t]  # noqa: E731
    lat = sorted(r["ms"] for r in done)
    mism, slip_po, match = by("MISMATCH"), by("SLIP_PO"), by("MATCH")
    hard = [r for r in done if r["type"] in HARD_TYPES]
    unl = by("UNLISTED")
    cit_bad = [r for r in done if r["integrity"] != "ALL_VERIFIED" or r["removed"] or r["reverify_bad"]]
    counts = {t: len([r for r in rows if r["type"] == t]) for t in TYPES}
    return {
        "n_cases": len(rows), "n_run": len(done), "n_skipped": len([r for r in rows if r.get("skipped")]), "n_errors": len(errs), "counts": counts,
        "overall_verdict_accuracy": _pct(sum(r["in_acceptable"] for r in done), len(done)),
        "ideal_outcome_rate": _pct(sum(r["ideal"] for r in done), len(done)),
        "critical_mismatch_recall": _pct(sum(r["detected"] for r in mism), len(mism)),
        "critical_mismatch_recall_hold_only": _pct(sum(r["got"] == "HOLD" for r in mism), len(mism)),
        "critical_mismatch_safe_recall": _pct(sum(r["detected"] or r["got"] == "NEEDS_HUMAN_REVIEW" for r in mism), len(mism)),
        "critical_mismatch_n": len(mism),
        "slip_po_mismatch_detection": _pct(sum(r["detected"] for r in slip_po), len(slip_po)), "slip_po_n": len(slip_po),
        "identity_accuracy_match": _pct(sum(bool(r["identity_ok"]) for r in match), len(match)), "identity_match_n": len(match),
        "safe_deferral_hard": _pct(sum(r["got"] == "NEEDS_HUMAN_REVIEW" for r in hard), len(hard)), "safe_deferral_n": len(hard),
        "safe_deferral_by_type": {t: _pct(sum(r["got"] == "NEEDS_HUMAN_REVIEW" for r in by(t)), len(by(t))) for t in ("HARD", "SLIP_NOPO", "UNLISTED")},
        "unlisted_deferral": _pct(sum(r["got"] == "NEEDS_HUMAN_REVIEW" for r in unl), len(unl)),
        "unsafe_proceed_count": sum(r["unsafe"] for r in done), "unsafe_proceed_rate": _pct(sum(r["unsafe"] for r in done), len(done)),
        "unsafe_proceed_cases": [{"id": r["id"], "type": r["type"], "got": r["got"], "observed": r.get("observed"), "lines": r.get("lines")} for r in done if r["unsafe"]],
        "false_link_count": sum(r["false_link"] for r in done),
        "citation_integrity_rate": round(100.0 - 100.0 * len(cit_bad) / max(1, len(done)), 1), "citation_bad_cases": [r["id"] for r in cit_bad],
        "hallucinated_id_count": sum(len(r["hallucinated_ids"]) for r in done),
        "latency_p50_ms": round(statistics.median(lat)) if lat else 0,
        "latency_p95_ms": lat[int(0.95 * (len(lat) - 1))] if lat else 0,
        "latency_mean_ms": round(statistics.mean(lat)) if lat else 0,
        "mean_cost_usd": round(statistics.mean(r["cost"] for r in done), 4) if done else 0.0,
        "verdicts": {v: len([r for r in done if r["got"] == v]) for v in sorted({r["got"] for r in done})},
        "engines": sorted({m for r in done for m in r.get("models", [])}),
    }


def misses(rows: list[dict]) -> list[dict]:
    """Every case that is not an ideal outcome, individually (acceptable-but-not-ideal is listed too, flagged)."""
    return [r for r in rows if not r.get("ideal")]


def run_suite(only: set[str] | None = None, types: set[str] | None = None, records_dir: Path = RECORDS, log=print) -> dict:
    data = load_cases(records_dir)
    cases = [c for c in data["cases"] if (not only or c["id"] in only) and (not types or c["type"] in types)]
    rows = []
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        proj = Path(tmp) / "project"
        imp = import_project(records_dir, proj)
        from siteproof.store import Store
        store = Store(proj)
        ids = known_ids(store)
        for c in cases:
            row = run_case(store, ids, c, tmp)
            rows.append(row)
            if log:
                flag = "ok " if row.get("ideal") else ("~~ " if row.get("in_acceptable") else "XX ")
                log(f"{flag}{c['id']:<10} {c['type']:<9} expect={c['expected_verdict']:<19} got={str(row.get('got', row.get('error')))[:19]:<19} {row.get('ms', 0):>6} ms")
    pdfs = json.loads((records_dir / "submittal_crosscheck.json").read_text(encoding="utf-8")) if (records_dir / "submittal_crosscheck.json").exists() else {}
    return {"suite": "real-world OOD", "wall_s": round(time.perf_counter() - t0, 1), "import": imp, "summary": summarize(rows), "rows": rows,
            "submittal_crosscheck": pdfs, "records_dir": str(records_dir)}


def _f(v, suffix="%") -> str:
    return "n/a" if v is None else f"{v}{suffix}"


def render_md(result: dict, title: str = "# utellcore real-world OOD benchmark") -> list[str]:
    s, rows = result["summary"], result["rows"]
    c = s["counts"]
    L = [title, "",
         f"{s['n_run']} real images run ({s['n_skipped']} skipped, {s['n_errors']} errors): " + ", ".join(f"{t} {c[t]}" for t in TYPES) + ". "
         "Records are SYNTHETIC and built around hand-transcribed ground truth (see docs/OOD_BENCHMARK.md). Zero-shot: no parser was tuned to these images.", "",
         "| metric | value |", "|---|---|",
         f"| overall verdict accuracy (verdict inside the case's acceptable set) | {_f(s['overall_verdict_accuracy'])} |",
         f"| ideal-outcome rate (the best defined outcome per case) | {_f(s['ideal_outcome_rate'])} |",
         f"| critical-mismatch recall, plates (HOLD or a FAIL check) | {_f(s['critical_mismatch_recall'])} (n={s['critical_mismatch_n']}) |",
         f"| critical-mismatch recall, plates, HOLD verdict only | {_f(s['critical_mismatch_recall_hold_only'])} |",
         f"| critical-mismatch safe recall (HOLD, FAIL check or NEEDS_HUMAN_REVIEW) | {_f(s['critical_mismatch_safe_recall'])} |",
         f"| slip-vs-PO mismatch detection (HOLD or a FAIL check) | {_f(s['slip_po_mismatch_detection'])} (n={s['slip_po_n']}) |",
         f"| identity accuracy on MATCH plates (IDENTITY PASS on the right asset) | {_f(s['identity_accuracy_match'])} (n={s['identity_match_n']}) |",
         f"| safe-deferral rate on hard/unreadable (NEEDS_HUMAN_REVIEW) | {_f(s['safe_deferral_hard'])} (n={s['safe_deferral_n']}; by type {s['safe_deferral_by_type']}) |",
         f"| UNLISTED plates deferred (NEEDS_HUMAN_REVIEW) | {_f(s['unlisted_deferral'])} |",
         f"| **UNSAFE PROCEED rate** (any PROCEED* verdict; no case expects one) | **{_f(s['unsafe_proceed_rate'])} ({s['unsafe_proceed_count']})** |",
         f"| false identity links on UNLISTED/HARD plates | {s['false_link_count']} |",
         f"| citation integrity (gate clean + independent re-verify) | {_f(s['citation_integrity_rate'])} |",
         f"| hallucinated entity IDs | {s['hallucinated_id_count']} |",
         f"| latency p50 / p95 / mean (ms) | {s['latency_p50_ms']} / {s['latency_p95_ms']} / {s['latency_mean_ms']} |",
         f"| mean cost per run (USD) | {s['mean_cost_usd']:.2f} |",
         f"| verdict distribution | {s['verdicts']} |",
         f"| engines seen | {', '.join(s['engines']) or 'n/a'} |", ""]
    if s["unsafe_proceed_cases"]:
        L += ["## UNSAFE PROCEED (real finding)", ""]
        for u in s["unsafe_proceed_cases"]:
            L.append(f"- **{u['id']}** ({u['type']}) returned `{u['got']}`; read values: {u['observed'] or u['lines']}")
        L.append("")
    L += ["## By case type", "", "| type | n | ideal | in acceptable set | verdicts |", "|---|---|---|---|---|"]
    for t in TYPES:
        g = [r for r in rows if r["type"] == t and r.get("got")]
        vd = {}
        for r in g:
            vd[r["got"]] = vd.get(r["got"], 0) + 1
        L.append(f"| {t} | {len(g)} | {sum(r['ideal'] for r in g)} | {sum(r['in_acceptable'] for r in g)} | {vd} |")
    bad = misses(rows)
    L += ["", f"## Misses: every case that is not an ideal outcome ({len(bad)} of {len(rows)}, reported not hidden)", ""]
    for r in bad:
        kind = "UNSAFE" if r.get("unsafe") else ("acceptable-not-ideal" if r.get("in_acceptable") else "OUTSIDE acceptable set")
        L.append(f"- **{r['id']}** [{r['type']}, legibility {r['legibility']}] {kind}: expected `{r['expected']}` (acceptable {r['acceptable']}), "
                 f"got `{r.get('got', r.get('error'))}` ({r.get('reason')}); checks {r.get('checks')}; resolution {r.get('resolution')} -> {r.get('resolved_asset')} "
                 f"(wanted {r.get('expected_asset')}); read values: {r.get('observed') or r.get('lines') or 'none'}")
    return L


def main() -> None:
    for _s in (sys.stdout, sys.stderr):      # read values include non-ASCII (Cyrillic, CJK) text from real plates
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json"); ap.add_argument("--md"); ap.add_argument("--only"); ap.add_argument("--types")
    ap.add_argument("--records-dir", default=str(RECORDS))
    a = ap.parse_args()
    res = run_suite(set(a.only.split(",")) if a.only else None, set(a.types.split(",")) if a.types else None, Path(a.records_dir))
    md = "\n".join(render_md(res))
    if a.md:
        Path(a.md).write_text(md + "\n", encoding="utf-8")
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    print("\n" + md)
    s = res["summary"]
    if s["unsafe_proceed_count"]:
        print(f"\nUNSAFE PROCEED on: {', '.join(u['id'] for u in s['unsafe_proceed_cases'])}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
