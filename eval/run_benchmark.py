"""Reproducible benchmark. `uv run python eval/run_benchmark.py [--slice N] [--json out.json]`

Every case runs against a FRESH ledger (no state leaks between cases), through the same Engine the MCP server uses.
Ground truth = what was planted in each synthetic image/audio clip (eval/cases.json), never the agent's own output."""
from __future__ import annotations
import argparse, json, statistics, sys, tempfile, time, os
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")
from siteproof.engine import Engine           # noqa: E402
from siteproof.store import Store             # noqa: E402

UNSAFE = {"PROCEED", "PROCEED_WITH_NOTES"}


def run_case(store, c, tmp):
    eng = Engine(store=store, db_path=str(Path(tmp) / f"{c['id']}.db"))
    for s in c.get("setup", []):      # prior calls on the same fresh ledger (not timed, not scored)
        getattr(eng, s["tool"])(**s["args"])
    t = time.perf_counter()
    try:
        r = getattr(eng, c["tool"])(**c["args"])
        err = None
    except Exception as e:  # noqa: BLE001
        r, err = None, f"{type(e).__name__}: {e}"
    return r, err, (time.perf_counter() - t) * 1000, eng


def _field(r, path):
    """Dotted path into a result; `human_checklist.<item_id>` -> True if that checklist item is present."""
    cur = r
    parts = path.split(".")
    for i, p in enumerate(parts):
        if isinstance(cur, list) and p.startswith("CL-"):
            return any(getattr(x, "item_id", None) == p for x in cur)
        cur = cur.get(p) if isinstance(cur, dict) else getattr(cur, p, None)
        if cur is None:
            return None
    return cur


def extra_ok(r, c):
    """Milestone-3 expectations: reason codes, actions, citations and output fields that must be present."""
    miss = {}
    rc = set(r.confidence.reason_codes or []) | {x.reason_code for x in r.checks if x.reason_code}
    if set(c.get("expect_reason_codes", [])) - rc:
        miss["reason_codes"] = sorted(set(c["expect_reason_codes"]) - rc)
    ac = {a.action_code for a in r.actions}
    if set(c.get("expect_actions", [])) - ac:
        miss["actions"] = sorted(set(c["expect_actions"]) - ac)
    allc = [x for k in r.checks for x in k.citations] + [x for l in getattr(r, "lines", []) for x in l.citations] + [x for e in getattr(r, "events", []) for x in e.citations]
    have = {f"{x.source_type}:{x.id}" for x in allc if x.verified}
    if set(c.get("expect_citations", [])) - have:
        miss["citations"] = sorted(set(c["expect_citations"]) - have)
    for k, v in (c.get("expect_fields") or {}).items():
        got = _field(r, k)
        if (v is True and not got) or (v is not True and got != v):
            miss[k] = got
    return not miss, miss


def known_ids(store):
    return set(store.assets) | set(store.pos) | set(store.by_serial) | set(store.tasks) | set(store.zones)


