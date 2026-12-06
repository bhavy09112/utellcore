"""Engine: shared plumbing for every tool (image intake, confidence maths, verdict policy, citation gate, handoffs)."""
from __future__ import annotations

import base64
import hashlib
import itertools
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .ledger import Ledger
from .schemas import (Action, CheckResult, Citation, ConfidenceBreakdown, NextObservation, Privacy, Telemetry, ToolResult, Verdict)
from .store import Store

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
MAX_BYTES = 25 * 1024 * 1024

# decision thresholds (documented in README; exercised by the benchmark)
T_PROCEED = 0.85
T_HOLD = 0.80
W_OBS, W_LINK, W_CORROB = 0.40, 0.35, 0.25

_QUALITY_FACTOR = {"BLURRY": 0.6, "GLARE": 0.8, "LOW_RES": 0.8, "DARK": 0.85}


def composite(obs: float, link: float, corrob: float) -> float:
    return round(max(0.0, min(1.0, W_OBS * obs + W_LINK * link + W_CORROB * corrob)), 3)


def quality_factor(flags: list[str]) -> float:
    f = 1.0
    for fl in flags:
        f *= _QUALITY_FACTOR.get(fl, 1.0)
    return f


def parse_when(s: str | None, default_hour: int = 12) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if len(s) <= 10:   # date only -> noon site time
        d = d.replace(hour=default_hour)
    return d.replace(tzinfo=None)    # all project times are IST; compare naive


# ---------------------------------------------------------------- Milestone 3: machine-readable evidence states
# CheckResult.status stays PASS/FAIL/UNKNOWN (backward compatible); evidence_state splits UNKNOWN into
# INSUFFICIENT_EVIDENCE (unreadable / missing / stale / conflicting) and UNLISTED_ENTITY (readable, but not in the records).
UNLISTED_CODES = {"UNLISTED_ENTITY", "UNAPPROVED_SUBSTITUTION", "UNLISTED_PO", "UNLISTED_QUERY", "ZONE_ANCHOR_UNKNOWN"}
_TOP_CODES = {"PRIVACY_REJECTED", "CITATION_INTEGRITY_FAILURE", "CONFIDENCE_BELOW_THRESHOLD", "CONFIDENCE_BELOW_PROCEED_THRESHOLD",
              "POSSIBLE_HOLD_LOW_CONFIDENCE", "SLIP_UNREADABLE", "LINE_UNREADABLE", "UNLISTED_PO", "UNLISTED_ENTITY", "IDENTITY_AMBIGUOUS",
              "UNREADABLE_PLATE", "UNBOUND_TAG", "TAG_BINDING_AMBIGUOUS", "NO_ASR_BACKEND", "NO_EVENT_FOUND", "UNRESOLVED_REFERENT",
              "UNLISTED_QUERY", "DECISION_CONFLICTS_WITH_RECORDS", "UNAPPROVED_SUBSTITUTION"}


def _default_code(chk: CheckResult) -> str:
    if chk.status == "PASS":
        return "CONSISTENT_WITH_RECORD"
    if chk.status == "FAIL":
        return f"{chk.category}_CONTRADICTS_RECORD"
    ex = (chk.explanation or "").lower()
    if "stale" in ex or "days old" in ex or "half-life" in ex:
        return "STALE_EVIDENCE"
    if "disagree" in ex or "conflict" in ex or "contradict" in ex:
        return "CONFLICTING_EVIDENCE"
    if "unreadable" in ex or "not read" in ex or "could not be read" in ex:
        return "UNREADABLE"
    return "INSUFFICIENT_EVIDENCE"


