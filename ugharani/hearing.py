"""Phase 3: did Prisma give our readers what the speaker said? Scoring only, no network.

Every evaluation clip is `<root>/<source>/<id>.wav` (16 kHz mono PCM16) beside `<id>.json`
(id, source, speaker, prompt_id, text, lang, recorded_on, optional region). A clip with a
`prompt_id` is one of `gu_prompts.PROMPTS` and is checked for its amounts, date, names and
digits; a FLEURS clip has none and only gets WER and CER. See docs/plan.md, "Phase 3 design".
"""

import json
import re
import struct
import unicodedata
import wave
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from ugharani import dates, guard, names
from ugharani.lang.gu_prompts import BY_ID

SAMPLE_RATE = 16000

# What a call tells Prisma to listen for, besides the customer's own name, firm and city (which
# a clip can't supply without giving away the answer): the payment words of any call.
PAYMENT_TERMS = ["RTGS", "NEFT", "UPI", "UTR", "IMPS", "Google Pay", "PhonePe", "Paytm", "WhatsApp",
                 "ચેક", "પેમેન્ટ", "બેંક", "રોકડા", "સ્ટેટમેન્ટ", "બિલ", "હજાર", "લાખ", "તારીખ"]

# A Latin word may come back in Gujarati script, said letter by letter or as the word sounds.
# (Compared without spaces, so "આર ટી જી એસ" is "આરટીજીએસ".)
ALIASES = {
    "rtgs": ["આરટીજીએસ", "આરટીજીસ"],
    "neft": ["એનઈએફટી", "એનઇએફટી", "નેફ્ટ", "નેફટ"],
    "utr": ["યુટીઆર", "યૂટીઆર"],
    "upi": ["યુપીઆઈ", "યુપીઆઇ", "યૂપીઆઈ"],
    "whatsapp": ["વોટ્સએપ", "વોટ્સઅપ", "વોટસએપ", "વોટ્સેપ", "વ્હોટ્સએપ", "વોટ્સ્એપ", "વોટ્સઍપ"],
    "google": ["ગૂગલ", "ગુગલ"],
    "ચેક": ["cheque", "check", "chek"],
    "બાઉન્સ": ["bounce", "bounced"],
    "સ્ટેટમેન્ટ": ["statement"],
    "ડિસ્કાઉન્ટ": ["discount"],
    "રોકડા": ["cash", "કેશ"],
}

GUJARATI_DIGITS = {0x0AE6 + i: ord("0") + i for i in range(10)}


@dataclass
class Clip:
    id: str
    source: str
    speaker: str
    text: str
    lang: str = "gu"
    recorded_on: str = ""  # ISO date (India), since "પરમ દિવસે" depends on the day
    prompt_id: str | None = None
    region: str | None = None
    wav: Path | None = None

    def meta(self) -> dict:
        m = asdict(self)
        m.pop("wav")
        return m

    def pcm(self) -> bytes:
        return read_pcm(self.wav)


# ---------- the clip format ----------

