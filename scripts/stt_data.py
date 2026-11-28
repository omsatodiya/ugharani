"""Fetch the Phase 3 evaluation clips into out/stt_data/<source>/ (git-ignored), in one format:
<id>.wav (16 kHz mono PCM16) beside <id>.json (see ugharani/hearing.py).

    uv run python scripts/stt_data.py synthetic [--voices Tarika,Riyaa] [--limit N]   # Timbre, paid
    uv run python scripts/stt_data.py fleurs [--split test] [--limit N]               # FLEURS gu_in
    uv run python scripts/stt_data.py pull https://<server> --key OWNER_KEY            # volunteers
    uv run python scripts/stt_data.py indicvoices [--limit N]                          # needs HF_TOKEN

synthetic: each prompt in each voice, trimmed like a call. Each clip is a paid Timbre request,
so a clip that exists is never made again. fleurs: Google FLEURS (read Wikipedia sentences, for
WER and names only), streamed from Hugging Face; --limit stops the download early.
"""

import argparse
import asyncio
import csv
import io
import json
import os
import sys
import tarfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

import httpx  # noqa: E402

from ugharani import clock, gnani, hearing, speech  # noqa: E402
from ugharani.lang.gu_prompts import PROMPTS  # noqa: E402

ROOT = Path(os.getenv("STT_DATA", "out/stt_data"))
FLEURS = "https://huggingface.co/datasets/google/fleurs/resolve/main/data/gu_in"
INDICVOICES = "ai4bharat/IndicVoices"
csv.field_size_limit(sys.maxsize)


# ---------- synthetic: Timbre ----------

async def _trim(pcm: bytes) -> bytes:
    async def once():
        yield pcm
    return b"".join([c async for c in speech.trimmed(once())])


async def synthetic(voices: list[str], limit: int | None, root: Path = ROOT) -> int:
    """Each prompt in each voice; returns how many Timbre requests were made."""
    made = 0
    today = clock.real_today().isoformat()
    for voice in voices:
        for p in PROMPTS[:limit]:
            clip = hearing.Clip(id=f"{p.id}-{voice.lower()}", source="synthetic", speaker=voice, text=p.text,
                                lang=p.lang, recorded_on=today, prompt_id=p.id)
            if (root / "synthetic" / f"{clip.id}.wav").exists():
                continue
            pcm = b"".join([c async for c in gnani.synthesize_stream(p.text, voice=voice)])
            hearing.write_clip(root, clip, await _trim(pcm))
            made += 1
            print(f"  {clip.id}: {p.text}")
    return made


# ---------- FLEURS ----------

def fleurs_rows(tsv: str) -> dict[str, dict]:
    """FLEURS tsv: id, file name, raw transcription, normalised transcription, letters, samples, gender."""
    rows = {}
    for cols in csv.reader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        if len(cols) >= 7:
            rows[cols[1]] = {"sentence": cols[0], "text": cols[2], "gender": cols[6].lower()}
    return rows


def fleurs_clip(name: str, row: dict, wav: bytes, root: Path = ROOT) -> hearing.Clip:
    pcm, rate = hearing.to_pcm16(wav)
    clip = hearing.Clip(id=Path(name).stem, source="fleurs", speaker=f"fleurs-{row['gender']}", text=row["text"],
                        lang="gu", recorded_on=clock.real_today().isoformat())
    hearing.write_clip(root, clip, hearing.resample(pcm, rate))
    return clip


def fleurs(split: str, limit: int | None, root: Path = ROOT) -> int:
    with httpx.Client(follow_redirects=True, timeout=60) as client:
        resp = client.get(f"{FLEURS}/{split}.tsv")
        resp.raise_for_status()
        rows = fleurs_rows(resp.text)
        print(f"FLEURS gu_in {split}: {len(rows)} clips listed")
        have = {p.stem for p in (root / "fleurs").glob("*.wav")}
        wanted = len(rows) if limit is None else limit
        done = sum(Path(n).stem in have for n in rows)
        if done >= wanted:
            print(f"already have {done}")
            return 0
        made = 0
        # The audio is one tar (~550 MB for test): read it as it downloads, stop once there are enough.
        with client.stream("GET", f"{FLEURS}/audio/{split}.tar.gz") as audio:
            audio.raise_for_status()
            reader = _Stream(audio.iter_bytes(1 << 16))
            with tarfile.open(fileobj=reader, mode="r|gz") as tar:
                for member in tar:
                    name = Path(member.name).name
                    if not member.isfile() or name not in rows:
                        continue
                    if Path(name).stem in have:
                        continue
                    if done + made >= wanted:
                        break
                    fleurs_clip(name, rows[name], tar.extractfile(member).read(), root)
                    made += 1
                    if made % 20 == 0:
                        print(f"  {made} clips")
    return made


