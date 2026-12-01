"""A live follow-up call: the customer's voice in, the agent's voice out.

    phone page --PCM--> server --frames--> Gnani live STT --transcript--> Gemini (stream)
    phone page <--PCM-- server <--Timbre audio, sentence by sentence--------'

The browser phone is a stand-in for a phone line: everything here sees only 16 kHz PCM16
frames in and out, so a telephony media stream could replace it later.

Turn-taking, as a person on the phone would do it:
- wait a moment for the customer's "હેલો" before the opening line
- while the agent's reply is still being written, more speech from the customer restarts it
- a reply starts with a short acknowledgement ("જી.") from a bundled clip; a filler covers a slow one
- audio is fetched a segment ahead and held back a moment, so speech never breaks up mid-word
- talked over: she pauses at once (our own speech detector, ~0.2 s); then her own echo, "હા"/"હં"
  or a cough let her go on where she paused, while real words stop her and get an answer
  (see docs/live-calls.md)
- long silence: "હેલો? સાંભળાય છે?", then a polite goodbye
- the agent ends the call with agent.END; a hard time limit protects the credits
"""

import asyncio
import difflib
import json
import logging
import os
import random
import re
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date

from ugharani import agent, gnani, guard, llm, speech, vad
from ugharani.lang import gu
from ugharani.lang.gu import (ACK, ACKS, BACKCHANNEL, FILLERS, HELLO, HELLO_SHORT, LINE_DROP_BYE,  # noqa: F401
                               NO_ANSWER_BYE, SORRY, YES)
from ugharani.lang.gu import HOLD_WORDS as HOLD

log = logging.getLogger("uvicorn.error")

BYTES_PER_SECOND = gnani.TTS_SAMPLE_RATE * 2  # 16 kHz mono PCM16

# Timings in seconds; tests shorten them.
GREETING_WAIT = 1.2    # how long to wait for the customer's "હેલો" before speaking first
GREETING_HEARD = 4.0   # once they started saying something, wait this long for the transcript
GREETING_REPLY = 4.0   # after "હેલો રમેશભાઈ?", how long to wait for their answer
LEAD_IN_GRACE = 1.5    # Gemini's first words this long after the intro ends at the latest, else a fixed ask
FILLER_AFTER = 1.6     # reply not started by then: say a filler (the reply's own "જી." usually comes first)
FILLER_AFTER_HER = 0.8  # ...or, if she was still talking then, this long after she stops
PREBUFFER = 0.4        # audio held back before a segment starts, so the phone never runs dry mid-word
NO_REPLY = 8.0         # silence after the agent finishes before "hello?"
MAX_CALL = 240.0       # then wrap up, whatever is going on
ECHO_MARGIN = 0.4      # speech starting this close to the end of the agent's audio still counts
AFTER_LAST_WORD = 0.6  # pause after the goodbye before the line drops
DUCK_MAX = 2.0         # her voice dips when talked over; back up if no words follow by then
ECHO_ONSET = 0.6       # her own voice reaches the mic this soon after she starts: no ducking yet
ECHO_TAIL = 0.2        # speech starting this soon after she stops may still be her echo
ECHO_DELAY = 0.8       # her voice reaches the mic (and Gnani's VAD fires) at most this late
FILLER_GAP = 4.0       # at most one filler this often
ANSWER_EARLY = 1.5     # words heard this close to the end of her question are its answer
ECHO_WINDOW = 15.0     # an overheard transcript is compared with what she said this recently
ECHO_SIMILARITY = 0.6  # share of its letters lining up with her lines: above this it's her own echo
ECHO_NEW_RUN = 12      # ...unless this many letters in a row line up with nothing she said (their words)
RESUME_AFTER = 0.6     # paused, they stopped, and Gnani heard no speech: go on this soon (a cough)
WORDS_WAIT = 2.0       # paused, they stopped, Gnani heard speech: wait this long for its words
PAUSE_MAX = 8.0        # paused this long and still talking: they have the floor; she stops
HOLD_WAIT = 60.0       # "એક મિનિટ": she waits this long in silence before "હેલો?"

# Said the moment their words arrive, before Gemini has written anything (Phase 4): neutral, so
# they fit any answer ("સારું." or "બરાબર." would agree before she knows what was said).
ACK_AT_ONCE = ["જી.", "હા જી."]

FIXED_LINES = [*FILLERS, *ACKS, HELLO, HELLO_SHORT, NO_ANSWER_BYE, SORRY, LINE_DROP_BYE, agent.HOLD]


def time_up_bye(settings: dict) -> str:
    return gu.time_up_bye(settings["owner_name"])


SENTENCE_END = re.compile(r"(?<=[.?!।])\s+")


async def sentences(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
    """Re-cut a token stream into whole sentences, so each can be spoken as soon as it is complete."""
    buf = ""
    async for chunk in chunks:
        buf += chunk
        *done, buf = SENTENCE_END.split(buf)
        for s in done:
            if s.strip():
                yield s.strip()
    if buf.strip():
        yield buf.strip()


GROUP_CHARS = 160  # up to this much is spoken in one Timbre request: one intonation, no seams


async def segments(sents: AsyncIterator[str]) -> AsyncIterator[str]:
    """What to synthesise in one go.

    A leading acknowledgement goes alone (it plays from a bundled clip at once). So does the first
    sentence after it: Timbre starts a short text sooner (~0.5 s vs ~1 s for a long one), which
    keeps the pause after "જી." short. The rest goes together, split at sentence ends only when long.
    """
    group, opened, led = "", False, False
    async for s in sents:
        if not opened:
            opened = True
            if s in ACKS:
                yield s
                continue
        if not led:  # the first real sentence: alone, so it starts fast
            led = True
            yield s
            continue
        if group and len(group) + 1 + len(s) > GROUP_CHARS:
            yield group
            group = s
        else:
            group = f"{group} {s}".strip()
    if group:
        yield group


def drop_ack(sentence: str) -> str:
    """After a filler, 'જી, ... હા, 10 તારીખે' would stutter: drop the reply's own opening acknowledgement."""
    rest = ACK.sub("", sentence, count=1)
    return rest if rest.strip() else sentence


# ---------- talked over: echo, listening noises, or an interruption ----------

def _words(text: str) -> list[str]:
    """Letters, vowel signs and digits only, split into words. (Python's \\w would drop Gujarati
    vowel signs, turning "હા" into "હ".) So "₹1,20,000" heard back as "1,20,000" still matches."""
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in text.lower())
    return kept.split()


