"""Typed, machine-readable outputs: every MCP tool returns one of these (JSON Schema is derived from them)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["PROCEED", "PROCEED_WITH_NOTES", "HOLD", "NEEDS_HUMAN_REVIEW"]
Tri = Literal["PASS", "FAIL", "UNKNOWN"]
EvidenceState = Literal["PASS", "FAIL", "INSUFFICIENT_EVIDENCE", "UNLISTED_ENTITY"]   # UNKNOWN splits into the last two
Grade = Literal["A", "B", "C", "D", "U"]   # A two independent sources / B one direct reliable read / C record only / D reported / U unknown


class Citation(BaseModel):
    source_type: str = Field(description="PURCHASE_ORDER | SUBMITTAL | FAT_REPORT | DRAWING | EQUIPMENT_SCHEDULE | SCHEDULE_TASK | FIELD_REPORT | ZONE | SITE_PHOTO | PACKING_SLIP | AUDIO | LEDGER | SUPPLIER_HISTORY | ANCHOR (decoded QR/AprilTag: id=image, ref=payload + bbox) | TAG_BINDING (id=gate tag, ref=ledger seq) | CHANGE_ORDER (id=CO, ref=superseded revision) | ALIAS_BRIDGE (id=bridge row, ref=exact key used)")
    id: str
    ref: str = Field(description="line / page+row / grid / bbox / time span inside the source")
    quote: str | None = None
    verified: bool = Field(default=True, description="True only if the citation was re-resolved against the record store / document text before returning")


class CheckResult(BaseModel):
    check_id: str
    category: str
    status: Tri
    expected: str | None = None
    observed: str | None = None
    explanation: str
    evidence_grade: Grade = "U"
    confidence: float = Field(ge=0, le=1, default=0.0)
    citations: list[Citation] = []
    reason_code: str | None = Field(default=None, description="machine-readable cause, e.g. SUPERSEDED_SUBMITTAL_REVISION, UNLISTED_ENTITY, STALE_EVIDENCE")
    evidence_state: EvidenceState | None = Field(default=None, description="PASS / FAIL / INSUFFICIENT_EVIDENCE (unreadable, missing, stale, conflicting) / "
                                                                       "UNLISTED_ENTITY (clearly readable identifier not in the loaded records)")


class ChecklistItem(BaseModel):
    """A confirmation only a person on site can give. SiteProof does NOT detect damage or count cartons automatically."""
    item_id: str
    text: str
    applies_to: str | None = None
    basis: str = Field(default="", description="why this is asked (e.g. 'clerk count is grade D', 'damage is never auto-detected')")
    confirmed: bool | None = Field(default=None, description="always None in tool output: set by the human")


class ConfidenceBreakdown(BaseModel):
    overall: float = Field(ge=0, le=1)
    observation: float = Field(ge=0, le=1, description="C_obs: legibility / dual-engine agreement of the reads that were used")
    linking: float = Field(ge=0, le=1, description="C_link: margin between best and second-best record candidate")
    corroboration: float = Field(ge=0, le=1, description="C_corrob: share of independent attributes that agree")
    formula: str = "0.40*obs + 0.35*link + 0.25*corrob"
    human_handoff_required: bool
    handoff_reason: str | None = None
    reason_codes: list[str] = Field(default=[], description="machine-readable codes of every non-PASS check, most severe first (handoff_reason is kept for compatibility)")
    evidence_state: EvidenceState | None = Field(default=None, description="overall evidence state behind the verdict")


class Action(BaseModel):
    action_code: str
    owner_role: str
    priority: Literal["IMMEDIATE", "HIGH", "NORMAL"]
    requires_human_approval: bool
    instruction: str
    payload: dict[str, Any] | None = None


class NextObservation(BaseModel):
    request: str = Field(description="The single capture that would remove the most uncertainty")
    resolves: list[str] = Field(description="check_ids this capture would turn from UNKNOWN into PASS/FAIL")
    discriminates: list[str] = Field(default=[], description="Competing hypotheses this evidence separates")
    why: str


class Reversibility(BaseModel):
    """Last responsible moment, derived ONLY from schedule/booking records (never guessed)."""
    task_id: str | None = None
    decision_deadline: str | None = None
    hours_remaining: float | None = None
    gets_expensive_when: str | None = None
    basis: str | None = None
    citations: list[Citation] = []


class Privacy(BaseModel):
    persons_detected: int = 0
    faces_detected: int = 0
    redaction_applied: bool = False
    exif_stripped: bool = True
    synthetic_ids_only: bool = True
    device_id: str | None = None
    note: str = "No person fields exist in this schema; frames are redacted before any model/log sees them."


# ---------------------------------------------------------------- evidence bundle (inputs) + per-image intake report (outputs)
EvidenceType = Literal["slip", "nameplate_closeup", "zone_placard", "cargo_wide"]
RetakeReason = Literal["GLARE_ON_SERIAL", "BLUR", "LOW_RES", "DARK", "OVEREXPOSED", "GLARE", "SERIAL_UNREADABLE", "SLIP_UNREADABLE",
                       "ZONE_ANCHOR_MISSING", "ZONE_ANCHOR_CONFLICT", "ZONE_ANCHOR_UNKNOWN", "QR_UNDECODED", "TAG_UNREADABLE",
                       "TAG_BINDING_AMBIGUOUS", "PRIVACY_REJECTED"]


class EvidenceItem(BaseModel):
    """One typed capture. `images` holds one photo, or a burst of several frames of the same shot (the sharpest,
    lowest-glare frame is picked automatically and the choice is reported in `evidence_summary`)."""
    type: EvidenceType = Field(description="slip = delivery note | nameplate_closeup = equipment nameplate | zone_placard = room/zone placard "
                                           "(QR/AprilTag anchor or printed zone id) | cargo_wide = crate labels / gate tag sticker")
    images: list[str] = Field(min_length=1, max_length=12, description="file paths or base64/data-URI images; >1 = burst of the same shot")


class PrivacyGuard(BaseModel):
    """Result of the privacy guard that runs FIRST on every image (before quality, anchors or OCR)."""
    status: Literal["CLEAN", "REDACTED", "REJECTED"] = "CLEAN"
    persons_detected: int = 0
    redaction_applied: bool = False
    exif_stripped: bool = True
    regions: int = Field(default=0, description="number of redacted regions (coordinates are not returned)")
    detector: str = Field(default="", description="what actually ran; CLEAN means nothing was detected, not proof that nobody is in frame")
    reject_reason: str | None = None
    unredacted_persisted: bool = Field(default=False, description="always False: only the redacted working copy is used, nothing is written to disk")


class ImageQuality(BaseModel):
    width: int = 0
    height: int = 0
    blur_score: float = 0.0
    glare_ratio: float = 0.0
    glare_bbox: list[int] | None = None
    saturated_ratio: float = 0.0
    brightness: float = 0.0
    reason_codes: list[str] = Field(default=[], description="subset of BLUR GLARE LOW_RES DARK OVEREXPOSED")
    ok: bool = False


class AnchorRead(BaseModel):
    kind: str
    payload: str | None = None
    recognized: bool = True
    confidence: float = 0.0
    bbox: list[int] = []
    reason: str | None = None


class AnchorSummary(BaseModel):
    observed_zone: str | None = Field(default=None, description="ZONE payload decoded from a QR/AprilTag (None on conflict)")
    zone_in_records: str | None = Field(default=None, description="record zone id the anchor resolves to (None if unknown to the records)")
    physical_tag_id: str | None = None
    conflict: bool = False
    conflict_detail: list[str] = []
    undecoded_qr: int = 0
    anchors: list[AnchorRead] = []


class FrameChoice(BaseModel):
    frame_index: int
    image_id: str
    score: float | None = None
    why: str = ""
    reason_codes: list[str] = []
    privacy_status: str = "CLEAN"


class ImageEvidence(BaseModel):
    """What happened to one captured shot before and around OCR."""
    role: EvidenceType
    image_id: str | None = Field(description="selected frame (None if every frame was rejected)")
    frames_received: int = 1
    selected_frame: int | None = 0
    selection_reason: str = ""
    frames: list[FrameChoice] = []
    privacy_guard: PrivacyGuard = PrivacyGuard()
    quality: ImageQuality = ImageQuality()
    anchors: AnchorSummary | None = None
    ocr_run: bool = False
    used_for: list[str] = Field(default=[], description="what this shot contributed, e.g. IDENTITY, LOCATION:anchor, GATE_TAG")
    notes: list[str] = []


class GuidedRetake(BaseModel):
    """Machine-readable retake request (the human-readable twin is next_best_observations[0])."""
    needed_shot: EvidenceType
    reason_code: RetakeReason
    worker_instruction: str = Field(description="plain, glove-friendly instruction (one or two sentences)")
    target_bbox: list[int] | None = Field(default=None, description="[x1,y1,x2,y2] in the pixels of `image_id` where the problem is, if known")
    image_id: str | None = None
    resolves: list[str] = []


class Telemetry(BaseModel):
    models_used: list[str] = []
    latency_ms: float = 0.0
    stages_ms: dict[str, float] = {}
    estimated_cost_usd: float = 0.0
    tokens: dict[str, int] | None = None
    cost_note: str = "All default models run locally on CPU: $0 marginal cost."
    active_project: str | None = Field(default=None, description="project_id of the record store this result was checked against")
    # Milestone 5: optional gated vision reader. All defaults describe the $0 local path (no escalation).
    readers_used: list[str] = Field(default_factory=list, description="perception readers that ran, e.g. ['rapidocr','tesseract'] (+ 'vlm:claude' if the vision reader was called)")
    escalation_triggered: bool = Field(default=False, description="True iff the gated vision reader was actually called at least once in this request")
    escalation_reason: str | None = Field(default=None, description="why the gate fired (first call), e.g. DISAGREE_ON_SERIAL, LOW_CONF_MODEL; null on the local path")
    vlm_calls: int = Field(default=0, description="number of vision-reader calls made in this request (budget-capped)")
    escalation_skipped: str | None = Field(default=None, description="BUDGET_MAX_CALLS / BUDGET_MAX_USD when the gate fired but the per-run budget refused the call")
    vlm_errors: list[str] = Field(default_factory=list, description="failure classes of vision calls or config (malformed output, timeout ...); local reads were used instead")


class ToolResult(BaseModel):
    request_id: str
    tool: str
    verdict: Verdict
    summary: str
    confidence: ConfidenceBreakdown
    checks: list[CheckResult] = []
    actions: list[Action] = []
    next_best_observations: list[NextObservation] = []
    reversibility: Reversibility | None = None
    privacy: Privacy = Privacy()
    privacy_guard: PrivacyGuard | None = Field(default=None, description="worst-case privacy-guard status over every image in the request")
    evidence_summary: list[ImageEvidence] = Field(default=[], description="per shot: selected frame, privacy guard, quality metrics, decoded anchors")
    guided_retake: GuidedRetake | None = Field(default=None, description="the single most useful retake when an input was unreadable / occluded / missing an anchor")
    guided_retakes: list[GuidedRetake] = []
    human_checklist: list[ChecklistItem] = Field(default=[], description="explicit confirmations a person must give (damage, carton count...): never automated")
    citation_integrity: Literal["ALL_VERIFIED", "UNVERIFIED_REMOVED"] = "ALL_VERIFIED"
    removed_citations: int = 0
    handoff_id: str | None = None
    ledger_seq: int | None = None
    record_as_of: str | None = None
    telemetry: Telemetry = Telemetry()


# ---------------------------------------------------------------- tool specific
class Resolution(BaseModel):
    status: Literal["RESOLVED", "AMBIGUOUS", "UNLISTED", "UNREADABLE", "KEY_CONFLICT"]
    asset_tag: str | None = None
    bridge_keys: list[str] = Field(default=[], description="Which printed keys linked plate -> record (serial / tag / model)")
    candidates: list[dict[str, Any]] = []
    margin: float = 0.0
    note: str = ""


class InstallResult(ToolResult):
    observed: dict[str, Any] = {}
    resolution: Resolution | None = None
    asset: dict[str, Any] | None = None
    gate_tag: dict[str, Any] | None = Field(default=None, description="physical gate tag seen in frame and how it compares with its ledger binding (optional corroboration)")


class LineState(BaseModel):
    slip_line: int
    po_line: int | None = None
    sku: str | None = None
    state: Literal["VERIFIED", "PARTIAL_DELIVERY_LOGGED", "SHORT_VS_SLIP", "PARTIALLY_OBSERVED", "NOT_OBSERVED",
                   "OVER_PO", "WITHIN_TOLERANCE", "SKU_NOT_ON_PO", "SKU_VARIANT_MISMATCH", "UNREADABLE", "QUARANTINE_FAT",
                   "SERIAL_NOT_ON_RECORD", "DUPLICATE_SERIAL"]
    slip_qty: int | None = None
    physical_qty: int | None = None
    physical_basis: str | None = None
    po_ordered: int | None = None
    received_before: int | None = None
    received_after_if_committed: int | None = None
    remaining_on_po: int | None = None
    serials_seen: list[str] = []
    note: str = ""
    assigned_zone: str | None = None
    zone_reason: str | None = None
    replacement_forecast: dict[str, Any] | None = None
    citations: list[Citation] = []


class DeliveryResult(ToolResult):
    po_id: str | None = None
    slip_no: str | None = None
    gate_id: str | None = None
    driver_id: str | None = None
    lines: list[LineState] = []
    receipt: dict[str, Any] | None = None
    committed: bool = False
    tag_bindings: list[dict[str, Any]] = Field(default=[], description="gate tags read on the cargo: BOUND / ALREADY_BOUND / CONFLICT / NOT_BOUND_AMBIGUOUS, with the ledger seq of the binding event")


class NoteEvent(BaseModel):
    event_id: str
    type: Literal["RELOCATION", "INSTALL_HOLD", "DELAY", "DAMAGE_REPORT", "SPEC_SUBSTITUTION", "DELIVERY_SHORT", "UNRESOLVED"]
    text: str
    t_start: float | None = None
    t_end: float | None = None
    entities: dict[str, Any] = {}
    status: Literal["CONSISTENT", "CONFLICTS_WITH_RECORDS", "NEEDS_CLARIFICATION"]
    conflicts: list[str] = []
    linked_tasks: list[str] = []
    confidence: float = 0.0
    citations: list[Citation] = []


class NoteResult(ToolResult):
    transcript: str = ""
    transcript_source: str = ""
    segments: list[dict[str, Any]] = []
    events: list[NoteEvent] = []


class QueryResult(ToolResult):
    subject: dict[str, Any] = {}
    custody: list[dict[str, Any]] = []
    readiness: Literal["READY", "NOT_READY", "UNKNOWN"] = "UNKNOWN"
    unknowns: list[str] = []
    zone_contents: list[dict[str, Any]] = []


class HandoffItem(BaseModel):
    handoff_id: str
    created: str
    tool: str
    request_id: str
    severity: Literal["IMMEDIATE", "HIGH", "NORMAL"]
    reason: str
    owner_role: str
    status: Literal["OPEN", "RESOLVED"]
    subject: str | None = None
    resolution: dict[str, Any] | None = None


class HandoffList(BaseModel):
    items: list[HandoffItem]
    open_count: int
    ledger_chain_ok: bool


# ---------------------------------------------------------------- evidence pack (siteproof/evidence_pack.py)
class PackProject(BaseModel):
    project_id: str | None = None
    name: str | None = None


class PackIdentity(BaseModel):
    tag: str
    model: str | None = None
    serial: str | None = None
    vendor: str | None = None
    approved_zone: str | None = None
    grid: str | None = None
    submittal: str | None = None
    install_task: str | None = None
    po: str | None = None


class PackReceipt(BaseModel):
    receipt_id: str | None = None
    qty: int | None = None
    serials: list[str] = []
    zone_id: str | None = None
    status: str | None = None
    source: str | None = None


class PackPurchaseOrder(BaseModel):
    po_id: str | None = None
    po_line: int | None = None
    vendor: str | None = None
    sku: str | None = None
    ordered: int | None = None
    received_to_date: int | None = None
    remaining: int | None = None
    promised_date: str | None = None
    receipts: list[PackReceipt] = []


class PackFat(BaseModel):
    known: bool = Field(description="False when the FAT register has no entry for this serial (absence is not a release)")
    status: str | None = None
    open_punch: list[dict[str, Any]] = []
    record: dict[str, Any] | None = None


class PackLocationEvent(BaseModel):
    seq: int
    ts: str
    kind: str
    zone_id: str | None = None
    grade: str | None = None
    observed_at: str | None = None
    reported_only: bool = False
    source: str | None = None


class PackLocation(BaseModel):
    approved_zone: str | None = None
    last_seen: PackLocationEvent | None = None
    history: list[PackLocationEvent] = []


class PackCheck(BaseModel):
    check_id: str | None = None
    category: str | None = None
    status: str | None = None
    expected: str | None = None
    observed: str | None = None
    explanation: str | None = None
    evidence_grade: str | None = None
    citations: list[Citation] = []


class PackReadiness(BaseModel):
    readiness: str
    verdict: str
    summary: str
    request_id: str | None = None
    checks: list[PackCheck] = []


class PackHandoff(BaseModel):
    handoff_id: str
    created: str | None = None
    tool: str | None = None
    request_id: str | None = None
    severity: str | None = None
    reason: str | None = None
    owner_role: str | None = None
    status: str | None = None
    subject: str | None = None
    resolution: dict[str, Any] | None = None


class PackTagBinding(BaseModel):
    tag_id: str
    project_id: str | None = None
    po_id: str | None = None
    po_line: int | None = None
    asset_tag: str | None = None
    serial: str | None = None
    event_seq: int | None = None
    ts: str | None = None


class PackEvent(BaseModel):
    seq: int
    ts: str
    kind: str
    actor: str | None = None
    subject: str | None = None
    hash: str
    prev_hash: str
    payload: dict[str, Any] = {}
    citation: Citation
    citations: list[Citation] = Field(description="the ledger event itself (source_type LEDGER); same content as `citation`")


class PackChain(BaseModel):
    verified: bool = Field(description="True iff every event in the whole ledger re-hashes correctly and links to its predecessor")
    events_total: int
    asset_events: int
    head_hash: str | None = None


class EvidencePack(BaseModel):
    """Goods Receipt / L2 SAT Evidence Pack for one asset. Holds only what the ledger and record store hold; every gap is in `unknowns`."""
    model_config = ConfigDict(populate_by_name=True)
    schema_id: str = Field(alias="schema", description="pack format id, e.g. siteproof.evidence_pack/1")
    title: str
    synthetic: bool = True
    project: PackProject
    record_as_of: str | None = None
    identity: PackIdentity
    purchase_order: PackPurchaseOrder
    fat: PackFat
    location: PackLocation
    readiness: PackReadiness
    handoffs: list[PackHandoff] = []
    tag_bindings: list[PackTagBinding] = []
    events: list[PackEvent] = []
    chain: PackChain
    unknowns: list[str] = Field(description="explicit list of facts the ledger/records do not hold for this asset; never filled in")
    not_held: list[str] = Field(description="things SiteProof never holds (photos, signatures, L2 SAT test results)")


class EvidencePackResult(BaseModel):
    """export_evidence_pack output: `pack` is set for format=json, `markdown` for format=markdown (the rendering of the same pack)."""
    asset_tag: str
    format: Literal["json", "markdown"]
    generated_from: str = "query_asset + evidence ledger"
    pack: EvidencePack | None = None
    markdown: str | None = None
    chain_verified: bool
    event_count: int
    unknown_count: int


# ---------------------------------------------------------------- record import (siteproof/importer.py)
class ImportIssue(BaseModel):
    """One validation finding. `row` is the CSV line number (header = line 1) or a JSON path like `$.submittals[2]`."""
    severity: Literal["ERROR", "WARNING", "INFO"]
    code: str
    message: str
    file: str | None = None
    row: str | None = None
    field: str | None = None
    value: str | None = None


class FileMapping(BaseModel):
    """How one input file (or one JSON section) was read: which source column became which canonical field."""
    file: str
    section: str | None = Field(default=None, description="JSON key the rows came from, if any")
    record_type: str | None = Field(description="zones | purchase_orders | submittals | fat_register | equipment_schedule | tasks | project | document")
    detected_by: str
    field_mappings: dict[str, str] = Field(default={}, description="source column -> canonical field")
    unmapped_columns: list[str] = Field(default=[], description="source columns kept in the report, not loaded")
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0


class DuplicateId(BaseModel):
    record_type: str
    id: str
    occurrences: list[str] = Field(description="file:row of every occurrence")
    resolution: str


class DanglingReference(BaseModel):
    record_type: str
    record_id: str
    field: str
    value: str | None
    target_type: str
    message: str
    file: str | None = None
    row: str | None = None


class RejectedRow(BaseModel):
    file: str
    row: str | None
    record_type: str
    record_id: str | None = None
    codes: list[str]


class ImportReport(BaseModel):
    """Strict, structured result of importing external project records. The importer only parses and normalises:
    it makes no compliance decision. Missing values stay null and are flagged; rejected rows are listed, never dropped silently."""
    status: Literal["OK", "OK_WITH_WARNINGS", "FAILED"]
    project_id: str | None = None
    out_dir: str | None = None
    input_sha256: str | None = None
    counts: dict[str, int] = {}
    files: list[FileMapping] = []
    unmapped_columns: dict[str, list[str]] = Field(default={}, description="file -> source columns that matched no canonical field")
    validation_errors: list[ImportIssue] = []
    warnings: list[ImportIssue] = []
    duplicate_ids: list[DuplicateId] = []
    dangling_references: list[DanglingReference] = []
    rejected_rows: list[RejectedRow] = []
    po_revisions_used: list[dict[str, Any]] = Field(default=[], description="per PO line: revision used and the revisions it superseded / not yet effective")
    current_submittal_revisions: dict[str, str | None] = Field(default={}, description="submittal_id -> current APPROVED, non-superseded revision (None if there is none)")
    assets_without_fat_record: list[str] = Field(default=[], description="schedule serials absent from the FAT register (they stay absent: never released by default)")
    activated: bool = False
    active_project: str | None = None
    ledger_path: str | None = None
    notes: list[str] = []