class _Stream(io.RawIOBase):
    """A file-like view of an iterator of byte chunks (for tarfile's streaming mode)."""

    def __init__(self, chunks):
        self._chunks, self._buf = chunks, b""

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while not self._buf:
            try:
                self._buf = next(self._chunks)
            except StopIteration:
                return 0
        n = min(len(b), len(self._buf))
        b[:n], self._buf = self._buf[:n], self._buf[n:]
        return n


# ---------- pull: the recording page's export ----------

def unpack(data: bytes, root: Path = ROOT) -> int:
    """The export zip's wav + json pairs into <root>/recorded (names flattened, nothing else kept)."""
    folder = root / "recorded"
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = Path(info.filename).name
            if info.is_dir() or not name.endswith((".wav", ".json")) or name.startswith("."):
                continue
            body = z.read(info)
            if name.endswith(".json"):
                meta = json.loads(body)
                meta["source"] = "recorded"
                body = json.dumps(meta, ensure_ascii=False, indent=1).encode()
            else:
                count += 1
            (folder / name).write_bytes(body)
    return count


def pull(url: str, key: str, root: Path = ROOT) -> int:
    resp = httpx.get(f"{url.rstrip('/')}/record/export", params={"k": key}, timeout=120, follow_redirects=True)
    if resp.status_code != 200:
        raise SystemExit(f"export failed: HTTP {resp.status_code}: {resp.text[:200]}")
    return unpack(resp.content, root)


# ---------- IndicVoices (gated) ----------

def indicvoices(limit: int, root: Path = ROOT) -> int:
    token = os.getenv("HF_TOKEN", "").strip()
    how = ("IndicVoices is gated. To use it: sign in at https://huggingface.co, open "
           f"https://huggingface.co/datasets/{INDICVOICES}, accept the terms (access is automatic), make a "
           "read token at https://huggingface.co/settings/tokens, then run with HF_TOKEN=<token>.")
    if not token:
        print(how)
        return 0
    headers = {"Authorization": f"Bearer {token}"}
    params = {"dataset": INDICVOICES, "config": "gujarati", "split": "valid", "offset": 0, "length": min(limit, 100)}
    resp = httpx.get("https://datasets-server.huggingface.co/rows", params=params, headers=headers, timeout=60)
    if resp.status_code != 200:
        print(f"IndicVoices not accessible with this token (HTTP {resp.status_code}). {how}")
        return 0
    made = 0
    for item in resp.json().get("rows", []):
        row = item.get("row", {})
        audio = row.get("audio_filepath") or row.get("audio")
        src = (audio[0] if isinstance(audio, list) and audio else audio or {}).get("src") if audio else None
        text = row.get("text") or row.get("verbatim") or row.get("normalized") or ""
        if not src or not text:
            continue
        wav = httpx.get(src, timeout=60, follow_redirects=True).content
        try:
            pcm, rate = hearing.to_pcm16(wav)
        except ValueError as e:
            print(f"  skipped row {item.get('row_idx')}: {e} (this script reads WAV only)")
            continue
        clip = hearing.Clip(id=f"iv-{item.get('row_idx')}", source="indicvoices",
                            speaker=str(row.get("speaker_id") or "?"), text=text, lang="gu",
                            recorded_on=clock.real_today().isoformat(), region=row.get("district") or None)
        hearing.write_clip(root, clip, hearing.resample(pcm, rate))
        made += 1
    return made


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synthetic", help="each prompt in Timbre voices (paid; cached)")
    s.add_argument("--voices", default="Tarika,Riyaa")
    s.add_argument("--limit", type=int, help="only the first N prompts")
    f = sub.add_parser("fleurs", help="Google FLEURS gu_in from Hugging Face")
    f.add_argument("--split", default="test", choices=["test", "dev", "train"])
    f.add_argument("--limit", type=int)
    p = sub.add_parser("pull", help="the recording page's export zip")
    p.add_argument("url")
    p.add_argument("--key", required=True, help="the owner's key (DEMO_KEY)")
    i = sub.add_parser("indicvoices", help="a slice of AI4Bharat IndicVoices Gujarati (needs HF_TOKEN)")
    i.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    if args.cmd == "synthetic":
        voices = [v.strip() for v in args.voices.split(",") if v.strip()]
        n = asyncio.run(synthetic(voices, args.limit))
        print(f"{n} Timbre requests; clips in {ROOT / 'synthetic'}")
    elif args.cmd == "fleurs":
        print(f"{fleurs(args.split, args.limit)} new clips in {ROOT / 'fleurs'}")
    elif args.cmd == "pull":
        print(f"{pull(args.url, args.key)} recordings in {ROOT / 'recorded'}")
    else:
        print(f"{indicvoices(args.limit)} clips in {ROOT / 'indicvoices'}")


if __name__ == "__main__":
    main()
