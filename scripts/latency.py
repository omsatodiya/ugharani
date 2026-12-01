"""How fast she answers, over the last calls: each stage's median, 90th percentile and slowest.

    uv run python scripts/latency.py [--server http://localhost:8000] [--calls 10] [--since ID]

Reads the timings saved with each call (live.TurnTiming), in ms from the customer stopping:
transcript (Gnani's words arrive), sound (her first audio: an ack, a filler or the reply), llm
(Gemini's first segment), words (her first real words); and tts, a duration, not from the stop:
Timbre's own time to first audio for those words (0 for a clip). Needs the server running.
The phone adds its ~60 ms jitter buffer and the network on top. Costs nothing.

Phase 4 target: median `sound` <= 1.5 s, and no turn over 3 s.
"""

import argparse
import math
import statistics
import sys

import httpx

sys.stdout.reconfigure(encoding="utf-8")

STAGES = ("transcript", "sound", "llm", "words", "tts")
TARGET_MEDIAN, TARGET_MAX = 1500, 3000


def pct(values: list[int], p: float) -> int:
    """The p-th percentile, nearest rank."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def summary(calls: list[dict]) -> list[str]:
    turns = [t for c in calls for t in c.get("timings") or []]
    if not turns:
        return ["no timed turns"]
    out = [f"{len(calls)} calls, {len(turns)} answered turns "
           f"({sum(bool(t.get('commit')) for t in turns)} committed early, "
           f"{sum(bool(t.get('est')) for t in turns)} with the stop estimated, "
           f"{sum(bool(t.get('over')) for t in turns)} said over her and timed from her end)", "",
           f"{'stage':<11}{'turns':>6}{'median':>9}{'p90':>8}{'max':>8}"]
    for stage in STAGES:
        values = [t[stage] for t in turns if isinstance(t.get(stage), int)]
        if values:
            out.append(f"{stage:<11}{len(values):>6}{statistics.median(values) / 1000:>8.2f}s"
                       f"{pct(values, 90) / 1000:>7.2f}s{max(values) / 1000:>7.2f}s")
    sound = [t["sound"] for t in turns if isinstance(t.get("sound"), int)]
    ok = statistics.median(sound) <= TARGET_MEDIAN and max(sound) <= TARGET_MAX
    out += ["", f"target (median sound <= {TARGET_MEDIAN / 1000:.1f}s, none over {TARGET_MAX / 1000:.0f}s): "
            + ("met" if ok else "NOT met")]
    slow = [(c["id"], t) for c in calls for t in c.get("timings") or [] if t.get("sound", 0) > TARGET_MAX]
    for call_id, t in slow:
        out.append(f"  slow: call {call_id} at {t['at']}s: " + ", ".join(f"{k} {v}" for k, v in t.items() if k != "at"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--calls", type=int, default=10, help="the last N calls with timings")
    ap.add_argument("--since", type=int, default=0, help="only calls with an id above this")
    args = ap.parse_args()
    if not 1 <= args.calls <= 500:
        ap.error("--calls must be 1-500")
    calls = httpx.get(f"{args.server.rstrip('/')}/calls", params={"limit": args.calls, "timed": "true"},
                      timeout=30).json()
    calls = [c for c in calls if c["id"] > args.since]
    print("\n".join(summary(calls)))


if __name__ == "__main__":
    main()