def similarity(heard: str, said: str) -> float:
    """Share of the heard text's letters that line up, in order and in runs of 3+, with what was said.

    Her echo comes back as long runs of her own words (even when Gnani splits them differently:
    "પોલી પ્લાસ્ટ" for "પોલીપ્લાસ્ટ"); someone else's sentence only shares scattered bits.
    """
    h, s = "".join(_words(heard)), "".join(_words(said))
    if not h:
        return 0.0
    blocks = difflib.SequenceMatcher(None, h, s, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 3) / len(h)


# Her words Gnani writes back in Latin letters, as she says them.
LATIN_AS_SHE_SAYS = {"hello": "હેલો", "hallo": "હેલો", "ok": "ઓકે", "okay": "ઓકે", "sorry": "સોરી",
                     "payment": "પેમેન્ટ", "cheque": "ચેક", "bank": "બેંક"}


def echoes(heard: str, said: str) -> bool:
    """Is `heard` her own voice coming back? Up to 3 words must be her words in that order (short
    phrases like "હા બોલો" share letters with anything); longer ones must line up with her lines."""
    words, her = _words(heard), _words(said)
    if not words:
        return False
    if any(w in LATIN_AS_SHE_SAYS for w in words):
        # Gnani writes some of her words in Latin letters ("હેલો" comes back as "Hello"), which
        # share no letters with hers: read those few as she wrote them. Any other Latin word
        # ("RTGS tomorrow") stays, and counts as theirs.
        words = [LATIN_AS_SHE_SAYS.get(w, w) for w in words]
        heard = " ".join(words)
    if len(words) <= 3:
        return any(her[i:i + len(words)] == words for i in range(len(her) - len(words) + 1))
    return similarity(heard, said) >= ECHO_SIMILARITY and new_run(heard, said) < ECHO_NEW_RUN


def new_run(heard: str, said: str) -> int:
    """The longest stretch of the heard letters that lines up with nothing she said. Her echo
    misheard is scattered slips; their words merged into her echo ("...મોકલશો? UTR હું સાંજે
    મોકલી દઈશ") are a whole new stretch."""
    h, s = "".join(_words(heard)), "".join(_words(said))
    covered = [False] * len(h)
    for b in difflib.SequenceMatcher(None, h, s, autojunk=False).get_matching_blocks():
        if b.size >= 3:
            covered[b.a:b.a + b.size] = [True] * b.size
    longest = run = 0
    for c in covered:
        run = 0 if c else run + 1
        longest = max(longest, run)
    return longest


def said_yes(text: str) -> bool:
    """Did they answer "હેલો રમેશભાઈ?" with a yes ("હા", "હા બોલો", "હેલો")? Not: "કોણ?", "ના, એ બહાર છે"."""
    words = _words(text)
    return bool(words) and words[0] in YES and "ના" not in words


def asks_to_hold(text: str) -> bool:
    """"એક મિનિટ", "હોલ્ડ કરો", "એક મિનિટ, હું બિલ જોઈ લઉં": they'll be back; not something to answer.
    Not "બે મિનિટ પછી ફોન કરો": that is a call-back, for Gemini to answer."""
    return len(_words(text)) <= 7 and bool(HOLD.search(text)) and not agent.asks_for_callback(text)


def is_backchannel(text: str) -> bool:
    """One or two listening words ("હા", "હા હા", "હા જી"), not something to answer."""
    words = _words(text)
    return 0 < len(words) <= 2 and (" ".join(words) in BACKCHANNEL or all(w in BACKCHANNEL for w in words))


async def _once(pcm: bytes) -> AsyncIterator[bytes]:
    yield pcm


class Audio(asyncio.Queue):
    """One segment's audio as it is fetched: chunks, then None (or an exception)."""

    def __init__(self, cached: bool):
        super().__init__()
        self.cached = cached  # a clip on disk: all of it is there at once
        self.first_audio: float | None = None  # Timbre's time to first audio (0 for a clip)


# ---------- how long she takes to answer (Phase 4) ----------

STOP_LAG = vad.STOP_QUIET * vad.WINDOW / BYTES_PER_SECOND  # our detector says "stop" this long after the last word
GNANI_SILENCE = 0.5  # Gnani closes an utterance after this much silence (x-min-silence-ms)
STOP_SEEN = 3.0      # a "stop" this long before the transcript is still the end of these words


def ack_enabled() -> bool:
    """Say "જી." the moment their words arrive (ACK_AT_ONCE=0: wait for Gemini's)."""
    return os.getenv("ACK_AT_ONCE", "1").strip() not in ("0", "false")


def commit_enabled() -> bool:
    """Close Gnani's utterance when our detector hears them stop (STT_COMMIT=0: wait for Gnani)."""
    return os.getenv("STT_COMMIT", "1").strip() not in ("0", "false")