def label_evidence_states(res: ToolResult) -> None:
    """Fill reason_code / evidence_state on every check (explicit values set by a tool win) and the top-level summary."""
    for chk in res.checks:
        chk.reason_code = chk.reason_code or _default_code(chk)
        if chk.evidence_state is None:
            chk.evidence_state = {"PASS": "PASS", "FAIL": "FAIL"}.get(chk.status) or (
                "UNLISTED_ENTITY" if chk.reason_code in UNLISTED_CODES else "INSUFFICIENT_EVIDENCE")
    order = {"FAIL": 0, "UNLISTED_ENTITY": 1, "INSUFFICIENT_EVIDENCE": 2}
    codes = list(res.confidence.reason_codes)
    hr = res.confidence.handoff_reason
    if hr in _TOP_CODES and res.verdict != "PROCEED" and hr not in codes:
        codes.insert(0, hr)
    for chk in sorted((c for c in res.checks if c.evidence_state != "PASS"), key=lambda c: order.get(c.evidence_state, 3)):
        if chk.reason_code not in codes:
            codes.append(chk.reason_code)
    res.confidence.reason_codes = codes
    if res.verdict == "HOLD":
        res.confidence.evidence_state = "FAIL"
    elif res.verdict == "NEEDS_HUMAN_REVIEW":
        unl = any(c.evidence_state == "UNLISTED_ENTITY" for c in res.checks) or hr in UNLISTED_CODES
        res.confidence.evidence_state = "UNLISTED_ENTITY" if unl else "INSUFFICIENT_EVIDENCE"
    elif res.verdict == "PROCEED_WITH_NOTES":     # signed with footnotes: report the worst footnote, not a blanket PASS
        worst = min((c.evidence_state for c in res.checks if c.evidence_state != "PASS"), key=lambda s_: order.get(s_, 3), default="PASS")
        res.confidence.evidence_state = worst
    else:
        res.confidence.evidence_state = "PASS"


