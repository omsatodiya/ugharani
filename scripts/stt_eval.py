"""Phase 3: send each evaluation clip through Prisma as a call would, and score what comes back.

    uv run python scripts/stt_eval.py --limit 10 --run smoke
    uv run python scripts/stt_eval.py --source synthetic,recorded --keyterms none --run no-terms
    uv run python scripts/stt_eval.py --language indic-auto --run auto
    uv run python scripts/stt_eval.py --rest --run rest            # the batch API, to compare

Each clip is one live session with the call's own headers (gnani.live_headers: language, ITN,
VAD), streamed in 32 ms frames at real speed (--speed to go faster), then 1.5 s of silence; every
transcript until the stream goes quiet is the heard text. Writes out/stt_eval/<run>.json and
<run>.md (hearing.report). Each session is paid: the run says how many it will open (one per
clip, up to ATTEMPTS per clip with retries) and never opens more than --max-sessions in all: a
retry past that is not made, and its clip is reported not run.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from ugharani import db, gnani, hearing  # noqa: E402
from ugharani.config import ledger_db_path  # noqa: E402
from ugharani.followup import DEFAULTS, get_settings  # noqa: E402

DATA = Path(os.getenv("STT_DATA", "out/stt_data"))
OUT = Path("out/stt_eval")
SILENCE_AFTER = 1.5   # seconds of silence after the clip, so Prisma's VAD ends the utterance
QUIET = 4.0           # no event for this long after the silence: the stream is done
MAX_WAIT = 60.0       # a session never takes longer than this beyond the audio itself
RATE = gnani.TTS_SAMPLE_RATE * 2  # bytes per second of PCM16


def business_name() -> tuple[str, str]:
    """The business name a call says: the owner's saved one if there is a ledger, else the
    default; and where it came from."""
    path = Path(ledger_db_path())
    if path.is_file():
        conn = db.connect(str(path))
        try:
            return get_settings(conn)["business_name_spoken"], f"the owner's, from {path}"
        finally:
            conn.close()
    return DEFAULTS["business_name_spoken"], "the default: no ledger"


def call_terms() -> list[str]:
    """What a call sends, minus the customer's name, firm and city (the clip's answers)."""
    name, where = business_name()
    print(f"business name: {name} ({where})")
    return [name, *hearing.PAYMENT_TERMS]


def load_substitutions(path: Path) -> list[dict]:
    """The --substitutions file, checked as Prisma would (ValueError if it isn't a valid map)."""
    try:
        rules = json.loads(path.read_text(encoding="utf-8"))
        gnani.check_substitutions(rules)
    except (OSError, ValueError, gnani.GnaniError) as e:
        raise ValueError(f"{path}: {e}") from None
    return rules


def keyterms(option: str) -> list[str] | None:
    if option == "call":
        return call_terms()
    if option == "none":
        return None
    return [t.strip() for t in Path(option).read_text(encoding="utf-8").splitlines() if t.strip()]


ATTEMPTS, RETRY_PAUSE = 2, 3.0


async def hear_live(pcm: bytes, terms: list[str] | None, substitutions: list[dict] | None = None,
                    speed: float = 1.0, quiet: float | None = None) -> dict:
    """One Prisma live session for one clip: {"heard", "detected_language_code", "errors"}."""
    quiet = QUIET if quiet is None else quiet
    texts, langs, errors = [], [], []
    frame_time = gnani.FRAME_BYTES / RATE / speed
    audio = pcm + bytes(int(SILENCE_AFTER * RATE) // gnani.FRAME_BYTES * gnani.FRAME_BYTES)
    async with gnani.live_stt(terms, substitutions) as stt:
        async def feed():
            start = time.monotonic()
            for k, i in enumerate(range(0, len(audio), gnani.FRAME_BYTES)):
                frame = audio[i:i + gnani.FRAME_BYTES]
                await stt.send(frame + bytes(gnani.FRAME_BYTES - len(frame)))  # (a whole last frame)
                delay = start + (k + 1) * frame_time - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)

        feeder = asyncio.create_task(feed())
        events = stt.events().__aiter__()
        nxt = None
        give_up = time.monotonic() + len(audio) / RATE / speed + MAX_WAIT
        try:
            while time.monotonic() < give_up:
                if nxt is None:
                    nxt = asyncio.ensure_future(anext(events))
                waiting = {nxt} if feeder.done() else {nxt, feeder}
                done, _ = await asyncio.wait(waiting, timeout=None if not feeder.done() else quiet,
                                             return_when=asyncio.FIRST_COMPLETED)
                if feeder in done:
                    feeder.result()  # (a failed send ends the session with its error)
                if nxt in done:
                    try:
                        event = nxt.result()
                    except StopAsyncIteration:
                        if not feeder.done():  # (closed while the clip was still being sent)
                            raise gnani.GnaniError("live STT closed mid-clip") from None
                        break  # Gnani closed the stream
                    nxt = None
                    if event.get("type") == "transcript" and (event.get("text") or "").strip():
                        texts.append(event["text"].strip())
                        if event.get("detected_language_code"):
                            langs.append(event["detected_language_code"])
                    elif event.get("type") == "error":
                        errors.append(event.get("message") or str(event))
                elif not done:
                    break  # quiet: everything said has come back
        finally:
            for task in (feeder, nxt):
                if task is not None and not task.done():
                    task.cancel()
    return {"heard": " ".join(texts), "detected_language_code": ",".join(dict.fromkeys(langs)) or None,
            "errors": errors}


async def hear_rest(clip: hearing.Clip, terms: list[str] | None) -> dict:
    payload = await gnani.transcribe(hearing.wav_bytes(clip.pcm()), f"{clip.id}.wav",
                                     bias=gnani.bias_words(terms) if terms else None)
    return {"heard": payload.get("transcript") or "", "detected_language_code": payload.get("detected_language_code"),
            "errors": []}


BUDGET_USED = "session budget used"


async def evaluate(clips: list[hearing.Clip], terms: list[str] | None, substitutions: list[dict] | None = None,
                   speed: float = 1.0, concurrency: int = 3, rest: bool = False, quiet: float | None = None,
                   max_sessions: int | None = None) -> list[dict]:
    """Every clip heard and scored, in the clips' order. A failed clip is kept with its error, never
    scored. At most max_sessions sessions are opened in all, retries included (a REST attempt
    counts as gnani.STT_ATTEMPTS, as it may retry a busy gateway)."""
    gate = asyncio.Semaphore(max(1, concurrency))
    done = 0
    cost = gnani.STT_ATTEMPTS if rest else 1
    budget = {"left": max_sessions if max_sessions is not None else float("inf")}

    async def one(clip: hearing.Clip) -> dict:
        nonlocal done
        result = {"meta": clip.meta(), "heard": "", "scores": None, "detected_language_code": None}
        async with gate:
            started = time.monotonic()
            got = None
            for attempt in range(ATTEMPTS):  # (a dropped connection is retried, not scored)
                if budget["left"] < cost:
                    got = None
                    result["error"] = BUDGET_USED
                    break
                budget["left"] -= cost
                try:
                    got = await (hear_rest(clip, terms) if rest
                                 else hear_live(clip.pcm(), terms, substitutions, speed, quiet))
                    if got["heard"].strip() or attempt + 1 == ATTEMPTS:
                        break
                    # (nothing at all for a clip of speech: a session that went quiet, tried again)
                    await asyncio.sleep(RETRY_PAUSE)
                except Exception as e:  # (any failure is this clip's; Ctrl-C and cancelling still stop the run)
                    got = None
                    result["error"] = f"{type(e).__name__}: {e}"
                    if attempt + 1 < ATTEMPTS:
                        await asyncio.sleep(RETRY_PAUSE)
            if got is not None and not got["heard"].strip() and got["errors"]:
                # (Prisma said only errors: the clip wasn't heard, so it isn't scored as a miss)
                result.update(error="Prisma sent only errors", stt_errors=got["errors"])
            elif got is not None:
                result.pop("error", None)
                try:
                    result.update(heard=got["heard"], detected_language_code=got["detected_language_code"],
                                  scores=hearing.score(clip, got["heard"]))
                except Exception as e:
                    result.update(scores=None, error=f"scoring failed: {type(e).__name__}: {e}")
                if got["errors"]:
                    result["stt_errors"] = got["errors"]
            result["seconds"] = round(time.monotonic() - started, 2)
        done += 1
        failed = result.get("error") or "; ".join((result["scores"] or {}).get("failed", [])) or "ok"
        print(f"[{done}/{len(clips)}] {clip.source}/{clip.id}: {result['heard'] or '(nothing)'}  -> {failed}",
              flush=True)
        return result

    return await asyncio.gather(*(one(c) for c in clips))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", help="comma-separated: recorded, synthetic, fleurs (default: all)")
    parser.add_argument("--limit", type=int, help="only the first N clips")
    parser.add_argument("--concurrency", type=int, default=3, help="parallel sessions (default 3)")
    parser.add_argument("--speed", type=float, default=1.0, help="stream faster than real time (default 1.0)")
    parser.add_argument("--keyterms", default="call", help="call (the call's generic terms), none, or a file")
    parser.add_argument("--substitutions", type=Path,
                        help='a JSON file: [{"patterns": [...], "replacement": "..."}], at most 10 rules')
    parser.add_argument("--language", help="override STT_LANGUAGE for this run (e.g. indic-auto)")
    parser.add_argument("--rest", action="store_true", help="the batch API (gnani.transcribe) instead")
    parser.add_argument("--max-sessions", type=int, default=200,
                        help="never open more sessions than this, retries included (default 200)")
    parser.add_argument("--run", default=datetime.now().strftime("%Y%m%d-%H%M"), help="name of the result files")
    parser.add_argument("--data", type=Path, default=DATA, help=argparse.SUPPRESS)
    parser.add_argument("--out", type=Path, default=OUT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.speed <= 0:
        parser.error("--speed must be above 0")
    substitutions = None
    if args.substitutions:
        try:
            substitutions = load_substitutions(args.substitutions)
        except ValueError as e:
            parser.error(f"--substitutions: {e}")
    if substitutions and args.rest:
        parser.error("--substitutions is for the live API")
    sources = [s.strip() for s in args.source.split(",") if s.strip()] if args.source else None
    clips = hearing.load_clips(args.data, sources)[:args.limit]
    if not clips:
        print(f"no clips under {args.data} (scripts/stt_data.py makes them)")
        return 0
    terms = keyterms(args.keyterms)
    if args.language:
        os.environ["STT_LANGUAGE"] = args.language
    what = "REST requests" if args.rest else "live Prisma sessions"
    cost = gnani.STT_ATTEMPTS if args.rest else 1  # (a REST attempt may retry a busy gateway)
    need, worst = len(clips) * cost, len(clips) * cost * ATTEMPTS
    print(f"{len(clips)} clips: {need} {what}, at worst {worst} with retries; at most {args.max_sessions} "
          f"(--max-sessions) ({gnani.stt_languages()}, keyterms={args.keyterms}"
          f"{', substitutions' if substitutions else ''}, {args.concurrency} at a time, speed {args.speed}x)")
    if need > args.max_sessions:
        print(f"refused: {need} is above --max-sessions {args.max_sessions}")
        return 2
    # gnani._spend caps paid calls per process (a public server's guard); this run has its own cap.
    os.environ["GNANI_DAILY_LIMIT"] = str(max(int(os.getenv("GNANI_DAILY_LIMIT", "150")),
                                             min(worst, args.max_sessions) + 5))

    results = asyncio.run(evaluate(clips, terms, substitutions, args.speed, args.concurrency, args.rest,
                                   max_sessions=args.max_sessions))
    args.out.mkdir(parents=True, exist_ok=True)
    settings = {"run": args.run, "language": gnani.stt_languages(), "keyterms": terms, "substitutions": substitutions,
                "rest": args.rest, "speed": args.speed, "at": datetime.now().isoformat(timespec="seconds")}
    (args.out / f"{args.run}.json").write_text(
        json.dumps({"settings": settings, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    title = f"Prisma hearing: {args.run} ({settings['language']}, {'REST' if args.rest else 'live'}, " \
            f"keyterms {args.keyterms})"
    (args.out / f"{args.run}.md").write_text(hearing.report(results, title), encoding="utf-8")
    print(f"wrote {args.out / args.run}.json and .md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