class TurnTiming:
    """When each stage of one answer happened: the customer stopped, Gnani's words arrived, her
    first sound, Gemini's first segment, her first real words. Saved with the call in ms from stopped."""

    def __init__(self, stopped: float, estimated: bool, transcript: float, started: float, committed: bool):
        self.stopped, self.estimated, self.committed, self.started = stopped, estimated, committed, started
        self.times: dict[str, float] = {"transcript": transcript}
        self.tts: float | None = None
        self.over = False  # they spoke over her: timed from the end of her audio

    def mark(self, stage: str, at: float) -> None:
        self.times.setdefault(stage, at)  # (the first time counts)

    def shift_after(self, at: float, by: float) -> None:
        """Her audio from `at` on was held (paused) for `by` seconds: it plays that much later."""
        if self.over and self.stopped > at:  # (timed from the end of her audio, which moved too)
            self.stopped += by
        for stage in ("sound", "words"):
            if self.times.get(stage, at) > at:
                self.times[stage] += by

    def drop_after(self, at: float) -> None:
        """Her audio from `at` on was cleared before it played: forget the times it set."""
        for stage in ("sound", "words"):
            if self.times.get(stage, at) > at:
                del self.times[stage]
        if "words" not in self.times:
            self.tts = None

    def record(self) -> dict:
        out = {"at": round(self.stopped - self.started, 1)}
        out |= {stage: max(0, round((at - self.stopped) * 1000)) for stage, at in self.times.items()}
        if self.tts is not None:
            out["tts"] = round(self.tts * 1000)
        out["commit"] = self.committed
        if self.estimated:
            out["est"] = True
        if self.over:
            out["over"] = True
        return out


