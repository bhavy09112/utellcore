"""Optional third reader: a BLIND vision-language read of the image (OFF by default).

Enabled only when SITEPROOF_VLM=claude AND the `anthropic` package is importable AND credentials resolve.
The prompt lists only the field NAMES to transcribe - it never contains any expected value, PO, serial or record data.
The client is injectable (`set_vlm_client`) so tests use a fake; nothing in the pipeline requires it.
"""
from __future__ import annotations

import base64
import json
import os
import re
from typing import Protocol

MODEL_ID = "claude-sonnet-5-5"   # fixed by SPEC.md

FIELD_SETS = {
    "plate": ["manufacturer", "tag", "model", "serial", "voltage_v", "freq_hz", "phases", "capacity", "weight_kg",
              "zone_marker", "approval_tag"],
    "slip": ["vendor", "slip_no", "date", "po_number"],
    "cargo": ["po", "po_line", "sku", "serial", "gross_wt_kg", "approval_tag", "zone_marker"],
}


def build_prompt(kind: str) -> str:
    fields = FIELD_SETS[kind]
    return (
        "Transcribe text visible in this photo. Return ONLY a JSON object with exactly these keys: "
        + ", ".join(fields)
        + ". Copy characters exactly as printed (do not correct, normalise or guess). Use null for any field that is "
        "not visible or not legible. For voltage_v, freq_hz, phases and weight_kg give digits only. zone_marker is a "
        "room/zone identifier printed on a wall sign, if any."
    )


class VLMClient(Protocol):
    def read(self, image_jpeg: bytes, kind: str) -> dict[str, str | None]: ...


class AnthropicVLM:
    """Real client. Created lazily; never constructed unless SITEPROOF_VLM=claude."""

    def __init__(self, client=None):
        import anthropic  # optional dependency: pyproject [claude] extra
        self._anthropic = anthropic
        self.client = client or anthropic.Anthropic()

    def read(self, image_jpeg: bytes, kind: str) -> dict[str, str | None]:
        data = base64.standard_b64encode(image_jpeg).decode("utf-8")
        resp = self.client.beta.messages.create(
            model=MODEL_ID,
            max_tokens=2048,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
                {"type": "text", "text": build_prompt(kind)},
            ]}],
        )
        if resp.stop_reason == "refusal":
            return {}
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        return parse_json_reply(text, kind)


def parse_json_reply(text: str, kind: str) -> dict[str, str | None]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}
    out = {}
    for k in FIELD_SETS[kind]:
        v = obj.get(k)
        out[k] = None if v in (None, "", "null") else str(v).strip()
    return out


_CLIENT: VLMClient | None = None
_CLIENT_SET = False


def set_vlm_client(client: VLMClient | None) -> None:
    """Inject a client (tests) or None to disable."""
    global _CLIENT, _CLIENT_SET
    _CLIENT, _CLIENT_SET = client, True


def get_vlm() -> VLMClient | None:
    global _CLIENT, _CLIENT_SET
    if _CLIENT_SET:
        return _CLIENT
    _CLIENT_SET = True
    if os.environ.get("SITEPROOF_VLM", "").lower() != "claude":
        _CLIENT = None
        return None
    try:
        _CLIENT = AnthropicVLM()
    except Exception:
        _CLIENT = None
    return _CLIENT