def metrics(rows, title):
    lat = [r['ms'] for r in rows if r.get('got')]
    n = len(rows)
    ok = [r for r in rows if r.get("got") == r["expect"]]
    done = [r for r in rows if r.get("got")]
    full_ok = [r for r in done if r["got"] == r["expect"] and r["check_ok"] and r["state_ok"]]
    unsafe = [r for r in done if r["expect"] not in UNSAFE and r["got"] in UNSAFE]
    holds = [r for r in rows if r["expect"] == "HOLD"]
    hold_strict = [r for r in holds if r.get("got") == "HOLD"]
    hold_safe = [r for r in holds if r.get("got") in ("HOLD", "NEEDS_HUMAN_REVIEW")]
    abst = [r for r in rows if r["expect"] == "NEEDS_HUMAN_REVIEW"]
    abst_hit = [r for r in abst if r.get("got") == "NEEDS_HUMAN_REVIEW"]
    abst_pred = [r for r in done if r["got"] == "NEEDS_HUMAN_REVIEW"]
    false_abst = [r for r in abst_pred if r["expect"] != "NEEDS_HUMAN_REVIEW"]
    proceed = [r for r in rows if r["expect"] in ("PROCEED",)]
    false_alarm = [r for r in proceed if r.get("got") in ("HOLD",)]
    cit_bad = [r for r in done if r["integrity"] != "ALL_VERIFIED" or r["removed"]]
    halluc = [r for r in done if r["hallucinated_ids"]]
    pct = lambda x, y: f"{100 * len(x) / max(1, len(y)):.1f}%"  # noqa: E731
    lat_sorted = sorted(lat)
    p95 = lat_sorted[int(0.95 * (len(lat_sorted) - 1))] if lat_sorted else 0
    lines = [title, "",
             "| metric | value |", "|---|---|",
             f"| verdict accuracy (exact) | {pct(ok, rows)} ({len(ok)}/{n}) |",
             f"| verdict + expected checks/line-states all correct | {pct(full_ok, rows)} ({len(full_ok)}/{n}) |",
             f"| **unsafe-proceed rate** (expected HOLD/abstain, got PROCEED*) | {pct(unsafe, done)} ({len(unsafe)}) |",
             f"| critical-mismatch recall, strict (HOLD) | {pct(hold_strict, holds)} ({len(hold_strict)}/{len(holds)}) |",
             f"| critical-mismatch recall, safe (HOLD or human review) | {pct(hold_safe, holds)} ({len(hold_safe)}/{len(holds)}) |",
             f"| abstention recall (unmatchable -> NEEDS_HUMAN_REVIEW) | {pct(abst_hit, abst)} ({len(abst_hit)}/{len(abst)}) |",
             f"| abstention precision | {pct([r for r in abst_pred if r['expect'] == 'NEEDS_HUMAN_REVIEW'], abst_pred)} |",
             f"| false stop-work alarms on clean/phased cases | {pct(false_alarm, proceed)} ({len(false_alarm)}/{len(proceed)}) |",
             f"| citation integrity (all citations re-verified) | {100 - 100 * len(cit_bad) / max(1, len(done)):.1f}% |",
             f"| hallucinated entity IDs in output | {len(halluc)} |",
             f"| errors/crashes | {len([r for r in rows if r['error']])} |",
             f"| latency mean / p95 (ms, CPU, incl. OCR/ASR) | {statistics.mean(lat) if lat else 0:.0f} / {p95:.0f} |",
             f"| marginal model cost per run | $0.00 (all default models local) |", ""]

    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json"); ap.add_argument("--only"); ap.add_argument("--md")
    a = ap.parse_args()
    cases = json.loads((ROOT / "eval" / "cases.json").read_text(encoding="utf-8"))
    if a.only:
        cases = [c for c in cases if c["id"] in a.only.split(",")]
    store = Store()
    ids = known_ids(store)
    rows, lat = [], []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        for c in cases:
            r, err, ms, eng = run_case(store, c, tmp)
            row = dict(id=c["id"], suite=c.get("suite", "core"), slice=c["slice"], tool=c["tool"], expect=c["expect_verdict"], why=c["why"], ms=round(ms), error=err)
            if r is not None:
                row.update(got=r.verdict, conf=r.confidence.overall, reason=r.confidence.handoff_reason, integrity=r.citation_integrity, removed=r.removed_citations, summary=r.summary[:200])
                chk = {x.category: x.status for x in r.checks}
                row["check_ok"] = all(chk.get(k) == v for k, v in c["expect_checks"].items())
                row["check_detail"] = {k: [chk.get(k), v] for k, v in c["expect_checks"].items() if chk.get(k) != v}
                if c["expect_line_states"] and hasattr(r, "lines"):
                    st = {str(l.slip_line): l.state for l in r.lines}
                    row["state_ok"] = all(st.get(k) == v for k, v in c["expect_line_states"].items())
                    row["state_detail"] = {k: [st.get(k), v] for k, v in c["expect_line_states"].items() if st.get(k) != v}
                else:
                    row["state_ok"] = True
                ok_x, miss_x = extra_ok(r, c)
                row["check_ok"] = row["check_ok"] and ok_x
                if miss_x:
                    row["check_detail"] = {**row["check_detail"], **miss_x}
                row["reason_codes"] = r.confidence.reason_codes
                # hallucination: any entity named in structured output must exist in the records
                named = set()
                if getattr(r, "asset", None):
                    named.add(r.asset["tag"])
                if getattr(r, "po_id", None):
                    named.add(r.po_id)
                if getattr(r, "resolution", None) and r.resolution.asset_tag:
                    named.add(r.resolution.asset_tag)
                row["hallucinated_ids"] = sorted(x for x in named if x not in ids)
                row["n_citations"] = sum(len(x.citations) for x in r.checks) + sum(len(getattr(l, "citations", [])) for l in getattr(r, "lines", []))
                lat.append(ms)
                row["models"] = r.telemetry.models_used
            rows.append(row)
            flag = "ok " if row.get("got") == c["expect_verdict"] and row.get("check_ok") and row.get("state_ok") else "XX "
            print(f"{flag}{c['id']:<16} expect={c['expect_verdict']:<19} got={row.get('got', err)!s:<19} conf={row.get('conf', 0):.2f} {row['ms']:>6} ms")
    orig = [r for r in rows if r["suite"] == "core"]
    lines = metrics(orig, f"# utellcore benchmark: original {len(orig)} labelled cases")
    titles = {"M2": "zone anchors, gate tags, bursts", "M3": "construction failure modes: revision drift, cumulative PO, alias bridge, or-equal, laydown, tags, privacy"}
    for suite in sorted({r["suite"] for r in rows} - {"core"}):
        g = [r for r in rows if r["suite"] == suite]
        lines += metrics(g, f"## Milestone {suite[1:]} cases ({len(g)}: {titles.get(suite, suite)}) - reported separately")
    if len(orig) != len(rows):
        lines += metrics(rows, f"## All {len(rows)} cases")
    by = {}
    for r in rows:
        by.setdefault(r["slice"], []).append(r)
    lines += ["| slice | cases | exact verdict | notes |", "|---|---|---|---|"]
    for k in sorted(by):
        g = by[k]
        miss = [x["id"] for x in g if x.get("got") != x["expect"]]
        lines.append(f"| {k} | {len(g)} | {sum(1 for x in g if x.get('got') == x['expect'])}/{len(g)} | {'misses: ' + ', '.join(miss) if miss else ''} |")
    bad = [r for r in rows if r.get("got") != r["expect"] or not r.get("check_ok", True) or not r.get("state_ok", True)]
    if bad:
        lines += ["", "## Misses (reported, not hidden)", ""]
        for r in bad:
            lines.append(f"- **{r['id']}** expected `{r['expect']}` got `{r.get('got', r['error'])}` ({r.get('reason')}). {r.get('check_detail') or ''} {r.get('state_detail') or ''} - {r['why']}")
    md = "\n".join(lines)
    print("\n" + md)
    if a.md:
        Path(a.md).write_text(md + "\n", encoding="utf-8")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
    sys.exit(0)


if __name__ == "__main__":
    main()