class LiveCall:
    """One answered call. `send_audio` / `send_event` reach the customer's phone."""

    def __init__(self, settings: dict, customer: dict, today: date, last_call: dict | None,
                 send_audio: Callable[[bytes], Awaitable[None]], send_event: Callable[[dict], Awaitable[None]]):
        self.settings, self.customer, self.today, self.last_call = settings, customer, today, last_call
        self._send_audio, self._send_event = send_audio, send_event
        self.history: list[dict] = []  # [{"who": "agent" | "customer", "text": ...}]
        self.ended_by: str | None = None  # agent, customer, no_answer, time_up, line_drop
        self.done = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._started = self._loop.time()
        self._speaking_until = 0.0  # when the audio sent so far finishes playing on the phone
        self._heard_at: float | None = None  # the customer started talking (VAD), no transcript yet
        self._over_agent = False  # ...and the agent's audio was still playing then: likely echo
        self._last_heard = self._started
        self._turn: asyncio.Task | None = None
        self._turn_spoke = False
        self._filled = False
        self._last_filler: str | None = None  # never the same filler twice in a row
        self._filler_at = -FILLER_GAP
        self._stretch_start = 0.0  # when she last started talking after a silence
        self._lead = 0.0  # at the customer's speech_start: how much of her audio was left (<0: she'd stopped)
        self._again = False  # the customer spoke again while a reply was already being spoken
        self._prompted = False  # said "hello?" since the customer last spoke
        self._hold_until = 0.0  # asked her to hold ("એક મિનિટ"): no "hello?" before then
        self._ending = False
        self._carry = b""
        self._fetches: set[asyncio.Task] = set()  # audio being fetched ahead of playing
        # What the phone plays when: [{"text", "start", "end"}] per segment, for echo and interruptions.
        self._timeline: list[dict] = []
        self._ducked = False
        self._protected_until = 0.0  # the intro plays until then and can't be interrupted
        self._stage = "hello"  # hello -> greeting (asked for them by name) -> talk
        self._unduck_timer: asyncio.Task | None = None
        self._voice = vad.Voice()  # is the customer talking, from their audio
        self._paused_at: float | None = None  # the phone holds her audio since then
        self._unpaused = asyncio.Event()
        self._unpaused.set()
        self._pause_watch: asyncio.Task | None = None
        self.flags: list[str] = []  # sentences the checker stopped (the owner is told)
        self.pauses: list[str] = []  # how each pause ended: resumed / interrupted (logged, tested)
        self._cut_unheard: list[dict] | None = None  # set by an interruption for the reply being cut
        self.stt_events: dict[str, int] = {}  # what Gnani sent, counted (logged at the end)
        self.heard_language: str | None = None  # Gnani's language for their latest words, if it says
        self.timings: list[dict] = []  # per answered turn: TurnTiming.record()
        self._stopped_at: float | None = None  # the end of the customer's last words, by our detector
        self._committed = False  # we closed Gnani's open utterance ourselves (4.2)
        self.commit_stt: Callable[[], Awaitable[None]] | None = None  # set by the caller: LiveSTT.commit
        self._answer_to: TurnTiming | None = None  # the transcript the next reply answers
        self._timing: TurnTiming | None = None  # ...and the reply being said now
        self._last_saved: tuple[TurnTiming, int] | None = None  # the last timing in self.timings, and where
        self._acked = False  # "જી." said at once, and no reply has spoken since

    # ---------- speaking ----------

    def _now(self) -> float:
        return self._loop.time()

    async def _audio(self, pcm: bytes) -> None:
        await self._unpaused.wait()  # (paused: the phone is holding her audio; send no more)
        pcm, self._carry = self._carry + pcm, b""
        if len(pcm) % 2:  # never split a sample between two messages
            pcm, self._carry = pcm[:-1], pcm[-1:]
        if pcm:
            if self._timing is not None:
                self._timing.mark("sound", max(self._now(), self._speaking_until))  # (when it plays)
            if self._speaking_until < self._now():
                self._stretch_start = self._now()  # she starts talking after a silence
            self._speaking_until = max(self._now(), self._speaking_until) + len(pcm) / BYTES_PER_SECOND
            await self._send_audio(pcm)

    def _on_timeline(self, text: str, start: float, end: float) -> dict:
        entry = {"text": text, "start": start, "end": end}
        self._timeline = [e for e in self._timeline if e["end"] > self._now() - ECHO_WINDOW] + [entry]
        return entry

    def _fetch(self, text: str, mine: set | None = None) -> "Audio":
        """Start getting `text`'s audio now; its chunks (then None, or an exception) arrive on the queue."""
        out = Audio(cached=speech.cached_pcm(text) is not None)

        async def run():
            t0, first, size = self._now(), None, 0
            try:
                async for chunk in speech.stream_pcm(text):
                    if first is None:
                        first = self._now()
                        out.first_audio = 0.0 if out.cached else first - t0
                    size += len(chunk)
                    await out.put(chunk)
                await out.put(None)
            except Exception as e:  # handed to whoever plays it
                await out.put(e)
                return
            took, audio = self._now() - t0, size / BYTES_PER_SECOND
            log.info("tts: first audio %.2fs, done %.2fs for %.1fs of speech (%.1fx real time): %s",
                     (first or self._now()) - t0, took, audio, audio / took if took else 0, text[:40])

        task = asyncio.create_task(run())
        self._fetches.add(task)
        task.add_done_callback(self._fetches.discard)
        if mine is not None:  # (the reply's own: cancelled with it)
            mine.add(task)
        return out

    async def _play(self, text: str, out: Audio, timing: TurnTiming | None = None) -> None:
        """Send one segment's audio, holding back PREBUFFER of it first: Timbre's first chunks come in
        bursts, and a phone that has started a word must not run dry before the rest arrives.
        A clip from disk is all there at once: sent as it comes, with nothing held back.
        `timing`: this segment's words are the answer's first real words, if none were sent yet."""
        need = 0 if out.cached else PREBUFFER * BYTES_PER_SECOND
        held: bytearray | None = bytearray()
        entry: dict | None = None

        async def send(pcm: bytes) -> None:
            nonlocal entry
            await self._unpaused.wait()
            if entry is None:  # this segment starts playing when the audio before it ends
                start = max(self._now(), self._speaking_until)
                entry = self._on_timeline(text, start, start)
                if timing is not None and "words" not in timing.times:
                    timing.mark("words", start)
                    timing.tts = out.first_audio
            await self._audio(pcm)
            entry["end"] = self._speaking_until

        while (chunk := await out.get()) is not None:
            if isinstance(chunk, Exception):
                raise chunk
            if held is not None:
                held += chunk
                if len(held) >= need:
                    await send(bytes(held))
                    held = None
            else:
                gap = self._now() - self._speaking_until
                if gap > 0.02:
                    log.info("call: the phone ran dry for %.2fs mid-sentence", gap)
                await send(chunk)
        if held:
            await send(bytes(held))
        await self._send_event({"type": "line", "who": "agent", "text": text})

    async def say(self, text: str, timing: TurnTiming | None = None) -> None:
        await self._play(text, self._fetch(text), timing)

    def _add(self, who: str, text: str) -> None:
        if self.history and self.history[-1]["who"] == who:
            self.history[-1]["text"] += " " + text  # one turn, said in two breaths
        else:
            self.history.append({"who": who, "text": text})

    def _clock(self) -> float:
        """Where the phone is in her audio: now, or where it was paused."""
        return self._now() if self._paused_at is None else self._paused_at

    def _left(self) -> float:
        """Seconds of her audio the phone has yet to play."""
        return self._speaking_until - self._clock()

    def speaking(self) -> bool:
        return self._left() > 0

    async def _until_quiet(self) -> None:
        await self._unpaused.wait()
        await asyncio.sleep(max(0.0, self._speaking_until - self._now()))

    async def hang_up(self, reason: str, last_words: str | None = None) -> None:
        if self._ending:
            return
        self._ending = True
        try:
            await self._resume("hanging up")
            turn = self._turn
            if turn and not turn.done() and turn is not asyncio.current_task():
                # (the line dropped mid-reply: the goodbye must be her last words, not the reply's rest)
                turn.cancel()
                try:
                    await turn
                except asyncio.CancelledError:
                    pass
            if last_words:
                await self.say(last_words)
                self._add("agent", last_words)
            await self._until_quiet()
            await asyncio.sleep(AFTER_LAST_WORD)
            await self._send_event({"type": "end"})
        finally:
            self.ended_by = reason
            self.done.set()

    # ---------- the agent's turn ----------

    async def _filler_later(self) -> None:
        await asyncio.sleep(FILLER_AFTER)
        if self.speaking() and self._paused_at is None:
            # (still finishing her last sentence, which they spoke over: the wait starts when she stops)
            await self._until_quiet()
            await asyncio.sleep(FILLER_AFTER_HER)
        if self.speaking() or self._paused_at is not None or self._now() - self._filler_at < FILLER_GAP:
            return
        last = (self._last_filler or "").strip(",. ")  # (not "જી," right after "જી.")
        text = random.choice([f for f in FILLERS if f.strip(",. ") != last] or FILLERS)
        pcm = speech.cached_pcm(text)
        if pcm is None:  # only ever a cached clip: a filler must be instant
            return
        pcm = b"".join([c async for c in speech.trimmed(_once(pcm))])
        start = max(self._now(), self._speaking_until)
        await self._audio(pcm)
        self._on_timeline(text, start, self._speaking_until)  # so its echo is known as hers
        self._last_filler, self._filler_at, self._filled = text, self._now(), True
        log.info("call: filler %s", text)

    def _ack_now(self) -> tuple[str, bytes] | None:
        """"જી." from its clip as soon as their words arrive, while Gemini writes; Gemini's own
        opening acknowledgement is then dropped, as after a filler. Not over her own voice, and not
        again before a reply has said something (a reply restarted by more words doesn't say it
        twice); a filler still covers a slow Gemini after it (FILLER_AFTER).
        Decided (and the reply marked as acknowledged) before Gemini starts; said by _say_ack."""
        if not ack_enabled() or self.speaking() or self._paused_at is not None or self._acked:
            return None
        text = random.choice([a for a in ACK_AT_ONCE if a != self._last_filler] or ACK_AT_ONCE)
        pcm = speech.cached_pcm(text)
        if pcm is None:  # (only ever a clip: it must be instant)
            return None
        self._last_filler, self._filled, self._acked = text, True, True
        return text, pcm

    async def _say_ack(self, ack: tuple[str, bytes]) -> None:
        text, pcm = ack
        pcm = b"".join([c async for c in speech.trimmed(_once(pcm))])
        start = max(self._now(), self._speaking_until)
        await self._audio(pcm)
        self._on_timeline(text, start, self._speaking_until)  # so its echo is known as hers
        log.info("call: ack at once %s", text)

    async def _reply(self, lead_in: str | None = None) -> None:
        """Gemini's answer, spoken as it is written. `lead_in`: a fixed line (the intro) said first,
        while Gemini writes; it can't be interrupted, and Gemini's own "જી." after it is dropped."""
        self._turn_spoke = False
        self._filled = self._acked  # (restarted after "જી.": Gemini's own acknowledgement would repeat it)
        heard_at = self._now()
        timing, self._answer_to = self._answer_to, None
        if timing is not None and self._speaking_until > timing.stopped:
            # they spoke while she was still talking: the silence they hear starts when she stops
            timing.stopped, timing.over = self._speaking_until, True
        self._timing = timing
        filler = asyncio.create_task(self._filler_later())
        spoken: list[str] = []
        hang = False
        system, convo = agent.for_gemini(self.settings, self.customer, self.history, self.today, self.last_call,
                                         self.heard_language)
        ready: asyncio.Queue = asyncio.Queue()  # (text, audio queue) in speaking order; None at the end
        fetching: set[asyncio.Task] = set()  # its sentences' audio being fetched
        if lead_in:
            ready.put_nowait((lead_in, self._fetch(lead_in, fetching)))

        async def write():
            """Gemini's reply, cut into segments; each segment's audio is fetched as soon as it exists."""
            nonlocal hang
            after_lead_in = bool(lead_in)
            try:
                async for seg in segments(sentences(llm.stream(system, convo))):
                    text, end = agent.split_end(seg)
                    hang |= end
                    if not text:
                        continue
                    if timing is not None:
                        timing.mark("llm", self._now())  # (Gemini's first segment, said or stopped)
                    if why := guard.problem(text, self.settings, self.customer, convo, self.today):
                        # Outside the owner's limits: never said. A hand-over instead, and the rest
                        # of this reply is dropped (it would follow from what she didn't say).
                        log.warning("call: checker stopped a sentence: %s", why)
                        self.flags.append(why)
                        hindi = agent.speaks_hindi(convo) or (self.heard_language or "").startswith("hi")
                        text, hang = guard.instead(self.settings, self.customer, hindi), False
                        await ready.put((text, self._fetch(text, fetching)))
                        break
                    if after_lead_in:  # "...પોલીપ્લાસ્ટમાંથી. જી. તમારું..." would stutter
                        after_lead_in = False
                        if text in ACKS:
                            continue
                        text = drop_ack(text)
                    elif self._filled and not self._turn_spoke:
                        if text in ACKS:
                            continue  # the filler already acknowledged
                        text = drop_ack(text)
                    log.info("turn: segment ready %.2fs after the customer: %s", self._now() - heard_at, text[:40])
                    await ready.put((text, self._fetch(text, fetching)))
                await ready.put(None)
            except Exception as e:
                await ready.put(e)

        ack = self._ack_now() if timing is not None and not lead_in else None  # (before Gemini's first words)
        writer = asyncio.create_task(write())

        def said(text: str) -> None:
            # Into the history the moment it starts playing, so the order is always what was heard
            # (her intro before the customer's next words, even if this reply is cancelled later).
            spoken.append(text)
            self._add("agent", text)

        try:
            if ack:  # (inside the try: a reply cancelled during it still cleans up)
                await self._say_ack(ack)
            while True:
                if lead_in and spoken == [lead_in]:  # Gemini must follow the intro without a gap
                    wait = max(0.1, self._speaking_until - self._now()) + LEAD_IN_GRACE
                    try:
                        item = await asyncio.wait_for(ready.get(), timeout=wait)
                    except TimeoutError:
                        log.warning("call: no reply from Gemini by the end of the intro; fixed ask instead")
                        writer.cancel()
                        line = agent.fallback_ask(self.customer)
                        self._turn_spoke, self._acked = True, False
                        said(line)
                        await self.say(line, timing)
                        break
                else:
                    item = await ready.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    raise item
                text, audio = item
                filler.cancel()
                if not self._turn_spoke:
                    log.info("turn: first audio %.2fs after the customer", self._now() - heard_at)
                if text != lead_in:  # (more speech during the intro still restarts the reply)
                    self._turn_spoke = True
                    self._acked = False
                said(text)  # (an interruption trims what wasn't heard)
                if text == lead_in:
                    self._protected_until = float("inf")  # the intro is said in full
                await self._play(text, audio, timing if text not in ACKS else None)
                if text == lead_in:
                    self._protected_until = self._speaking_until
        except (llm.LLMError, gnani.GnaniError) as e:
            log.warning("call: reply failed: %s", e)
            filler.cancel()
            if spoken in ([], [lead_in]):  # Gemini said nothing: a fixed line keeps the call going
                line = agent.fallback_ask(self.customer) if lead_in else SORRY
                self._acked = False
                said(line)
                await self.say(line, timing)
        finally:
            filler.cancel()
            writer.cancel()
            for task in fetching:  # cut off or restarted: its unsaid sentences must not hold up Timbre
                task.cancel()
            if self._protected_until == float("inf"):  # (stopped during the intro)
                self._protected_until = self._speaking_until
            if self._cut_unheard is not None:  # interrupted: keep only what the customer heard
                self._trim_agent(self._cut_unheard)
                self._cut_unheard = None
            self._end_timing(timing)
        if hang:
            await self.hang_up("agent")
        elif self._again:
            self._again = False
            self._turn = asyncio.create_task(self._reply())

    def _turn_timing(self, event: dict, committed: bool, stopped: float | None) -> TurnTiming:
        """The timing for answering this transcript: from when our detector heard them stop, or
        (it didn't: still talking, or a split sentence) from Gnani's silence and its own latency."""
        now, estimated = self._now(), False
        if self._voice.active or stopped is None or not now - STOP_SEEN <= stopped <= now:
            stopped, estimated = now - GNANI_SILENCE - (event.get("latency") or 0) / 1000, True
        return TurnTiming(stopped, estimated, now, self._started, committed)

    def _end_timing(self, timing: TurnTiming | None) -> None:
        """Keep an answer's timing once she said something; a reply cut off before any sound
        (they went on talking) was no answer."""
        if self._timing is timing:
            self._timing = None
        if timing is not None and "sound" in timing.times:
            self.timings.append(record := timing.record())
            self._last_saved = (timing, len(self.timings) - 1)  # (its audio may still be playing)
            log.info("turn: timing %s", record)

    def _fix_timings(self, change: Callable[[TurnTiming], None]) -> None:
        """A pause or an interruption changed when (or whether) audio already sent plays: correct
        the turn being answered, and the last saved one (its audio may still have been queued)."""
        if self._timing is not None:
            change(self._timing)
        if self._last_saved is not None:
            timing, i = self._last_saved
            change(timing)
            if "sound" in timing.times:
                self.timings[i] = timing.record()
            else:  # (none of it played: no answer after all)
                del self.timings[i]
                self._last_saved = None

    def _start_reply_now(self) -> None:
        if self._turn and not self._turn.done():
            if self._turn_spoke:
                self._again = True  # don't cut a sentence off mid-word: answer once it is said
                return
            self._turn.cancel()  # they added more before the agent answered: answer all of it
        self._turn = asyncio.create_task(self._reply())

    # ---------- the customer ----------

    def _agent_audible(self) -> bool:
        """The agent's audio has more than ECHO_MARGIN left to play: anything heard now is likely echo."""
        return self._left() > ECHO_MARGIN

    # ---------- paused: talked over, deciding ----------

    async def voice(self, pcm: bytes) -> None:
        """The customer's audio, as it arrives: pause her the moment they start talking over her."""
        playing = self._paused_at is None and self.speaking()
        for change in self._voice.feed(pcm, echo=self._now() - self._stretch_start if playing else None):
            now = self._now()
            if change == "stop":
                self._stopped_at = now - STOP_LAG
                await self._commit()
            if (change == "start" and self._agent_audible() and self._paused_at is None and not self._ending
                    and now >= self._protected_until and now - self._stretch_start >= ECHO_ONSET):
                await self._pause()

    async def _commit(self) -> None:
        """They stopped (our detector, 300 ms of quiet) and Gnani has their words open: ask for the
        transcript now rather than after its own 500 ms. Not while her voice is playing: what the
        detector hears then may be her echo. Once per utterance."""
        if (self.commit_stt is None or not commit_enabled() or self._heard_at is None or self._committed
                or self._ending or (self._paused_at is None and self.speaking())):
            return
        self._committed = True
        log.info("call: they stopped; closing the utterance")
        await self.commit_stt()

    async def _pause(self) -> None:
        self._paused_at = self._now()
        self._unpaused.clear()
        await self._send_event({"type": "pause"})
        log.info("call: paused, talked over (%.1fs of her audio held)", self._left())
        self._pause_watch = asyncio.create_task(self._watch_pause())

    async def _watch_pause(self) -> None:
        """No words after all (a cough, a door, a word Gnani didn't catch): go on. Still talking
        after PAUSE_MAX: they have something to say; she stops and listens."""
        quiet_since = None
        while self._paused_at is not None:
            await asyncio.sleep(0.05)
            now = self._now()
            if self._voice.active:
                quiet_since = None
                if now - self._paused_at > PAUSE_MAX:
                    log.info("call: still talking after %.0fs: she stops", PAUSE_MAX)
                    await self._interrupt()
                    return
                continue
            quiet_since = quiet_since or now
            # Gnani heard speech: its words are on the way (~0.5 s of silence, then the transcript)
            wait = WORDS_WAIT if self._heard_at is not None else RESUME_AFTER
            if now - quiet_since >= wait:
                await self._resume("no words")
                return

    async def _resume(self, why: str) -> None:
        """Go on from where the phone paused; everything she has sent plays that much later."""
        if self._paused_at is None:
            return
        paused_at, held = self._paused_at, self._now() - self._paused_at
        self._paused_at = None
        if self._pause_watch and self._pause_watch is not asyncio.current_task():
            self._pause_watch.cancel()
        self._speaking_until = max(self._speaking_until, paused_at) + held
        self._fix_timings(lambda t: t.shift_after(paused_at, held))
        for e in self._timeline:
            if e["end"] > paused_at:
                e["end"] += held
                if e["start"] > paused_at:
                    e["start"] += held
        self._stretch_start = self._now()  # (her echo starts again too)
        self.pauses.append("resumed")
        log.info("call: resumed after %.1fs (%s)", held, why)
        await self._send_event({"type": "resume"})
        self._unpaused.set()

    # ---------- talked over ----------

    async def _duck(self) -> None:
        if not self._ducked:
            self._ducked = True
            await self._send_event({"type": "duck"})

        async def later():
            await asyncio.sleep(DUCK_MAX)
            await self._unduck()

        if self._unduck_timer:
            self._unduck_timer.cancel()
        self._unduck_timer = asyncio.create_task(later())

    async def _unduck(self) -> None:
        if self._unduck_timer and self._unduck_timer is not asyncio.current_task():
            self._unduck_timer.cancel()
        if self._ducked:
            self._ducked = False
            await self._send_event({"type": "unduck"})

    def _is_echo(self, text: str, started: float) -> bool:
        """Her own voice coming back? A sentence is compared with what she said recently; a short
        phrase only with what she was saying when it started ("હા" from her intro 10 s ago doesn't
        make the customer's "હા" an echo)."""
        if len(_words(text)) <= 3:
            lines = [e["text"] for e in self._timeline
                     if e["start"] <= started + ECHO_TAIL and e["end"] >= started - ECHO_DELAY]
        else:
            lines = [e["text"] for e in self._timeline if e["end"] > self._now() - ECHO_WINDOW]
        said = " ".join(lines)
        if echoes(text, said):
            log.info("call: echo of her own voice (%.2f): %s", similarity(text, said), text)
            return True
        return False

    def _finishing_question(self) -> bool:
        """Is she asking a question that ends within ANSWER_EARLY? (A reply then is an answer.)"""
        if not self._timeline:
            return False
        last = max(self._timeline, key=lambda e: e["end"])
        return last["text"].rstrip().endswith("?") and 0 < last["end"] - self._clock() <= ANSWER_EARLY

    def _unheard(self, now: float) -> list[dict]:
        """What she sent but the phone hasn't played yet: [{"text", "heard"}], "heard" the part played."""
        out = []
        for e in self._timeline:
            if e["end"] <= now:
                continue
            words = e["text"].split()
            played = 0 if e["start"] >= now else (now - e["start"]) / (e["end"] - e["start"])
            out.append({"text": e["text"], "heard": " ".join(words[:round(len(words) * played)])})
        return out

    def _trim_agent(self, unheard: list[dict]) -> None:
        """Cut her last line in the history to what the customer actually heard, ending in '…'."""
        if not unheard or not self.history or self.history[-1]["who"] != "agent":
            return
        line = self.history[-1]["text"]
        for u in reversed(unheard):
            if line.endswith(u["text"]):
                line = line[: len(line) - len(u["text"])].rstrip()
                if u["heard"]:
                    line = f"{line} {u['heard']}".strip()
        line = f"{line} …".strip() if line else ""
        if line in ("", "…"):
            self.history.pop()
        else:
            self.history[-1]["text"] = line

    async def _interrupt(self) -> None:
        """Stop talking now: the phone drops what it hasn't played, the reply being said is cancelled."""
        now = self._clock()  # (paused: the phone stopped there)
        self._fix_timings(lambda t: t.drop_after(now))  # (what was scheduled after that is never heard)
        unheard = self._unheard(now)
        log.info("call: interrupted; not heard: %s", " | ".join(u["text"][:30] for u in unheard))
        await self._send_event({"type": "clear"})
        if self._paused_at is not None:
            self._paused_at = None
            self.pauses.append("interrupted")
            if self._pause_watch and self._pause_watch is not asyncio.current_task():
                self._pause_watch.cancel()
            self._unpaused.set()
        now = self._now()
        self._ducked = False
        if self._unduck_timer:
            self._unduck_timer.cancel()
        self._speaking_until = now
        for e in self._timeline:
            e["end"] = min(e["end"], now)
            e["start"] = min(e["start"], now)
        if self._turn and not self._turn.done():
            self._cut_unheard = unheard  # the reply trims its own line as it stops
            self._turn.cancel()
            try:
                await self._turn
            except asyncio.CancelledError:
                pass
        else:
            self._trim_agent(unheard)  # a fixed line (the opening, "hello?")

    async def heard(self, event: dict) -> None:
        """A message from the live STT session."""
        kind = event.get("type")
        self.stt_events[kind] = self.stt_events.get(kind, 0) + 1
        if kind == "speech_start":
            if self._heard_at is None:
                now = self._heard_at = self._now()
                self._lead = self._left()
                self._over_agent = self._agent_audible()
                if (self._over_agent and not self._ending and now >= self._protected_until
                        and self._paused_at is None
                        and now - self._stretch_start >= ECHO_ONSET):  # (sooner: her own echo starting)
                    await self._duck()  # like a person hesitating when talked over
        elif kind == "transcript":
            started, self._heard_at = self._heard_at, None
            committed, self._committed = self._committed, False
            stopped_at, self._stopped_at = self._stopped_at, None  # (each transcript ends one utterance)
            if started is None:  # no speech_start seen: judge by now
                self._lead, self._over_agent = self._left(), self._agent_audible()
            paused = self._paused_at is not None
            over_agent = self._over_agent or paused
            if started is not None and paused:
                started = min(started, self._paused_at)  # (in her audio's time)
            # The intro (who she is) is never cut short. Words
            # said over it are answered once it ends.
            over_opening = (started if started is not None else self._now()) < self._protected_until
            text = (event.get("text") or "").strip()
            if not text or self._ending:
                await self._unduck()
                await self._resume("nothing said")
                return
            # Speech that began while she was audible (or just after) may be her own voice coming back.
            at = started if started is not None else self._clock()
            if (self._lead > -ECHO_TAIL or paused) and self._is_echo(text, at):
                await self._unduck()
                await self._resume("her echo")
                return
            if over_agent:
                if self._agent_audible() and is_backchannel(text):
                    if not self._finishing_question():
                        log.info("call: listening noise while she talks: %s", text)
                        await self._unduck()
                        await self._resume("listening noise")
                        return
                    # "હા" to her question, said as she finishes asking it: an answer, and no need
                    # to stop her; the reply follows the question
                    log.info("call: answered her question as she finished it: %s", text)
                    await self._unduck()
                    await self._resume("answer to her question")
                elif over_opening and not paused:  # (paused: the opening is over; she stops)
                    log.info("call: said over the opening, answered after it: %s", text)
                elif self.speaking() or (self._turn and not self._turn.done()):
                    await self._interrupt()
                else:
                    await self._unduck()
                    await self._resume("she had finished")
            self._last_heard = self._now()
            self._prompted = False
            self._hold_until = 0.0
            self.heard_language = event.get("detected_language_code")
            self._add("customer", text)
            self._answer_to = self._turn_timing(event, committed, stopped_at)
            await self._send_event({"type": "line", "who": "customer", "text": text})
            if self._stage == "talk" and asks_to_hold(text):
                log.info("call: asked to hold: %s", text)
                self._answer_to = None  # (a fixed line, not an answer to time)
                self._hold_until = self._now() + HOLD_WAIT
                self._start_fixed_reply(agent.HOLD)  # at once, from a clip: no need to ask Gemini
                return
            self._start_reply()  # (during the greeting, its answer is handled by _greet)
        elif kind == "error":
            log.warning("call: STT error: %s", event.get("message"))

    # ---------- the call ----------

    async def _wait_for_customer(self, seconds: float) -> bool:
        """Wait until the customer has said something new (or is mid-sentence, a little longer)."""
        said = sum(h["who"] == "customer" for h in self.history)
        deadline = self._now() + seconds
        while self._now() < deadline or (self._heard_at and self._now() < self._heard_at + GREETING_HEARD):
            if sum(h["who"] == "customer" for h in self.history) > said:
                return True
            await asyncio.sleep(0.05)
        return False

    async def _greet(self) -> None:
        """Like a person calling: let them say "હેલો", ask for them by name, wait, then say who she is.

        The intro (who she is) can't be interrupted; the reason for the call is
        written by Gemini while the intro plays, and follows it without a gap.
        """
        self._stage = "hello"
        await self._wait_for_customer(GREETING_WAIT)  # their "હેલો", if they say it first
        self._stage = "greeting"
        line = agent.greeting(self.customer)
        await self.say(line)
        self._add("agent", line)
        answered = await self._wait_for_customer(GREETING_REPLY + self._speaking_until - self._now())
        if not answered:  # silence: once more, then go on (some people just listen)
            await self.say(HELLO_SHORT)
            self._add("agent", HELLO_SHORT)
            answered = await self._wait_for_customer(GREETING_REPLY + self._speaking_until - self._now())
        last = self.history[-1]["text"] if answered else ""
        if not answered:
            self._answer_to = None
        self._stage = "talk"
        self._last_heard = self._now()
        self._turn = asyncio.create_task(self._reply(lead_in=agent.intro(self.settings, said_yes(last))))

    def _start_fixed_reply(self, line: str) -> None:
        if self._turn and not self._turn.done():
            if self._turn_spoke:
                self._again = True  # (the reply being said finishes; Gemini then answers the hold)
                return
            self._turn.cancel()

        async def run():
            self._turn_spoke, self._acked = True, False
            self._add("agent", line)
            await self.say(line)

        self._turn = asyncio.create_task(run())

    def _start_reply(self) -> None:
        if self._stage != "talk":
            return  # the greeting is still going: its answer is handled there
        self._start_reply_now()

    async def _watch(self) -> None:
        """Silence and the time limit."""
        while not self._ending:
            await asyncio.sleep(0.2)
            busy = (self._turn and not self._turn.done()) or self.speaking() or self._heard_at or self._voice.active
            if self._now() - self._started > MAX_CALL and not (self._turn and not self._turn.done()):
                await self.hang_up("time_up", time_up_bye(self.settings))
            elif not busy and self._now() - max(self._last_heard, self._speaking_until, self._hold_until) > NO_REPLY:
                if self._prompted:
                    await self.hang_up("no_answer", NO_ANSWER_BYE)
                else:
                    self._prompted = True
                    await self.say(HELLO)
                    self._add("agent", HELLO)

    async def run(self, stt_events: AsyncIterator[dict]) -> None:
        """Talk until someone hangs up. The caller ends the call (customer hangup) by setting `done`."""

        async def listen():
            async for event in stt_events:
                await self.heard(event)
            if not self._ending:  # the speech service dropped the line
                log.warning("call: live STT closed")
                await self.hang_up("line_drop", LINE_DROP_BYE)

        tasks = [asyncio.create_task(c) for c in (listen(), self._greet_then_watch())]
        try:
            await self.done.wait()
        finally:
            log.info("call: speech events from Gnani: %s", self.stt_events)
            if self._unduck_timer:
                self._unduck_timer.cancel()
            if self._pause_watch:
                self._pause_watch.cancel()
            log.info("call: pauses: %s", self.pauses or "none")
            for t in [*tasks, self._turn]:
                if t and not t.done():
                    t.cancel()
            await asyncio.gather(*[t for t in tasks if t], return_exceptions=True)
            for t in tasks:  # surface crashes in the log instead of losing them
                if t.done() and not t.cancelled() and t.exception():
                    log.error("call: task failed", exc_info=t.exception())

    async def _greet_then_watch(self) -> None:
        try:
            await self._greet()
        except Exception as e:  # a call must end, not hang, whatever went wrong
            log.warning("call: opening failed: %r", e)
            self.ended_by = "line_drop"
            self.done.set()
            return
        await self._watch()


async def warm_up(settings: dict, customer: dict) -> None:
    """Synthesise the opening and fixed lines while the phone rings, so answering is instant; and
    open Timbre's websocket, so her first new sentence doesn't wait for it."""
    try:
        await gnani.warm_tts()
    except Exception as e:  # (SSE covers the call)
        log.warning("call: Timbre websocket not opened: %r", e)
    for text in [agent.greeting(customer), agent.intro(settings, True), agent.intro(settings, False),
                 guard.instead(settings, customer), guard.instead(settings, customer, True), *FIXED_LINES]:
        try:
            await speech.speak(text)
        except gnani.GnaniError as e:
            log.warning("call: warm-up failed for %r: %s", text, e)
            return


def browser_message(message: dict) -> tuple[str, bytes | dict | None]:
    """A starlette websocket message from the phone page: ('audio', pcm), ('hangup', None) or ('closed', None)."""
    if message["type"] == "websocket.disconnect":
        return "closed", None
    if message.get("bytes") is not None:
        return "audio", message["bytes"]
    if message.get("text"):
        try:
            body = json.loads(message["text"])
        except ValueError:
            return "ignore", None
        if body.get("type") == "hangup":
            return "hangup", None
    return "ignore", None
