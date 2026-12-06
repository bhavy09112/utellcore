"""One-shot manual smoke test of the gated vision reader against a REAL provider (the only live check that exists).

    SITEPROOF_VLM_PROVIDER=claude uv run --extra claude python scripts/vlm_smoke.py path/to/plate.jpg
    SITEPROOF_VLM_PROVIDER=gemini SITEPROOF_VLM_GEMINI_MODEL=<verified flash id> uv run python scripts/vlm_smoke.py plate.jpg

It refuses to run without a key. Step 1 forces ONE direct reader call (bypassing the gate) on the privacy-guarded copy of the
image, so you see exactly what the provider returns and what it would cost. Step 2 (`--pipeline`) runs the normal gated tool
(`check_install`) on the same image and prints its telemetry block. Keys are read from the environment only and never printed.
Costs real money (one image call, estimated well under one US cent on a Haiku-class model).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="path to a nameplate photo (jpg/png)")
    ap.add_argument("--kind", default="plate", choices=["plate", "slip", "cargo"])
    ap.add_argument("--pipeline", action="store_true", help="also run Engine.check_install and print its telemetry (plate only)")
    a = ap.parse_args()

    from siteproof.perception import vlm as V

    provider = V.resolve_provider()
    if provider == "off":
        print("REFUSING: no provider. Set ANTHROPIC_API_KEY (claude) or GEMINI_API_KEY/GOOGLE_API_KEY (gemini), "
              "or choose SITEPROOF_VLM_PROVIDER explicitly.", file=sys.stderr)
        return 2
    if provider in ("claude", "gemini"):
        keys = ("ANTHROPIC_API_KEY",) if provider == "claude" else ("GEMINI_API_KEY", "GOOGLE_API_KEY")
        if not any(os.environ.get(k) for k in keys):
            print(f"REFUSING: provider={provider} but none of {', '.join(keys)} is set in the environment.", file=sys.stderr)
            return 2
    try:
        reader = V.build_reader(provider)
    except V.VlmConfigError as e:
        print(f"REFUSING: {e}", file=sys.stderr)
        return 2
    path = Path(a.image)
    if not path.exists():
        print(f"image not found: {path}", file=sys.stderr)
        return 2

    from siteproof.perception.privacy import guard, load_image
    work, priv = guard(load_image(str(path)))          # the provider only ever sees this redacted copy
    if work is None:
        print("privacy guard rejected the image; nothing was sent", file=sys.stderr)
        return 2
    jpeg, w, h = V.prepare_jpeg(work)
    est, tin, tout = V.estimate_cost(reader.name, getattr(reader, "model", ""), w, h, V.build_prompt(a.kind))
    print(f"provider={reader.name} model={getattr(reader, 'model', '?')} image={w}x{h} privacy_redacted={priv.redacted} "
          f"worst-case estimate=${est:.5f}")
    try:
        res = reader.read(jpeg, a.kind)
    except Exception as e:  # noqa: BLE001
        print(f"CALL FAILED ({type(e).__name__}): {str(e)[:200]}", file=sys.stderr)
        return 1
    print(json.dumps({"reader": f"vlm:{res.reader}", "fields": res.fields, "rows": res.rows, "rejected_values": res.rejected,
                      "tokens_in": res.tokens_in, "tokens_out": res.tokens_out}, indent=2))
    if a.pipeline and a.kind == "plate":
        from siteproof.engine import Engine
        r = Engine().check_install(str(path), device_id="DEV-SYN-01")
        print(json.dumps({"verdict": r.verdict, "telemetry": r.telemetry.model_dump()}, indent=2))
    print("Compare the fields with the printed plate by eye. This script proves the wiring only; it is not an accuracy measurement.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
