"""Safe resolution of file-path arguments (audio). Images are handled in Engine.load_image."""
from __future__ import annotations

from pathlib import Path

AUDIO_EXT = {".wav"}


def resolve_audio(store, ref: str) -> str:
    p = Path(ref)
    if not p.is_absolute():
        for base in (Path.cwd(), store.dir / "media" / "audio", store.dir / "media", store.dir):
            if (base / ref).exists():
                p = base / ref
                break
    if p.suffix.lower() not in AUDIO_EXT:
        raise ValueError(f"unsupported audio type {p.suffix!r} (16 kHz mono WAV expected)")
    if not p.exists():
        raise FileNotFoundError(f"audio not found: {ref}")
    if p.stat().st_size > 50 * 1024 * 1024:
        raise ValueError("audio too large")
    return str(p)
