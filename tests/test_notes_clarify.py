"""A spoken action that names an asset but no precise destination must never end in PROCEED (it cannot be compared with the records)."""
from __future__ import annotations

from siteproof.engine import Engine


def test_relocation_without_destination_defers(tmp_path):
    e = Engine(db_path=str(tmp_path / "n.db"))
    r = e.log_site_note(transcript="Chiller C H zero four was moved this morning.", device_id="DEV-SYN-01")
    # the destination is not stated: the event is NEEDS_CLARIFICATION, so the note must not be waved through
    assert any(ev.status == "NEEDS_CLARIFICATION" for ev in r.events)
    assert r.verdict == "NEEDS_HUMAN_REVIEW", r.verdict
    assert r.confidence.handoff_reason == "UNRESOLVED_DESTINATION"
    # the spoken report is stored as reported-only, grade D, never as an observed location
    loc = e.ledger.last_location("CH-04")
    assert loc is None or loc["payload"].get("reported_only")


def test_relocation_with_destination_matching_records_is_still_logged_normally(tmp_path):
    e = Engine(db_path=str(tmp_path / "n.db"))
    r = e.log_site_note(transcript="We are moving chiller C H zero four to plant room four zero two on level four.", device_id="DEV-SYN-01")
    assert r.verdict != "NEEDS_HUMAN_REVIEW" or r.confidence.handoff_reason != "UNRESOLVED_DESTINATION"
