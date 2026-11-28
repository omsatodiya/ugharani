"""Volunteers' recordings of the Phase 3 prompts (/record.html), kept for the hearing check.

Each clip is `<id>.wav` (16 kHz mono PCM16) beside `<id>.json` with
`id, source, speaker, prompt_id, text, lang, recorded_on, region`: the one clip format every
source shares (docs/plan.md, Phase 3 design). They live under RECORDINGS_DIR
(default out/stt_data/recorded). Render's free disk is wiped when the server sleeps, so the owner
exports them the same day.

Nothing here trusts a name from the browser: clip ids are made here, speaker ids and regions are
checked against fixed patterns, and prompt ids must be one of the prompts.
"""

import io
import json
import os
import re
import secrets
import wave
import zipfile
from pathlib import Path

from ugharani import clock
from ugharani.lang.gu_prompts import BY_ID

RATE = 16000
MIN_SECONDS, MAX_SECONDS = 0.3, 20.0
MAX_BYTES = 1_000_000  # 20 s of 16 kHz PCM16 is 640 kB
REGIONS = ("saurashtra", "ahmedabad", "north", "south", "kutch")
SPEAKER = re.compile(r"[a-z0-9-]{6,40}")
CLIP_ID = re.compile(r"[0-9a-f]{16}")


class RecordingError(ValueError):
    """A clip or field the server won't keep; the message says why (shown to the volunteer)."""


def root() -> Path:
    return Path(os.getenv("RECORDINGS_DIR", "out/stt_data/recorded"))


def check_speaker(speaker: str | None) -> str:
    if not speaker or not SPEAKER.fullmatch(speaker):
        raise RecordingError("bad speaker id")
    return speaker


def wav_seconds(data: bytes) -> float:
    """The clip's length, if it is a WAV the scorer can stream as is; else RecordingError."""
    if len(data) > MAX_BYTES:
        raise RecordingError(f"clip too large (over {MAX_BYTES // 1000} kB)")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise RecordingError("not a WAV file")
    if _format_tag(data) != 1:  # (newer Pythons' wave also reads float WAVs)
        raise RecordingError("not a PCM WAV file")
    try:
        with wave.open(io.BytesIO(data)) as w:  # (wave reads only uncompressed PCM)
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = len(w.readframes(w.getnframes())) // max(1, channels * width)
    except (wave.Error, EOFError) as e:
        raise RecordingError(f"not a PCM WAV file: {e}")
    if (channels, width, rate) != (1, 2, RATE):
        raise RecordingError(f"need 16 kHz mono 16-bit PCM, got {rate} Hz, {channels} channel(s), "
                             f"{width * 8}-bit")
    seconds = frames / RATE
    if not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise RecordingError(f"clip is {seconds:.1f} s; it must be {MIN_SECONDS}-{MAX_SECONDS:.0f} s")
    return seconds


def _format_tag(data: bytes) -> int | None:
    """The WAV's audio format (1 is integer PCM), from its fmt chunk."""
    at = 12
    while at + 8 <= len(data):
        kind, size = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
        if kind == b"fmt ":
            return int.from_bytes(data[at + 8:at + 10], "little") if size >= 2 else None
        at += 8 + size + (size & 1)
    return None


def save(audio: bytes, speaker: str, prompt_id: str, region: str | None = None) -> dict:
    """Keep one volunteer's reading of one prompt; returns its metadata."""
    check_speaker(speaker)
    prompt = BY_ID.get(prompt_id)
    if prompt is None:
        raise RecordingError("unknown prompt")
    region = region or None
    if region is not None and region not in REGIONS:
        raise RecordingError("unknown region")
    wav_seconds(audio)
    meta = {"id": secrets.token_hex(8), "source": "recorded", "speaker": speaker,
            "prompt_id": prompt.id, "text": prompt.text, "lang": prompt.lang,
            "recorded_on": clock.real_today().isoformat(), "region": region}
    folder = root()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{meta['id']}.wav").write_bytes(audio)
    (folder / f"{meta['id']}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def clips() -> list[dict]:
    """Every saved clip's metadata (only clips with both files and an id this module made)."""
    folder = root()
    found = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        if not CLIP_ID.fullmatch(path.stem) or not path.with_suffix(".wav").exists():
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        found.append({**meta, "id": path.stem})  # (the file's own name is what gets deleted)
    return found


def _remove(clip_id: str) -> None:
    for suffix in (".wav", ".json"):
        (root() / f"{clip_id}{suffix}").unlink(missing_ok=True)


def delete_speaker(speaker: str) -> int:
    """Delete every clip of one speaker (a volunteer's own); returns how many."""
    check_speaker(speaker)
    gone = [c["id"] for c in clips() if c.get("speaker") == speaker]
    for clip_id in gone:
        _remove(clip_id)
    return len(gone)


def delete_all() -> int:
    gone = [c["id"] for c in clips()]
    for clip_id in gone:
        _remove(clip_id)
    return len(gone)


def summary() -> dict:
    """Counts for the owner: clips per speaker, region and prompt kind, and total seconds."""
    out = {"clips": 0, "seconds": 0.0, "speakers": {}, "regions": {}, "kinds": {}, "prompts": 0}
    seen_prompts = set()
    for c in clips():
        out["clips"] += 1
        try:
            out["seconds"] += wav_seconds((root() / f"{c['id']}.wav").read_bytes())
        except (OSError, RecordingError):
            pass
        prompt = BY_ID.get(c.get("prompt_id"))
        kind = prompt.kind if prompt else "unknown"
        region = c.get("region") or "none"
        for key, value in (("speakers", c.get("speaker")), ("regions", region), ("kinds", kind)):
            out[key][value] = out[key].get(value, 0) + 1
        seen_prompts.add(c.get("prompt_id"))
    out["seconds"] = round(out["seconds"], 1)
    out["prompts"] = len(seen_prompts)
    return out


def export_zip() -> bytes:
    """Every clip's .wav and .json in one zip, flat, as the clip format keeps them."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for c in clips():
            for suffix in (".wav", ".json"):
                z.write(root() / f"{c['id']}{suffix}", f"{c['id']}{suffix}")
    return buf.getvalue()