def wav_bytes(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def write_clip(root: Path, clip: Clip, pcm: bytes) -> Path:
    """Write `<root>/<source>/<id>.wav` and `.json`; returns the WAV's path."""
    folder = Path(root) / clip.source
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{clip.id}.wav"
    path.write_bytes(wav_bytes(pcm))
    meta = {k: v for k, v in clip.meta().items() if v is not None}
    (folder / f"{clip.id}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    clip.wav = path
    return path


def load_clips(root: Path, sources: list[str] | None = None) -> list[Clip]:
    """Every clip under root (or only these sources), in a stable order. A JSON without its WAV
    (or the other way round) is skipped."""
    clips = []
    root = Path(root)
    folders = [root / s for s in sources] if sources else sorted(p for p in root.iterdir() if p.is_dir()) \
        if root.is_dir() else []
    for folder in folders:
        for meta_path in sorted(folder.glob("*.json")):
            wav = meta_path.with_suffix(".wav")
            if not wav.exists():
                continue
            m = json.loads(meta_path.read_text(encoding="utf-8"))
            clips.append(Clip(id=str(m.get("id") or meta_path.stem), source=m.get("source") or folder.name,
                              speaker=str(m.get("speaker") or "?"), text=m.get("text") or "",
                              lang=m.get("lang") or "gu", recorded_on=m.get("recorded_on") or "",
                              prompt_id=m.get("prompt_id") or None, region=m.get("region") or None, wav=wav))
    return clips


def to_pcm16(data: bytes) -> tuple[bytes, int]:
    """A WAV file's audio as mono PCM16, and its sample rate. Reads PCM 8/16/24/32-bit and float32
    (FLEURS), mixing channels down. Raises ValueError for anything else."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    fmt = audio = None
    i = 12
    while i + 8 <= len(data):
        cid, size = data[i:i + 4], struct.unpack("<I", data[i + 4:i + 8])[0]
        body = data[i + 8:i + 8 + size]
        if cid == b"fmt ":
            fmt = struct.unpack("<HHIIHH", body[:16])
            if fmt[0] == 0xFFFE and len(body) >= 26:  # WAVE_FORMAT_EXTENSIBLE: the real tag follows
                fmt = (struct.unpack("<H", body[24:26])[0], *fmt[1:])
        elif cid == b"data":
            audio = body
        i += 8 + size + (size & 1)
    if fmt is None or audio is None:
        raise ValueError("WAV without fmt or data")
    tag, channels, rate, _, _, bits = fmt
    width = bits // 8
    n = len(audio) // (width * channels) * channels
    if tag == 3 and bits == 32:
        samples = [max(-32768, min(32767, int(v * 32767))) for v in struct.unpack(f"<{n}f", audio[:n * 4])]
    elif tag == 1 and bits in (8, 16, 24, 32):
        if bits == 8:
            samples = [(b - 128) << 8 for b in audio[:n]]
        elif bits == 16:
            samples = list(struct.unpack(f"<{n}h", audio[:n * 2]))
        elif bits == 24:
            samples = [int.from_bytes(audio[j:j + 3], "little", signed=True) >> 8 for j in range(0, n * 3, 3)]
        else:
            samples = [v >> 16 for v in struct.unpack(f"<{n}i", audio[:n * 4])]
    else:
        raise ValueError(f"unsupported WAV format {tag}/{bits}-bit")
    if channels > 1:
        samples = [sum(samples[j:j + channels]) // channels for j in range(0, len(samples), channels)]
    return struct.pack(f"<{len(samples)}h", *samples), rate


def resample(pcm: bytes, rate: int, to: int = SAMPLE_RATE) -> bytes:
    """Linear resampling of mono PCM16 (enough for speech recognition tests)."""
    if rate == to or not pcm:
        return pcm
    src = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    n = int(len(src) * to / rate)
    out = []
    for k in range(n):
        x = k * rate / to
        j = int(x)
        a, b = src[min(j, len(src) - 1)], src[min(j + 1, len(src) - 1)]
        out.append(int(a + (b - a) * (x - j)))
    return struct.pack(f"<{n}h", *out)


def read_pcm(path: Path) -> bytes:
    """A clip's audio as 16 kHz mono PCM16."""
    pcm, rate = to_pcm16(Path(path).read_bytes())
    return resample(pcm, rate)


# ---------- scoring ----------

def normalize(text: str) -> str:
    """For WER/CER and name matching: lowercase, Devanagari as Gujarati script, ઑ as ઓ, Gujarati
    digits as 0-9, no punctuation (। and ₹ too), digit groups without commas ("50,000" -> "50000")."""
    text = unicodedata.normalize("NFC", text).translate(dates.DEVANAGARI).translate(GUJARATI_DIGITS)
    text = text.lower().replace("ઑ", "ઓ").replace("ૉ", "ો")
    text = re.sub(r"(?<=\d)[,.](?=\d)", "", text)
    # (not re's \W: Gujarati vowel signs are marks, not word characters; FLEURS has zero-width spaces)
    text = "".join(" " if unicodedata.category(c)[0] in "PS" else c for c in text
                   if unicodedata.category(c) != "Cf")
    return " ".join(text.split())


def _edits(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer(expected: str, heard: str) -> float:
    ref, hyp = normalize(expected).split(), normalize(heard).split()
    return _edits(ref, hyp) / max(1, len(ref))


def cer(expected: str, heard: str) -> float:
    ref, hyp = list(normalize(expected)), list(normalize(heard))
    return _edits(ref, hyp) / max(1, len(ref))


def _name_heard(name: str, heard: str) -> bool:
    """The name, an alias of it, or a Gujarati word that the name matcher takes for it (with any
    case ending: "ગોંડલથી", "મનીષભાઈનો")."""
    text = normalize(heard)
    squashed = text.replace(" ", "")
    key = normalize(name)
    if key.replace(" ", "") in squashed:
        return True
    if any(normalize(a).replace(" ", "") in squashed for a in ALIASES.get(key, [])):
        return True
    if key.isascii():
        return False  # a Latin term: exact or an alias, not "similar"
    target = names.normalize(key)
    if not target:
        return False
    for word in text.split():
        for end in range(max(1, len(key) - 2), len(word) + 1):
            if names.similarity(word[:end], key) >= 0.75:
                return True
        if names.match(word, [key]):
            return True
    return False


def _digits_in(text: str) -> str:
    return re.sub(r"[\s,.\-/]", "", text.translate(dates.DEVANAGARI).translate(GUJARATI_DIGITS))


def _day(value) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value) if value else date.today()


def score(clip_meta, transcript: str) -> dict:
    """The checks for one clip. Each of amounts_ok, date_ok, names_ok, digits_ok is True/False, or
    None when the prompt has nothing of that kind (always None for a clip without a prompt).
    `failed` says what was missed, for the report."""
    m = clip_meta.meta() if isinstance(clip_meta, Clip) else dict(clip_meta)
    heard = transcript or ""
    prompt = BY_ID.get(m.get("prompt_id") or "")
    expected = prompt.text if prompt else m.get("text", "")
    out = {"amounts_ok": None, "date_ok": None, "names_ok": None, "digits_ok": None,
           "wer": round(wer(expected, heard), 4), "cer": round(cer(expected, heard), 4), "failed": []}
    if prompt is None:
        return out
    if prompt.amounts:
        got = guard._numbers(heard)
        missing = [a for a in prompt.amounts if a not in got]
        out["amounts_ok"] = not missing
        if missing:
            out["failed"].append(f"amount {', '.join(f'{a:,}' for a in missing)} (read {sorted(got) or 'none'})")
    if prompt.dated:
        day = _day(m.get("recorded_on"))
        want, got = set(dates.spans(prompt.text, day)), set(dates.spans(heard, day))
        out["date_ok"] = want == got
        if want != got:
            out["failed"].append(f"date {_spans(want)} (read {_spans(got)})")
    if prompt.names:
        missing = [n for n in prompt.names if not _name_heard(n, heard)]
        out["names_ok"] = not missing
        if missing:
            out["failed"].append(f"names {', '.join(missing)}")
    if prompt.digits:
        out["digits_ok"] = prompt.digits in _digits_in(heard)
        if not out["digits_ok"]:
            out["failed"].append(f"digits {prompt.digits}")
    return out


def _spans(spans) -> str:
    if not spans:
        return "none"
    return ", ".join(f"{a}..{'open' if b == dates.OPEN else b}" if a != b else str(a) for a, b in sorted(spans))


# ---------- the report ----------

CHECKS = [("amounts_ok", "amounts"), ("date_ok", "dates"), ("names_ok", "names"), ("digits_ok", "digits")]


def _cell(values: list) -> str:
    vals = [v for v in values if v is not None]
    if not vals:
        return "-"
    return f"{sum(vals)}/{len(vals)} ({100 * sum(vals) / len(vals):.0f}%)"


def _mean(values: list) -> str:
    return f"{sum(values) / len(values):.2f}" if values else "-"


def _table(title: str, groups: dict[str, list[dict]]) -> list[str]:
    lines = [f"### By {title}", "", "| " + title + " | clips | amounts | dates | names | digits | WER | CER |",
             "|---|---|---|---|---|---|---|---|"]
    for name, rows in sorted(groups.items()):
        scored = [r["scores"] for r in rows if r.get("scores")]
        cells = [_cell([s[k] for s in scored]) for k, _ in CHECKS]
        lines.append(f"| {name} | {len(rows)} | " + " | ".join(cells)
                     + f" | {_mean([s['wer'] for s in scored])} | {_mean([s['cer'] for s in scored])} |")
    return lines + [""]


def _md(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def report(results: list[dict], title: str = "Prisma hearing") -> str:
    """Markdown: accuracy overall and by kind, source, speaker and region; then every miss.
    Each result is {"meta": clip meta, "heard": text, "scores": score(...) or None, "error"?}."""
    ok = [r for r in results if r.get("scores")]
    lines = [f"# {title}", "", f"{len(results)} clips, {len(ok)} heard"
             + (f", {len(results) - len(ok)} failed to run" if len(ok) < len(results) else "") + ".", ""]
    lines += ["| check | accuracy |", "|---|---|"]
    for key, label in CHECKS:
        lines.append(f"| {label} | {_cell([r['scores'][key] for r in ok])} |")
    lines.append(f"| mean WER | {_mean([r['scores']['wer'] for r in ok])} |")
    lines.append(f"| mean CER | {_mean([r['scores']['cer'] for r in ok])} |")
    lines.append("")
    lines.append("WER compares with the prompt's words, so an amount Prisma writes as digits counts as wrong "
                 "words even when our reader gets it right; the checks above are the target.")
    lines.append("")

    def kind(r):
        p = BY_ID.get(r["meta"].get("prompt_id") or "")
        return p.kind if p else "(no prompt)"

    for title_, key in [("kind", kind), ("source", lambda r: r["meta"].get("source") or "?"),
                        ("speaker", lambda r: r["meta"].get("speaker") or "?"),
                        ("region", lambda r: r["meta"].get("region") or "(none)")]:
        groups = defaultdict(list)
        for r in results:
            groups[key(r)].append(r)
        lines += _table(title_, groups)

    misses = [r for r in ok if r["scores"]["failed"]]
    lines += [f"## Misses ({len(misses)})", "", "| id | expected | heard | failed |", "|---|---|---|---|"]
    for r in misses:
        m = r["meta"]
        lines.append(f"| {m.get('source')}/{m.get('id')} | {_md(m.get('text'))} | {_md(r.get('heard'))} | "
                     f"{_md('; '.join(r['scores']['failed']))} |")
    errors = [r for r in results if not r.get("scores")]
    if errors:
        lines += ["", f"## Not run ({len(errors)})", "", "| id | error |", "|---|---|"]
        for r in errors:
            lines.append(f"| {r['meta'].get('source')}/{r['meta'].get('id')} | {_md(r.get('error'))} |")
    return "\n".join(lines) + "\n"
