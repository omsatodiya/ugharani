"""Timbre's time to first audio: SSE (what calls use) against the realtime websocket, same sentences.

    uv run python scripts/tts_trial.py [--rounds 2]

Each round says every sentence once each way, alternating which goes first. SSE reuses one
kept-open HTTP connection (as a call does); the websocket is opened once and reused for all the
sentences of a round, as a call would. Costs Timbre credits: 2 x rounds x sentences requests.
"""

import argparse
import asyncio
import base64
import json
import statistics
import sys
import time
from pathlib import Path

import httpx
import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from ugharani import gnani  # noqa: E402
from ugharani.config import get_settings  # noqa: E402

# Lines like hers on a call, none of them cached clips. Made-up amounts and dates.
SENTENCES = [
    "₹1,20,000 નું પેમેન્ટ આજે આપવાનું હતું, તો એ ક્યારે મોકલશો?",
    "તો 5 ડિસેમ્બરે ₹50,000 RTGS, બરાબર ને?",
    "કંઈ વાંધો નહીં, હું શેઠને જણાવી દઉં છું.",
    "UTR નંબર હોય તો WhatsApp પર મોકલી દેજો ને.",
    "બાકીના ₹70,000 ક્યારે થઈ જશે?",
    "સારું, આભાર રમેશભાઈ. આવજો.",
]


async def sse_first(text: str) -> tuple[float, float, float]:
    """(first audio, all of it, seconds of speech)"""
    t0, first, size = time.monotonic(), None, 0
    async for chunk in gnani._synthesize_stream(text, None, None):  # (read to the end, as a call does)
        first = first or time.monotonic() - t0
        size += len(chunk)
    return first, time.monotonic() - t0, size / 32000


class Realtime:
    """One open Timbre websocket; one request at a time."""

    def __init__(self, ws):
        self.ws = ws

    async def first(self, text: str) -> tuple[float, float, float]:
        gnani._spend()
        t0 = time.monotonic()
        await self.ws.send(json.dumps(gnani._tts_body(text)))
        first, started, size = None, False, 0
        async for raw in self.ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            if not started:  # (Timbre ends a request with two "complete" messages: skip the last one's)
                started = kind == "start"
                if kind == "error":
                    raise gnani.GnaniError(f"TTS error: {msg.get('message')}")
                continue
            if kind == "audio" and msg.get("data", {}).get("audio"):
                first = first or time.monotonic() - t0
                size += len(base64.b64decode(msg["data"]["audio"]))
            elif kind == "error":
                raise gnani.GnaniError(f"TTS error: {msg.get('message')}")
            if kind == "complete" or msg.get("data", {}).get("is_final"):
                break
        else:
            raise gnani.GnaniError(f"websocket closed: {self.ws.close_code} {self.ws.close_reason}")
        if first is None:
            raise gnani.GnaniError("no audio over the websocket")
        return first, time.monotonic() - t0, size / 32000


async def connect(url: str, key: str):
    return await websockets.connect(url, additional_headers={"X-API-Key-ID": key}, open_timeout=10,
                                    max_size=2**22)


async def main(rounds: int) -> None:
    s = get_settings()
    url = s.gnani_base_url.replace("https://", "wss://").replace("http://", "ws://") + "/api/v1/tts"
    times: dict[str, list[tuple[float, float, float]]] = {"sse": [], "websocket": []}
    tried = {"sse": 0, "websocket": 0}
    connect_times = []
    stop = False
    for r in range(rounds):
        if stop:
            break
        t0 = time.monotonic()
        try:
            realtime = Realtime(await connect(url, s.gnani_api_key))
        except (websockets.InvalidHandshake, OSError, TimeoutError) as e:
            print(f"round {r + 1}: websocket could not open ({e!r}); stopping here")
            break
        connect_times.append(time.monotonic() - t0)
        try:
            for i, text in enumerate(SENTENCES):
                order = ["sse", "websocket"] if (i + r) % 2 == 0 else ["websocket", "sse"]
                got = {}
                for way in order:
                    tried[way] += 1
                    try:
                        got[way] = await asyncio.wait_for(
                            sse_first(text) if way == "sse" else realtime.first(text), timeout=20)
                    except (TimeoutError, gnani.GnaniError, websockets.ConnectionClosed, OSError,
                            httpx.HTTPError) as e:
                        print(f"round {r + 1}: {way} FAILED ({e!r}): {text[:40]}")
                        got[way] = None
                        if way == "websocket":  # (its tail would be read as the next answer)
                            await realtime.ws.close()
                            try:
                                realtime = Realtime(await connect(url, s.gnani_api_key))
                            except (websockets.InvalidHandshake, OSError, TimeoutError) as e:
                                print(f"round {r + 1}: websocket could not reopen ({e!r}); stopping here")
                                stop = True
                                break
                        continue
                    times[way].append(got[way])
                if stop:
                    break
                print(f"round {r + 1}: " + "  ".join(
                    f"{w} first {g[0]:.2f}s done {g[1]:.2f}s ({g[2] / g[1]:.1f}x)" if g else f"{w} failed"
                    for w, g in got.items()) + f"  {text[:30]}")
        finally:
            await realtime.ws.close()
    print()
    for way, values in times.items():
        if not values:
            print(f"{way:<10} no successful requests")
            continue
        firsts, speeds = [v[0] for v in values], [v[2] / v[1] for v in values]
        print(f"{way:<10} first audio median {statistics.median(firsts):.2f}s (max {max(firsts):.2f}s); "
              f"speed median {statistics.median(speeds):.1f}x real time (slowest {min(speeds):.1f}x); "
              f"{len(values)} of {tried[way]} ok")
    if connect_times:
        print(f"websocket connect (once per call): median {statistics.median(connect_times):.2f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=2)
    args = ap.parse_args()
    if args.rounds < 1:
        ap.error("--rounds must be at least 1")
    asyncio.run(main(args.rounds))