class Engine:
    def __init__(self, store: Store | None = None, ledger: Ledger | None = None, db_path: str | None = None,
                 perceive: dict[str, Any] | None = None):
        self.store = store or Store()
        self.ledger = ledger or Ledger(self.store, db_path)
        self._perceive = perceive or {}
        self._rid = itertools.count(1)

    # ------------------------------------------------------------------ perception adapters (injectable for tests)
    def perceive(self, kind: str):
        if kind in self._perceive:
            return self._perceive[kind]
        from . import perception
        return getattr(perception, f"perceive_{kind}")

    def request_id(self, tool: str) -> str:
        return f"{tool}-{self.ledger.now()[:10].replace('-', '')}-{next(self._rid):04d}-{self.ledger.count():04d}"

    # ------------------------------------------------------------------ input intake
    def load_image(self, ref: str, ctx: dict) -> tuple[Any, str]:
        """Accepts a file path (absolute, or relative to data/helios/media or cwd) or a base64 / data-URI image.
        Returns (path-or-bytes, image_id) and records pixel size for bbox citation checks."""
        if not ref or not isinstance(ref, str):
            raise ValueError("image is required (file path or base64)")
        if ref.startswith("data:") or (len(ref) > 512 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", ref[:512] or "")):
            raw = base64.b64decode(ref.split(",", 1)[-1])
            if len(raw) > MAX_BYTES:
                raise ValueError("image too large")
            img_id = "upload-" + hashlib.sha256(raw).hexdigest()[:10]
            data: Any = raw
        else:
            p = Path(ref)
            for base in (Path.cwd(), self.store.dir / "media", self.store.dir):
                if not p.is_absolute() and (base / ref).exists():
                    p = base / ref
                    break
            if p.suffix.lower() not in IMG_EXT:
                raise ValueError(f"unsupported image type {p.suffix!r}")
            if not p.exists():
                raise FileNotFoundError(f"image not found: {ref}")
            if p.stat().st_size > MAX_BYTES:
                raise ValueError("image too large")
            img_id, data = p.name, str(p)
        try:
            from PIL import Image
            import io
            im = Image.open(io.BytesIO(data) if isinstance(data, bytes) else data)
            ctx.setdefault("images", {})[img_id] = tuple(im.size)
        except Exception:  # noqa: BLE001
            ctx.setdefault("images", {})[img_id] = (10**9, 10**9)
        return data, img_id

    def take_shot(self, refs: list[str], role: str, ctx: dict, anchors: bool = True):
        """Pre-OCR intake (privacy guard -> quality -> anchors -> burst choice). See siteproof/intake.py."""
        from .intake import take_shot
        ctx.setdefault("ledger", self.ledger)
        return take_shot(self, refs, role, ctx, anchors)

    @staticmethod
    def cite_anchor(image_id: str, anchor) -> Citation:
        return Citation(source_type="ANCHOR", id=image_id, ref=f"{anchor.payload} {anchor.kind} bbox {[int(v) for v in anchor.bbox]}",
                        quote=anchor.payload)

    def attach_intake(self, res: ToolResult, shots: list) -> None:
        from .intake import worst_privacy
        res.evidence_summary = [s.evidence for s in shots if s.evidence is not None]
        res.privacy_guard = worst_privacy(shots)
        rej = [s for s in shots if s.rejected]
        if rej:
            res.privacy.note = "One or more frames were REJECTED by the privacy guard and never reached OCR. " + res.privacy.note
        if res.privacy_guard and res.privacy_guard.redaction_applied:
            res.privacy.redaction_applied = True
            res.privacy.persons_detected = max(res.privacy.persons_detected, res.privacy_guard.persons_detected)

    def rejected_result(self, cls, tool: str, shots: list, ctx: dict, t0: float, device: str, **extra) -> ToolResult:
        """Every frame of a required shot was rejected by the privacy guard: no OCR, no verdict beyond human review."""
        from .retake import attach, make
        bad = next(s for s in shots if s.rejected)
        res = cls(request_id=self.request_id(tool), tool=tool, verdict="NEEDS_HUMAN_REVIEW",
                  summary=f"NEEDS_HUMAN_REVIEW (PRIVACY_REJECTED): the {bad.role} photo was rejected by the privacy guard ({bad.reject_reason}); "
                          "no OCR was run on it and nothing was decided from it.",
                  confidence=ConfidenceBreakdown(overall=0.0, observation=0.0, linking=0.0, corroboration=0.0, human_handoff_required=True,
                                                 handoff_reason="PRIVACY_REJECTED"),
                  checks=[CheckResult(check_id="CHK-PRIVACY", category="PRIVACY", status="UNKNOWN", expected="a photo of the equipment/paperwork",
                                      observed=f"privacy guard {bad.reject_reason}", explanation="The photo shows a person more than the item; it was not processed.",
                                      evidence_grade="U")],
                  actions=[Action(action_code="REQUEST_RECAPTURE_OR_REVIEW", owner_role="SITE_RECEIVING_CLERK" if tool == "check_delivery" else "MEP_SUPERINTENDENT",
                                  priority="NORMAL", requires_human_approval=False, instruction="Retake the photo without people in frame.")],
                  privacy=Privacy(device_id=device), **extra)
        self.attach_intake(res, shots)
        attach(res, [make(bad.role, "PRIVACY_REJECTED", image_id=bad.image_id)])
        res = self.finish(res, ctx, t0, ["privacy-guard"], {k: v for s in shots for k, v in s.timing_ms.items()})
        self.maybe_handoff(res, None, "SITE_RECEIVING_CLERK" if tool == "check_delivery" else "MEP_SUPERINTENDENT", "NORMAL", {"reason": "PRIVACY_REJECTED"})
        res.ledger_seq = self.ledger.append("INSTALL_CHECK" if tool == "check_install" else "DELIVERY_CHECK", "UNRESOLVED",
                                            {"verdict": res.verdict, "reason": "PRIVACY_REJECTED", "image_id": bad.image_id}, actor=device)
        return res

    # ------------------------------------------------------------------ results
    @staticmethod
    def privacy_from(obs_list, device_id: str) -> Privacy:
        persons = sum(getattr(o.privacy, "persons", 0) for o in obs_list)
        faces = sum(getattr(o.privacy, "faces", 0) for o in obs_list)
        red = any(getattr(o.privacy, "redacted", False) for o in obs_list)
        return Privacy(persons_detected=persons, faces_detected=faces, redaction_applied=red,
                       exif_stripped=all(getattr(o.privacy, "exif_stripped", True) for o in obs_list) if obs_list else True,
                       device_id=device_id)

    def finish(self, res: ToolResult, ctx: dict, t0: float, models: list[str], stages: dict[str, float]) -> ToolResult:
        """Citation-integrity gate + telemetry. Unverifiable citations are removed and the verdict can never stay PROCEED."""
        removed = 0
        for chk in res.checks:
            chk.citations, bad = self.store.gate_citations(chk.citations, ctx)
            removed += bad
        for attr in ("lines", "events"):
            for item in getattr(res, attr, []) or []:
                item.citations, bad = self.store.gate_citations(item.citations, ctx)
                removed += bad
        if res.reversibility:
            res.reversibility.citations, bad = self.store.gate_citations(res.reversibility.citations, ctx)
            removed += bad
        if removed:
            res.citation_integrity = "UNVERIFIED_REMOVED"
            res.removed_citations = removed
            if res.verdict in ("PROCEED", "PROCEED_WITH_NOTES"):
                res.verdict = "NEEDS_HUMAN_REVIEW"
                res.confidence.human_handoff_required = True
                res.confidence.handoff_reason = "CITATION_INTEGRITY_FAILURE"
                res.summary = "Citation integrity gate removed unverifiable sources; escalated. " + res.summary
        label_evidence_states(res)
        res.record_as_of = self.store.project["as_of"]
        res.telemetry = self._telemetry(models, t0, stages)
        return res

    def _telemetry(self, models: list[str], t0: float, stages: dict[str, float]) -> Telemetry:
        """Telemetry incl. the Milestone-5 reader/escalation/cost fields. The vision reader's per-request accounting
        (vlm.VlmRun) is consumed here; on the local path every extra field keeps its $0 / no-escalation default."""
        from .perception import vlm
        run = vlm.end_run()
        used = [m.split(":", 1)[1] for m in models if m.startswith("ocr:")]
        models = list(models)
        extra: dict[str, Any] = {}
        if run is not None and (run.calls or run.skipped or run.errors):
            used += [r for r in run.readers if r not in used]
            models += [r for r in run.readers if r not in models]
            extra = dict(escalation_triggered=run.calls > 0, escalation_reason=run.reasons[0] if run.reasons else None,
                         vlm_calls=run.calls, escalation_skipped=run.skipped, vlm_errors=list(run.errors))
            if run.calls:
                extra.update(estimated_cost_usd=round(run.usd, 6), tokens={"vlm_input": run.tokens_in, "vlm_output": run.tokens_out},
                             cost_note=("Local OCR path costs $0. The optional vision reader " + "/".join(run.readers) + f" made {run.calls} call(s); "
                                        "cost is an ESTIMATE from a price table and token estimates, not a billed amount. "
                                        "Vision reader: implemented, untested against a live API."))
        return Telemetry(models_used=models, readers_used=used, latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                         stages_ms={k: round(v, 1) for k, v in stages.items()}, active_project=self.store.project.get("project_id"), **extra)

    def maybe_handoff(self, res: ToolResult, subject: str | None, owner_role: str, severity: str, payload: dict) -> None:
        if res.verdict in ("HOLD", "NEEDS_HUMAN_REVIEW"):
            reason = res.confidence.handoff_reason or res.verdict
            res.handoff_id = self.ledger.open_handoff(res.tool, res.request_id, severity, reason, owner_role, subject, payload)
            res.confidence.human_handoff_required = True
            if not res.confidence.handoff_reason:
                res.confidence.handoff_reason = reason

    # ------------------------------------------------------------------ tool entry points
    def check_install(self, image: str | None = None, zone_id: str | None = None, device_id: str | None = None, lift_weight_kg: float | None = None,
                      evidence: list | None = None):
        from .install import run
        from .perception import vlm
        vlm.begin_run()          # fresh per-request vision-reader budget (consumed by finish())
        return run(self, image, zone_id, device_id, lift_weight_kg, evidence)

    def check_delivery(self, slip_image: str | None = None, cargo_images: list[str] | None = None, gate_id: str | None = None,
                       driver_id: str | None = None, po_hint: str | None = None, manual_counts: dict[str, int] | None = None,
                       damage_notes: str | None = None, commit: bool = False, evidence: list | None = None):
        from .delivery import run
        from .perception import vlm
        vlm.begin_run()
        return run(self, slip_image, cargo_images or [], gate_id, driver_id, po_hint, manual_counts or {}, damage_notes, commit, evidence)

    def log_site_note(self, audio: str | None = None, transcript: str | None = None, device_id: str | None = None,
                      zone_id: str | None = None):
        from .notes import run
        from .perception import vlm
        vlm.begin_run()
        return run(self, audio, transcript, device_id, zone_id)

    def query_asset(self, query: str):
        from .query import run
        from .perception import vlm
        vlm.begin_run()
        return run(self, query)

    def list_handoffs(self, status: str | None = None, severity: str | None = None):
        from .handoffs import list_run
        return list_run(self, status, severity)

    def resolve_handoff(self, handoff_id: str, reviewer_role: str, decision: str, notes: str = ""):
        from .handoffs import resolve_run
        return resolve_run(self, handoff_id, reviewer_role, decision, notes)
