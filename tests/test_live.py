"""Live calls with Gnani (live STT, Timbre) and Gemini faked: no credits, no network."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ugharani import agent, clock, gnani, guard, live, llm, main, speech

LOUD = bytes([0, 16])  # one PCM16 sample of 4096: speech, not the silence the trimmer drops
GREETING = "હેલો રમેશભાઈ?"
INTRO = "હા નમસ્તે. હું જીનિયસ પોલીપ્લાસ્ટની ઓટોમેટિક આસિસ્ટન્ટ કાવ્યા બોલું છું."
INTRO_NO = "નમસ્તે. હું જીનિયસ પોલીપ્લાસ્ટની ઓટોમેટિક આસિસ્ટન્ટ કાવ્યા બોલું છું."  # after "કોણ?" etc.


class FakeSTT:
    """Frames starting with b'SAY:' become a speech_start + transcript, as if spoken; b'START' only
    the speech_start (VAD heard voice), b'TEXT:' only the transcript that ends it."""

    def __init__(self):
        self.queue = asyncio.Queue()
        self.audio = bytearray()
        self.commits = 0
        self.open: str | None = None

    async def send(self, pcm):
        if pcm.startswith(b"SAY:"):
            await self.queue.put({"type": "speech_start"})
            await self.queue.put({"type": "transcript", "text": pcm[4:].decode()})
        elif pcm.startswith(b"LANG:"):  # b"LANG:hi-IN:text": a transcript with Gnani's language
            lang, text = pcm[5:].decode().split(":", 1)
            await self.queue.put({"type": "speech_start"})
            await self.queue.put({"type": "transcript", "text": text, "detected_language_code": lang})
        elif pcm.startswith(b"START"):
            await self.queue.put({"type": "speech_start"})
        elif pcm.startswith(b"TEXT:"):
            await self.queue.put({"type": "transcript", "text": pcm[5:].decode()})
        elif pcm == b"DROP":  # Gnani closes the session (a service restart)
            await self.queue.put(None)
        elif pcm.startswith(b"OPEN:"):  # speech heard, its words sent only on a commit
            self.open = pcm[5:].decode()
            await self.queue.put({"type": "speech_start"})
        else:
            self.audio += pcm

    async def commit(self):
        self.commits += 1
        if self.open is not None:
            text, self.open = self.open, None
            await self.queue.put({"type": "transcript", "text": text})

    async def events(self):
        while (event := await self.queue.get()) is not None:
            yield event


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """A client with a ringing-then-answered call to રમેશભાઈ, and the fakes' records."""
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("AUDIO_CACHE", str(tmp_path / "tts"))
    rec = {"replies": [], "histories": [], "tts": [], "speech_seconds": {}}

    async def synthesize_stream(text):
        rec["tts"].append(text)
        yield LOUD * int(16000 * rec["speech_seconds"].get(text, 0.1))

    async def synthesize(text):
        return gnani._wav(b"".join([c async for c in synthesize_stream(text)]))

    async def stream(system, history, max_tokens=400):
        rec["histories"].append([dict(h) for h in history])
        reply = rec["replies"].pop(0) if rec["replies"] else "સારું. આવજો. <END>"
        if isinstance(reply, tuple):  # (delay, text): a slow Gemini
            await asyncio.sleep(reply[0])
            reply = reply[1]
        for word in reply.split(" "):  # token by token, like the real stream
            yield word + " "

    @asynccontextmanager
    async def live_stt(keyterms=None):
        rec["keyterms"] = keyterms
        rec["stt"] = FakeSTT()
        yield rec["stt"]

    monkeypatch.setattr(gnani, "synthesize_stream", synthesize_stream)
    monkeypatch.setattr(gnani, "synthesize", synthesize)
    monkeypatch.setattr(gnani, "live_stt", live_stt)
    monkeypatch.setattr(llm, "stream", stream)

    async def generate_json(system, history, schema):  # the notes after a call
        rec["notes_asked"].append(history[0]["text"])
        return rec["notes"]

    rec["notes_asked"] = []
    rec["notes"] = {"outcome": "promised", "summary": "10 તારીખે RTGS કરશે.", "promised_amount": 100000,
                    "promised_date": "2026-11-10", "payment_mode": "RTGS", "owner_action": None}
    monkeypatch.setattr(llm, "generate_json", generate_json)
    for name, value in {"GREETING_WAIT": 0.05, "GREETING_REPLY": 0.3, "FILLER_AFTER": 5, "NO_REPLY": 5, "AFTER_LAST_WORD": 0,
                        "ECHO_MARGIN": 0.5, "ECHO_DELAY": 0.05}.items():  # (fake audio is 0.1 s)
        monkeypatch.setattr(live, name, value)

    client = TestClient(main.app)
    client.post("/entries", json={"kind": "credit", "buyer": "રમેશભાઈ", "amount": 100000,
                                  "due_date": clock.today().isoformat()})
    client.put("/customers/રમેશભાઈ", json={"phone": "9800000001", "deals_with": "મનીષભાઈ",
                                           "firm": "શ્રીજી હાર્ડવેર", "city": "જેતપુર"})
    call = client.post("/calls", json={"customer": "રમેશભાઈ"}).json()
    client.post(f"/calls/{call['id']}/status", json={"status": "in_progress"})
    return client, call["id"], rec


def say(ws, text):
    ws.send_bytes(f"SAY:{text}".encode())


def until(ws, want):
    """Read messages until a JSON event matching `want` (a dict subset); return (events, audio bytes)."""
    events, audio = [], 0
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            audio += len(msg["bytes"])
            continue
        assert "text" in msg, (msg, events, audio)
        event = json.loads(msg["text"])
        events.append(event)
        if all(event.get(k) == v for k, v in want.items()):
            return events, audio


def lines(events):
    return [(e["who"], e["text"]) for e in events if e["type"] == "line"]


def test_a_whole_call_from_hello_to_goodbye(phone):
    client, call_id, rec = phone
    rec["replies"] = [
        "જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?",
        "સારું. તો 10 નવેમ્બરે RTGS, બરાબર ને?",
        "સારું, આભાર રમેશભાઈ. આવજો. <END>",
    ]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        events, audio = until(ws, {"who": "agent"})
        assert lines(events) == [("agent", GREETING)] and audio > 0  # then she waits
        assert rec["histories"] == []

        say(ws, "હા બોલો")
        events, _ = until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        # who she is (a bundled clip), then the reason Gemini wrote meanwhile; its "જી." is dropped
        assert lines(events) == [("customer", "હા બોલો"), ("agent", INTRO),
                                 ("agent", "₹1,00,000 બાકી છે."), ("agent", "પેમેન્ટ ક્યારે આવશે?")]
        time.sleep(0.7)  # (listens until she has finished)
        say(ws, "10 તારીખે RTGS કરી દઈશ")
        events, _ = until(ws, {"text": "તો 10 નવેમ્બરે RTGS, બરાબર ને?"})
        assert ("agent", "સારું.") not in lines(events)  # ("જી." was said the moment the words came)
        time.sleep(0.7)
        say(ws, "હા")
        events, _ = until(ws, {"type": "end"})
        assert lines(events)[-2:] == [("agent", "આભાર રમેશભાઈ."), ("agent", "આવજો.")]  # (after "જી.")

    call = client.get(f"/calls/{call_id}").json()
    assert call["status"] == "completed" and call["ended_at"]
    assert [t["who"] for t in call["transcript"]] == ["agent", "customer"] * 3 + ["agent"]
    assert call["transcript"][2]["text"] == f"{INTRO} ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?"
    assert call["transcript"][-1]["text"] == "આભાર રમેશભાઈ. આવજો."
    # Gemini saw the whole conversation so far each time
    assert rec["histories"][1][-1] == {"who": "customer", "text": "10 તારીખે RTGS કરી દઈશ"}
    assert "રમેશભાઈ" in rec["keyterms"] and "મનીષભાઈ" in rec["keyterms"]
    assert "RTGS" in rec["keyterms"] and "ચેક" in rec["keyterms"]  # (the payment words, as measured)


def test_the_opening_was_made_while_ringing(phone):
    _, _, rec = phone
    assert rec["tts"][:3] == [GREETING, INTRO, INTRO_NO]  # warm-up on POST /calls
    assert set(live.FIXED_LINES) <= set(rec["tts"])


def test_customer_hello_is_answered_by_the_greeting(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "GREETING_WAIT", 1.0)
    rec["replies"] = ["આભાર. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        say(ws, "હેલો")
        events, _ = until(ws, {"who": "agent"})
        assert lines(events) == [("customer", "હેલો"), ("agent", GREETING)]
        assert rec["histories"] == []  # the hello itself needs no Gemini reply
        say(ws, "હા, બોલો")
        events, _ = until(ws, {"type": "end"})
        assert ("agent", INTRO) in lines(events)
    assert [t["who"] for t in client.get(f"/calls/{call_id}").json()["transcript"]] == ["customer", "agent"] * 2


def test_who_is_it_gets_an_intro_without_ha(phone):
    client, call_id, rec = phone
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "કોણ બોલો?")
        events, _ = until(ws, {"type": "end"})
    assert ("agent", INTRO_NO) in lines(events)


def test_no_answer_to_the_greeting_gets_one_hello_then_the_intro(phone):
    client, call_id, rec = phone
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        events, _ = until(ws, {"type": "end"})
    said = [t for who, t in lines(events) if who == "agent"]
    assert said[:3] == [GREETING, live.HELLO_SHORT, INTRO_NO]


def test_speech_over_the_agent_is_treated_as_echo(phone):
    client, call_id, rec = phone
    speech._save(speech.clip_key(GREETING), LOUD * 16000)  # the greeting plays for a second
    rec["replies"] = ["આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હેલો રમેશભાઈ")  # the phone's speaker, picked up by its own mic
        say(ws, "")  # (nothing heard: ignored)
        time.sleep(1.1)
        say(ws, "હા બોલો")
        until(ws, {"type": "end"})
    assert rec["histories"][0][1:] == [{"who": "customer", "text": "હા બોલો"}]


def test_customer_hangs_up(phone):
    client, call_id, rec = phone
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        ws.send_text(json.dumps({"type": "hangup"}))
    call = client.get(f"/calls/{call_id}").json()
    assert call["status"] == "completed" and call["transcript"] == [{"who": "agent", "text": GREETING}]
    assert client.post(f"/calls/{call_id}/status", json={"status": "completed"}).status_code == 409


def test_silence_gets_a_hello_then_a_goodbye(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "NO_REPLY", 0.2)
    rec["replies"] = ["₹1,00,000 બાકી છે, ક્યારે મોકલશો?"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        events, _ = until(ws, {"type": "end"})
    said = [t for _, t in lines(events)]
    assert said[:3] == [GREETING, live.HELLO_SHORT, INTRO_NO]
    assert said[-2:] == [live.HELLO, live.NO_ANSWER_BYE]
    assert client.get(f"/calls/{call_id}").json()["status"] == "completed"


def test_slow_reply_gets_a_filler_without_a_double_ack(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "FILLER_AFTER", 0.05)
    rec["replies"] = ["₹1,00,000 બાકી છે.", (0.4, "જી. 10 તારીખે બરાબર. આવજો. <END>")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")  # (the intro covers Gemini's first reply: no filler there)
        until(ws, {"text": "₹1,00,000 બાકી છે."})
        time.sleep(0.6)  # she has finished: a filler only plays into silence
        say(ws, "10 તારીખે આપી દઈશ")
        events, audio = until(ws, {"type": "end"})
    said = [t for who, t in lines(events) if who == "agent"]
    assert said == ["10 તારીખે બરાબર.", "આવજો."] and audio > 0  # the filler replaced the reply's own "જી."


def test_more_speech_before_the_reply_restarts_it(phone):
    client, call_id, rec = phone
    rec["replies"] = ["₹1,00,000 બાકી છે.", (0.5, "ખોટો જવાબ."), "આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે."})
        time.sleep(0.6)
        say(ws, "હા")
        say(ws, "15 તારીખે")  # ...a breath later, before she answered the "હા"
        events, _ = until(ws, {"type": "end"})
    assert ("agent", "ખોટો જવાબ.") not in lines(events)
    assert rec["histories"][-1][-1] == {"who": "customer", "text": "હા 15 તારીખે"}


def test_both_answers_to_the_greeting_are_heard(phone):
    client, call_id, rec = phone
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા")
        say(ws, "બોલો શું કામ છે")
        until(ws, {"type": "end"})
    assert rec["histories"][0][-1] == {"who": "customer", "text": "હા બોલો શું કામ છે"}


def test_gemini_failure_is_covered_by_a_sorry(phone, monkeypatch):
    client, call_id, rec = phone

    async def broken(system, history, max_tokens=400):
        raise llm.LLMError("HTTP 500")
        yield

    monkeypatch.setattr(llm, "stream", broken)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "તમારું ₹1,00,000 નું પેમેન્ટ બાકી છે, એ ક્યારે મોકલશો?"})  # after the intro
        time.sleep(0.6)
        say(ws, "10 તારીખે")
        until(ws, {"text": live.SORRY})  # later turns: sorry, say again
        ws.send_text(json.dumps({"type": "hangup"}))


def test_only_an_answered_call_can_go_live(phone):
    client, call_id, _ = phone
    client.post(f"/calls/{call_id}/status", json={"status": "completed"})
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(f"/calls/{call_id}/live") as ws:
            ws.receive()
    assert e.value.code == 4409
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/calls/999/live") as ws:
            ws.receive()
    assert e.value.code == 4404


# ---------- pieces ----------

def test_sentences_are_cut_from_the_token_stream():
    async def tokens():
        for t in ["હા, ₹50,", "000 મળી", " ગયા. હવે બાકી", " ક્યારે? આવજો.", " <END>"]:
            yield t

    async def collect():
        return [s async for s in live.sentences(tokens())]

    assert asyncio.run(collect()) == ["હા, ₹50,000 મળી ગયા.", "હવે બાકી ક્યારે?", "આવજો.", "<END>"]


def test_segments_keep_a_reply_in_one_piece():
    async def sents(*items):
        for s in items:
            yield s

    async def collect(*items):
        return [s async for s in live.segments(sents(*items))]

    # the acknowledgement alone, then the first sentence alone (it starts fast), then the rest together
    assert asyncio.run(collect("જી.", "₹50,000 મળી ગયા.", "બાકી ક્યારે?", "કહેજો.")) ==         ["જી.", "₹50,000 મળી ગયા.", "બાકી ક્યારે? કહેજો."]
    # no acknowledgement: all one piece
    assert asyncio.run(collect("તો 10 તારીખે.", "બરાબર ને?", "કહેજો.")) == ["તો 10 તારીખે.", "બરાબર ને? કહેજો."]
    # a long reply is split at a sentence end
    long = "ક" * 100 + "."
    assert asyncio.run(collect("જી.", "હા.", long, long)) == ["જી.", "હા.", long, long]


def test_a_segment_starts_only_with_enough_audio_held_back(phone):
    """Timbre's small chunks are held until PREBUFFER is ready, so the phone never runs dry mid-word."""
    client, call_id, rec = phone

    async def trickle(text):  # 100 ms chunks, arriving a little slower than real time
        for _ in range(10):
            await asyncio.sleep(0.01)
            yield LOUD * 1600

    rec["replies"] = ["₹1,00,000 બાકી છે. આવજો. <END>"]
    sizes = []
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        gnani.synthesize_stream = trickle  # (restored by monkeypatch after the test)
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})  # (a cached clip: sent whole)
        while True:
            msg = ws.receive()
            if msg.get("bytes") is not None:
                sizes.append(len(msg["bytes"]))
            elif json.loads(msg["text"])["type"] == "end":
                break
    assert sizes[0] >= live.PREBUFFER * live.BYTES_PER_SECOND  # first send: 0.4 s at once
    assert sum(sizes) == 2 * 10 * 3200  # (two segments: the first sentence, then the rest)


def test_drop_ack():
    assert live.drop_ack("હા, 10 તારીખે બરાબર.") == "10 તારીખે બરાબર."
    assert live.drop_ack("જી.") == "જી."  # nothing left: keep it
    assert live.drop_ack("હાલ તો નહીં.") == "હાલ તો નહીં."


def test_live_stt_sends_exact_frames():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, frame):
            self.sent.append(frame)

    async def go():
        ws = WS()
        stt = gnani.LiveSTT(ws)
        await stt.send(b"a" * 700)
        await stt.send(b"b" * 700)
        await stt.send(b"c" * 700)
        return ws.sent

    sent = asyncio.run(go())
    assert [len(f) for f in sent] == [1024, 1024] and sent[0] == b"a" * 700 + b"b" * 324


def test_live_headers_are_ascii(monkeypatch):
    monkeypatch.setenv("GNANI_API_KEY", "k")
    headers = gnani.live_headers(["રમેશભાઈ", "Genius"])
    assert all(v.isascii() for v in headers.values())
    assert json.loads(headers["keyterms"]) == ["રમેશભાઈ", "Genius"]
    assert headers["model"] == "prisma-v3.0" and headers["x-sample-rate"] == "16000"


def _gemini(monkeypatch, handler):
    """Route llm's httpx calls to `handler` (a MockTransport function)."""
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    real = llm.httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient",
                        lambda **kw: real(transport=llm.httpx.MockTransport(handler), **kw))


def _collect(gen):
    async def go():
        return [c async for c in gen]
    return asyncio.run(go())


SSE = 'data: {"candidates": [{"content": {"parts": [{"text": "%s"}]}}]}\n\n'


def test_a_stalled_gemini_reply_is_asked_again(monkeypatch):
    tried = []

    def handler(request):
        tried.append(request.url.path.split("/")[-1])
        if len(tried) == 1:
            raise llm.httpx.ReadTimeout("stalled", request=request)
        return llm.httpx.Response(200, text=SSE % "હા જી.")

    _gemini(monkeypatch, handler)
    assert _collect(llm.stream("sys", [])) == ["હા જી."]
    assert len(tried) == 2


def test_rate_limited_gemini_falls_back_then_gives_up(monkeypatch):
    tried = []

    def handler(request):
        tried.append(request.url.path.split("/")[-1].split(":")[0])
        return llm.httpx.Response(429, text="quota")

    _gemini(monkeypatch, handler)
    with pytest.raises(llm.LLMError, match="no reply: .*429.*429"):
        _collect(llm.stream("sys", []))
    assert tried == [llm.model(), llm.fallback_model()]  # the second is asked at once, not after a wait


def test_a_slow_model_is_overtaken_by_the_other(monkeypatch):
    """Hedging: the first model hasn't started after HEDGE_AFTER, so the other is asked too."""
    monkeypatch.setattr(llm, "HEDGE_AFTER", 0.1)
    tried = []

    async def handler(request):
        name = request.url.path.split("/")[-1].split(":")[0]
        tried.append(name)
        if name == llm.model():
            await asyncio.sleep(1.0)  # overloaded
            return llm.httpx.Response(200, text=SSE % "મોડું.")
        return llm.httpx.Response(200, text=SSE % "જી.")

    _gemini(monkeypatch, handler)
    t = time.monotonic()
    assert _collect(llm.stream("sys", [])) == ["જી."]
    assert tried == [llm.model(), llm.fallback_model()] and time.monotonic() - t < 0.8


class FakeGnaniWS:
    def __init__(self, first, closes_after=False):
        self.first, self.closes_after, self.closed = first, closes_after, False

    async def recv(self):
        return json.dumps(self.first)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.closes_after:
            from websockets.frames import Close
            raise gnani.websockets.ConnectionClosedError(Close(1008, "policy"), None)
        raise StopAsyncIteration

    async def close(self):
        self.closed = True


def _open(monkeypatch, ws):
    monkeypatch.setenv("GNANI_API_KEY", "k")
    monkeypatch.setattr(gnani, "_calls", {})

    async def connect(url, **kw):
        assert url == "wss://api.vachana.ai/stt/v3/stream" and kw["additional_headers"]["language_code"] == "gu-IN"
        return ws
    monkeypatch.setattr(gnani.websockets, "connect", connect)


def test_a_refused_live_stt_session_fails_fast(monkeypatch):
    ws = FakeGnaniWS({"type": "error", "message": "Invalid language_code"})
    _open(monkeypatch, ws)

    async def go():
        async with gnani.live_stt():
            pass

    with pytest.raises(gnani.GnaniError, match="Invalid language_code"):
        asyncio.run(go())
    assert ws.closed


def test_a_dropped_live_stt_session_just_ends_the_events(monkeypatch):
    _open(monkeypatch, FakeGnaniWS({"type": "connected", "config": {}}, closes_after=True))

    async def go():
        async with gnani.live_stt() as stt:
            return [e async for e in stt.events()]

    assert asyncio.run(go()) == []


def test_fixed_call_lines_ship_with_the_app():
    """Fillers and goodbyes play from bundled clips: instant, and no Timbre credits on a fresh server."""
    shipped = Path(speech.__file__).parent / "clips"  # (conftest hides it from the other tests)
    for text in live.FIXED_LINES:
        assert (shipped / f"{speech.clip_key(text)}.wav").exists(), text


def test_timbre_silence_is_trimmed_but_pauses_inside_are_kept():
    silence, word, click = bytes(640) * 30, bytes([0, 16]) * 320 * 10, bytes([0, 16]) * 320

    async def chunks():
        audio = silence + word + bytes(640) * 10 + word + silence + click + silence
        for i in range(0, len(audio), 1000):  # odd-sized chunks, like the network
            yield audio[i:i + 1000]

    async def collect():
        return b"".join([c async for c in speech.trimmed(chunks())])

    out = asyncio.run(collect())
    lead, inner, tail = speech.LEAD_KEEP, 640 * 10, speech.TAIL_KEEP
    assert len(out) == lead + len(word) + inner + len(word) + tail  # the click after the silence is gone


# ---------- talked over ----------

LONG_LINE = "₹1,00,000 નું પેમેન્ટ બાકી છે, એ ક્યારે મોકલશો?"


def _long_reply(rec, seconds=3.0):
    """The agent's first reply: 'જી.' then a line that plays for `seconds` on the phone."""
    rec["speech_seconds"][LONG_LINE] = seconds
    rec["replies"].insert(0, f"જી. {LONG_LINE}")


def _start_long_reply(ws):
    until(ws, {"who": "agent"})  # the opening
    time.sleep(0.6)  # (finished playing)
    say(ws, "હા બોલો")
    until(ws, {"text": LONG_LINE})  # all its audio is sent; the phone plays it for the next few seconds
    time.sleep(live.ECHO_ONSET + 0.1)  # past the moment her own echo would start: now it's someone else


def test_talking_over_her_stops_her_and_gets_an_answer(phone):
    client, call_id, rec = phone
    rec["replies"] = ["અચ્છા. તો UTR નંબર મોકલી દેશો? <END>"]
    _long_reply(rec)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        time.sleep(1.0)  # about a third of her line has played
        ws.send_bytes(b"START")
        until(ws, {"type": "duck"})  # her voice dips at once
        ws.send_bytes("TEXT:મેં તો ગયા અઠવાડિયે પેમેન્ટ કરી દીધું છે".encode())
        events, _ = until(ws, {"type": "clear"})  # the phone drops the rest of her line
        events, _ = until(ws, {"type": "end"})
        assert ("customer", "મેં તો ગયા અઠવાડિયે પેમેન્ટ કરી દીધું છે") in lines(events)
        assert ("agent", "તો UTR નંબર મોકલી દેશો?") in lines(events)  # (after "જી." at once)

    # Gemini was told she got cut off, and what the customer actually heard
    agent_line = rec["histories"][1][-2]
    assert agent_line["who"] == "agent" and agent_line["text"].startswith(f"{INTRO} ₹1,00,000")
    assert agent_line["text"].endswith("…") and "મોકલશો?" not in agent_line["text"]
    assert rec["histories"][1][-1] == {"who": "customer", "text": "મેં તો ગયા અઠવાડિયે પેમેન્ટ કરી દીધું છે"}
    transcript = client.get(f"/calls/{call_id}").json()["transcript"]
    assert transcript[2]["text"].endswith("…") and transcript[3]["who"] == "customer"


def test_her_own_echo_does_not_stop_her(phone):
    client, call_id, rec = phone
    rec["replies"] = ["સારું, આભાર. આવજો. <END>"]
    _long_reply(rec, seconds=1.5)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        ws.send_bytes(b"START")
        until(ws, {"type": "duck"})
        ws.send_bytes("TEXT:1,00,000 નું પેમેન્ટ બાકી છે એ ક્યારે મોકલશો".encode())  # her words, heard back
        events, _ = until(ws, {"type": "unduck"})
        assert all(e["type"] != "clear" for e in events)
        time.sleep(1.6)
        say(ws, "10 તારીખે")
        until(ws, {"type": "end"})
    assert len(rec["histories"]) == 2  # the echo got no reply
    assert rec["histories"][1][-2]["text"] == f"{INTRO} {LONG_LINE}"  # her line, whole


def test_listening_noises_do_not_stop_her(phone):
    client, call_id, rec = phone
    rec["replies"] = ["સારું. આવજો. <END>"]
    _long_reply(rec, seconds=1.5)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        say(ws, "હા હા")
        events, _ = until(ws, {"type": "unduck"})
        assert all(e["type"] != "clear" for e in events)
        time.sleep(1.6)
        say(ws, "હા, 10 તારીખે")
        until(ws, {"type": "end"})
    assert len(rec["histories"]) == 2


def test_her_voice_comes_back_if_no_words_follow(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "DUCK_MAX", 0.2)
    _long_reply(rec)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        ws.send_bytes(b"START")  # a cough, a door: VAD fires, no words come
        until(ws, {"type": "duck"})
        until(ws, {"type": "unduck"})
        ws.send_text(json.dumps({"type": "hangup"}))


def test_similarity_and_listening_words():
    said = "જી. ₹1,20,000 નું પેમેન્ટ બાકી છે, એ ક્યારે મોકલશો?"
    assert live.similarity("1,20,000 નું પેમેન્ટ બાકી છે", said) > 0.9
    assert live.similarity("મેં તો ગયા અઠવાડિયે પેમેન્ટ કરી દીધું", said) < 0.5
    assert live.similarity("", said) == 0.0
    for noise in ["હા", "હા હા", "હા જી.", "हाँ", "ઓકે", "હં"]:
        assert live.is_backchannel(noise), noise
    for words in ["હા, 10 તારીખે", "ના", "હા બોલો શું કામ છે", ""]:
        assert not live.is_backchannel(words), words


def test_short_phrases_are_echo_only_if_she_said_them_in_that_order():
    said = "નમસ્તે, રમેશભાઈ બોલો છો? હું કાવ્યા, જીનિયસ પોલીપ્લાસ્ટ, ગોંડલથી બોલું છું."
    assert not live.echoes("હા બોલો", said)  # shares letters with "...બોલો છો?", but isn't hers
    assert live.echoes("બોલો છો", said)
    assert live.echoes("જીનિયસ પોલીપ્લાસ્ટ ગોંડલથી બોલું છું", said)
    assert not live.echoes("હા, બોલો ને શું કામ છે", said)


def test_her_words_that_come_back_in_latin_letters_are_still_her_echo():
    assert live.echoes("Hello, સાંભળાય છે?", live.HELLO)  # (an echo loop on a real call, Dec 1)
    assert live.echoes("Hello, ₹1,20,000 નું પેમેન્ટ બાકી છે", "હેલો, ₹1,20,000 નું પેમેન્ટ બાકી છે, એ ક્યારે મોકલશો?")
    assert not live.echoes("OK હા", "હા જી. ₹1,20,000 નું પેમેન્ટ બાકી છે.")  # (one word left: not enough)
    assert not live.echoes("Hello, હું રમેશભાઈ બોલું છું", live.HELLO)
    said = "હા જી. ₹1,00,000 નું પેમેન્ટ બાકી છે."
    assert not live.echoes("હા જી RTGS tomorrow", said)  # (their Latin words are kept, and theirs)


def test_their_words_merged_into_her_echo_are_not_echo():
    said = "તમે પેમેન્ટ કરી દીધું છે તો એ ચેકથી કર્યું છે કે RTGS થી, અને કઈ તારીખે?"
    assert live.echoes("તમે પેમેન્ટ કરી દીધું છે તો ચેક થી કર્યું છે કે RTGS થી અને કઈ તારીખે", said)
    merged = "તમે પેમેન્ટ કરી દીધું છે તો એ ચેકથી કર્યું છે કે RTGS થી, UTR હું સાંજે મોકલી દઈશ"
    assert live.similarity(merged, said) >= live.ECHO_SIMILARITY  # (mostly hers...)
    assert not live.echoes(merged, said)  # (...but with a whole stretch of their words)


def test_the_intro_is_never_cut_short(phone):
    """Who she is is said in full; words said over it are answered after it."""
    client, call_id, rec = phone
    speech._save(speech.clip_key(INTRO), LOUD * 32000)  # the intro plays for two seconds
    rec["replies"] = ["₹1,00,000 બાકી છે.", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા")
        until(ws, {"text": INTRO})
        time.sleep(live.ECHO_ONSET + 0.1)
        ws.send_bytes(b"START")
        ws.send_bytes("TEXT:હા બોલો, શું કામ છે".encode())
        events, _ = until(ws, {"type": "end"})
    kinds = [e["type"] for e in events]
    assert "clear" not in kinds and "duck" not in kinds
    assert ("customer", "હા બોલો, શું કામ છે") in lines(events)
    transcript = client.get(f"/calls/{call_id}").json()["transcript"]
    assert transcript[2]["text"].startswith(INTRO) and "…" not in transcript[2]["text"]  # whole


def test_her_filler_coming_back_is_not_taken_for_the_customer(phone, monkeypatch):
    """Found on a real call: the filler leaked into the mic, was heard as the customer saying
    'જી', restarted the reply, which played another filler... and she never answered."""
    client, call_id, rec = phone
    monkeypatch.setattr(live, "FILLER_AFTER", 0.05)
    monkeypatch.setattr(live, "FILLERS", ["જી,"])
    rec["replies"] = ["₹1,00,000 બાકી છે.", (0.6, "સારું. આવજો. <END>")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે."})
        time.sleep(0.6)  # she has finished; the next reply is slow, so a filler plays
        say(ws, "10 તારીખે આપીશ")
        while ws.receive().get("bytes") is None:  # the filler's audio
            pass
        say(ws, "જી")  # ...heard back through the mic
        events, _ = until(ws, {"type": "end"})
    assert len(rec["histories"]) == 2  # the second reply was not restarted
    assert [t["who"] for t in client.get(f"/calls/{call_id}").json()["transcript"]] == \
        ["agent", "customer"] * 2 + ["agent"]


def test_ha_said_as_she_finishes_a_question_is_its_answer(phone):
    client, call_id, rec = phone
    question = "તો 10 તારીખે ₹1,00,000 RTGS, બરાબર ને?"
    rec["speech_seconds"][question] = 1.2
    rec["replies"] = [f"જી. {question}", "સારું, આભાર. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        time.sleep(0.6)
        say(ws, "10 તારીખે કરી દઈશ")
        until(ws, {"text": question})
        time.sleep(0.7)  # past her echo's onset, ~0.5 s of the question still to play
        say(ws, "હા")
        events, _ = until(ws, {"type": "end"})
    assert "clear" not in [e["type"] for e in events]  # no need to stop her
    # answered, not ignored (a yes to her confirmation: Gemini is told to say goodbye)
    assert rec["histories"][-1][-1] == {"who": "customer", "text": f"હા\n{agent.CONFIRMED_NOW}"}


def test_long_pauses_inside_her_speech_are_shortened():
    """Timbre pauses ~0.6 s at every full stop; a person on the phone pauses ~0.25 s."""
    word = bytes([0, 16]) * 320 * 10  # 200 ms of speech

    async def chunks():
        yield word + bytes(640) * 30 + word  # a 600 ms pause between two words

    async def collect():
        return b"".join([c async for c in speech.trimmed(chunks())])

    out = asyncio.run(collect())
    assert len(out) == len(word) + speech.MAX_PAUSE + len(word)  # (no silence before the first word)


def test_words_during_a_slow_first_reply_keep_the_history_in_order(phone, monkeypatch):
    """Found on a real call: Gemini stalled after the intro, the customer spoke again, and the intro
    was written into the history after their words, so Gemini got a conversation ending on her
    turn and refused it (HTTP 400)."""
    client, call_id, rec = phone
    monkeypatch.setattr(live, "LEAD_IN_GRACE", 5.0)  # (this test is about the order, not the timer)
    rec["replies"] = [(1.0, "ખોટો જવાબ."), "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})
        time.sleep(0.3)
        say(ws, "10 તારીખે RTGS કરી દઈશ")  # while the first reply is still being written
        events, _ = until(ws, {"type": "end"})
    assert [h["who"] for h in rec["histories"][-1]] == ["agent", "customer", "agent", "customer"]
    assert rec["histories"][-1][2]["text"] == INTRO and ("agent", "ખોટો જવાબ.") not in lines(events)


def test_a_stalled_gemini_after_the_intro_gets_the_fixed_ask(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "LEAD_IN_GRACE", 0.2)
    rec["replies"] = [(3.0, "ખૂબ મોડો જવાબ.")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        events, _ = until(ws, {"text": "તમારું ₹1,00,000 નું પેમેન્ટ બાકી છે, એ ક્યારે મોકલશો?"})
        ws.send_text(json.dumps({"type": "hangup"}))
    assert ("agent", "ખૂબ મોડો જવાબ.") not in lines(events)


def test_timbre_requests_never_overlap(monkeypatch):
    """Timbre allows one active request per key (a real call got 429 when the next sentence was
    fetched while the current one was still streaming)."""
    active, most = 0, 0

    async def one_request(text, voice, speed):
        nonlocal active, most
        active += 1
        most = max(most, active)
        await asyncio.sleep(0.05)
        yield b"\x00\x01"
        active -= 1

    monkeypatch.setattr(gnani, "_synthesize_stream", one_request)

    async def go():
        async def say(t):
            return [c async for c in gnani.synthesize_stream(t)]
        await asyncio.gather(say("a"), say("b"), say("c"))

    asyncio.run(go())
    assert most == 1


def test_the_model_that_answered_last_goes_first(monkeypatch):
    monkeypatch.setattr(llm, "HEDGE_AFTER", 0.05)
    monkeypatch.setattr(llm, "_last_winner", None)
    tried = []

    async def handler(request):
        name = request.url.path.split("/")[-1].split(":")[0]
        tried.append(name)
        if name == llm.model():
            await asyncio.sleep(0.5)  # flash-lite overloaded today
        return llm.httpx.Response(200, text=SSE % "જી.")

    _gemini(monkeypatch, handler)
    _collect(llm.stream("sys", []))
    tried.clear()
    _collect(llm.stream("sys", []))
    assert tried == [llm.fallback_model()]  # asked first, answered at once: no hedge needed


# ---------- paused when talked over (our own speech detector) ----------

FRAME = 1024  # bytes per message from the phone page: 32 ms


def talk(ws, seconds, level=LOUD):
    """The customer's voice reaching the mic (loud PCM), as the phone page sends it."""
    for _ in range(round(seconds * 16000 * 2 / FRAME)):
        ws.send_bytes(level * (FRAME // 2))


def hush(ws, seconds):
    talk(ws, seconds, level=b"\0\0")


def test_talked_over_she_pauses_at_once_then_stops_for_real_words(phone):
    client, call_id, rec = phone
    rec["replies"] = ["અચ્છા. તો UTR નંબર મોકલી દેશો? <END>"]
    _long_reply(rec)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        time.sleep(0.4)
        talk(ws, 0.3)  # ~0.25 s of voice is enough
        events, _ = until(ws, {"type": "pause"})
        ws.send_bytes(b"START")
        talk(ws, 1.0)  # (still talking: stays paused, whatever the time)
        hush(ws, 0.4)
        ws.send_bytes("TEXT:મેં તો ગયા અઠવાડિયે પેમેન્ટ કરી દીધું છે".encode())
        events, _ = until(ws, {"type": "clear"})
        assert "resume" not in [e["type"] for e in events]
        events, _ = until(ws, {"type": "end"})
        assert ("agent", "તો UTR નંબર મોકલી દેશો?") in lines(events)
    agent_line = rec["histories"][1][-2]["text"]
    assert agent_line.endswith("…") and "મોકલશો?" not in agent_line  # cut where it paused


def test_a_cough_pauses_her_briefly_then_she_goes_on(phone):
    client, call_id, rec = phone
    rec["replies"] = ["સારું. આવજો. <END>"]
    _long_reply(rec, seconds=2.0)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        talk(ws, 0.3)  # a cough: Gnani hears no speech
        until(ws, {"type": "pause"})
        t = time.monotonic()
        hush(ws, 0.4)
        events, _ = until(ws, {"type": "resume"})
        assert time.monotonic() - t < live.RESUME_AFTER + 0.6
        assert "clear" not in [e["type"] for e in events]
        time.sleep(2.2)  # (the rest of her line, played later by the pause's length)
        say(ws, "હા, 10 તારીખે")
        until(ws, {"type": "end"})
    assert rec["histories"][1][-2]["text"] == f"{INTRO} {LONG_LINE}"  # said in full, no "…"


def test_listening_noise_or_her_echo_resumes_her(phone):
    client, call_id, rec = phone
    rec["replies"] = ["સારું. આવજો. <END>"]
    _long_reply(rec, seconds=3.0)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        talk(ws, 0.3)
        until(ws, {"type": "pause"})
        say(ws, "હા હા")
        events, _ = until(ws, {"type": "resume"})
        assert "clear" not in [e["type"] for e in events]
        hush(ws, 1.0)  # (they stopped)
        time.sleep(live.ECHO_ONSET + 0.1)
        talk(ws, 0.3)
        until(ws, {"type": "pause"})
        say(ws, "1,00,000 નું પેમેન્ટ બાકી છે")  # her own words coming back
        events, _ = until(ws, {"type": "resume"})
        assert "clear" not in [e["type"] for e in events]
        ws.send_text(json.dumps({"type": "hangup"}))
    assert len(rec["histories"]) == 1  # neither got a reply


def test_no_pause_during_the_intro_or_as_her_echo_starts(phone):
    client, call_id, rec = phone
    speech._save(speech.clip_key(INTRO), LOUD * 32000)  # the intro plays for two seconds
    rec["replies"] = ["₹1,00,000 બાકી છે.", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા")
        until(ws, {"text": INTRO})
        time.sleep(live.ECHO_ONSET + 0.1)
        talk(ws, 0.5)  # over the intro
        hush(ws, 0.4)
        say(ws, "હા બોલો")
        events, _ = until(ws, {"type": "end"})
    assert {"pause", "clear"}.isdisjoint(e["type"] for e in events)


def test_talking_on_and_on_stops_her(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "PAUSE_MAX", 0.3)
    _long_reply(rec, seconds=3.0)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        talk(ws, 0.3)
        until(ws, {"type": "pause"})
        for _ in range(8):  # still talking past PAUSE_MAX (no words from Gnani yet): she stops
            talk(ws, 0.1)
            time.sleep(0.1)
        until(ws, {"type": "clear"})
        ws.send_text(json.dumps({"type": "hangup"}))
    assert client.get(f"/calls/{call_id}").json()["transcript"][-1]["text"].endswith("…")


def test_time_up_while_paused_says_goodbye(phone, monkeypatch):
    client, call_id, rec = phone
    _long_reply(rec, seconds=3.0)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        talk(ws, 0.3)
        until(ws, {"type": "pause"})
        monkeypatch.setattr(live, "MAX_CALL", 0.0)
        events, _ = until(ws, {"type": "end"})
        assert "resume" in [e["type"] for e in events]  # (she finishes, then the goodbye)
        assert lines(events)[-1][1] == live.time_up_bye({"owner_name": "શેઠ"})


# ---------- the speech detector itself ----------

def _pcm(level, seconds):
    return (int(level).to_bytes(2, "little", signed=True)) * int(16000 * seconds)


def test_voice_starts_after_a_quarter_second_and_stops_after_quiet():
    from ugharani import vad
    v = vad.Voice()
    assert v.feed(_pcm(0, 1.0), echo=None) == []
    assert v.feed(_pcm(3000, 0.1), echo=None) == []  # a click, a short "હં"
    assert v.feed(_pcm(0, 0.5), echo=None) == []
    assert v.feed(_pcm(3000, 0.25), echo=None) == ["start"]
    assert v.feed(_pcm(0, 0.2), echo=None) == []  # a gap between words
    assert v.feed(_pcm(3000, 0.5), echo=None) == []
    assert v.feed(_pcm(0, 0.35), echo=None) == ["stop"]


def test_voice_ignores_her_echo_and_steady_noise():
    from ugharani import vad
    v = vad.Voice()
    assert v.feed(_pcm(1200, 0.5), echo=0.0) == []  # her voice leaking back as she starts: learned
    assert v.feed(_pcm(1500, 1.0), echo=1.0) == []  # a bit louder echo: still not speech
    assert v.feed(_pcm(5000, 0.3), echo=2.0) == ["start"]  # someone much louder than the echo
    n = vad.Voice()
    assert n.feed(_pcm(300, 1.0), echo=None) == []  # hiss below speech level
    assert n.feed(_pcm(0, 0.1) + _pcm(700, 30), echo=None).count("start") <= 1


def test_words_begun_as_the_intro_ends_still_stop_her_reply(phone):
    """Found by the browser check: they started talking just as the intro ended; she paused (the
    reply had begun), but their words counted as 'said over the intro', so she went on."""
    client, call_id, rec = phone
    rec["replies"] = ["અચ્છા. UTR મોકલી દેશો? <END>"]
    _long_reply(rec)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        time.sleep(0.6)
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})
        ws.send_bytes(b"START")  # (Gnani: speech starts while the intro is still playing)
        until(ws, {"text": LONG_LINE})
        time.sleep(live.ECHO_ONSET + 0.1)
        talk(ws, 0.3)
        until(ws, {"type": "pause"})
        ws.send_bytes("TEXT:મેં તો પેમેન્ટ કરી દીધું છે".encode())
        t = time.monotonic()
        events, _ = until(ws, {"type": "clear"})
        assert time.monotonic() - t < 0.5 and "resume" not in [e["type"] for e in events]
        until(ws, {"type": "end"})


# ---------- the owner's limits, and holding the line ----------

def test_a_sentence_past_the_owners_limits_is_never_said(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે, ક્યારે આવશે?",
                      "અચ્છા. તો 2% ડિસ્કાઉન્ટ આપી દઈએ. 30 દિવસમાં આપી દેજો.", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે, ક્યારે આવશે?"})
        time.sleep(0.6)
        say(ws, "થોડું ડિસ્કાઉન્ટ આપો તો એક મહિનામાં આપી દઉં")
        events, _ = until(ws, {"type": "end"})
    said = [t for who, t in lines(events) if who == "agent"]
    assert "એ બાબતે હું શેઠને વાત કરી દઉં છું, એ તમને ફોન કરશે." in said
    assert not any("ડિસ્કાઉન્ટ" in t or "30 દિવસ" in t for t in said)
    call = client.get(f"/calls/{call_id}").json()
    assert len(call["flags"]) == 1 and "discount" in call["flags"][0]  # the owner is told


def test_ek_minute_gets_an_instant_ok_and_a_long_wait(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setattr(live, "NO_REPLY", 0.3)
    monkeypatch.setattr(live, "HOLD_WAIT", 1.5)
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે, ક્યારે આવશે?", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે, ક્યારે આવશે?"})
        time.sleep(0.6)
        say(ws, "એક મિનિટ, હું બિલ જોઈ લઉં")
        until(ws, {"text": "હા જી, વાંધો નહીં."})
        t = time.monotonic()
        until(ws, {"text": live.HELLO})  # only after the hold wait, not the usual silence
        assert time.monotonic() - t > 1.4
        say(ws, "હા, શુક્રવારે આપી દઈશ")
        until(ws, {"type": "end"})
    assert len(rec["histories"]) == 2  # the hold itself didn't go to Gemini


def test_gnanis_language_for_their_words_is_followed(phone):
    """With the language left to Gnani (STT_MULTI_LANGUAGE), it says which one it heard: Hindi in
    words with no Hindi markers still gets a Hindi reply."""
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી હૈ, કબ તક આએગા?", "ઠીક હૈ. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી હૈ, કબ તક આએગા?"})
        time.sleep(0.6)
        ws.send_bytes("LANG:hi-IN:સોમવાર".encode())
        until(ws, {"type": "end"})
    assert not rec["histories"][0][-1]["text"].endswith(agent.HINDI_NOW)
    assert rec["histories"][1][-1]["text"] == f"સોમવાર\n{agent.HINDI_NOW}"


def test_stt_languages(monkeypatch):
    monkeypatch.delenv("STT_LANGUAGE", raising=False)
    monkeypatch.delenv("STT_MULTI_LANGUAGE", raising=False)
    monkeypatch.setenv("GNANI_API_KEY", "test-key")  # (CI has no .env)
    assert gnani.stt_languages() == "gu-IN"  # (the default until measured)
    monkeypatch.setenv("STT_MULTI_LANGUAGE", "1")
    assert gnani.stt_languages() == "indic-auto"  # (a list is refused on the live endpoint)
    assert gnani.live_headers()["language_code"] == "indic-auto"
    monkeypatch.setenv("STT_LANGUAGE", "hi-IN")
    assert gnani.stt_languages() == "hi-IN"  # (an explicit one wins)


def test_asks_to_hold():
    for text in ["એક મિનિટ", "એક મિનીટ હં", "હોલ્ડ કરો", "ઊભા રહો", "एक मिनट", "એક મિનિટ, હું બિલ જોઈ લઉં",
                 "જરા રાહ જુઓ", "રાહ જોજો હં", "એક સેકન્ડ હં", "ફોન ચાલુ રાખો", "લાઈન પર રહો", "બસ એક મિનિટ",
                 "रुकिए", "એક મિનટ રુકિએ"]:
        assert live.asks_to_hold(text), text
    for text in ["એક મહિનામાં આપીશ", "2 મિનિટ પહેલાં જ મોકલ્યા, એક મિનિટ પણ મોડું નહીં થાય એની ગેરંટી આપું છું", "ના",
                 "ચાલુ રાખો",  # "go on"
                 # call-backs: the line is about to go dead
                 "બે મિનિટ પછી ફોન કરો", "એક મિનિટ, પછી ફોન કરજો", "દસ મિનિટ પછી ફોન કરજો ને"]:
        assert not live.asks_to_hold(text), text


def test_call_me_later_is_a_call_back_not_a_hold(phone, monkeypatch):
    """"બે મિનિટ પછી ફોન કરો" goes to Gemini, told it's a call-back; she doesn't sit silent on the line."""
    client, call_id, rec = phone
    monkeypatch.setattr(live, "HOLD_WAIT", 30.0)
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે, ક્યારે આવશે?", "સારું, હું બે મિનિટ પછી ફોન કરું છું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે, ક્યારે આવશે?"})
        time.sleep(0.6)
        say(ws, "બે મિનિટ પછી ફોન કરો")
        until(ws, {"text": "હું બે મિનિટ પછી ફોન કરું છું."})  # (its "સારું," dropped after "જી.")
        until(ws, {"type": "end"})
    assert len(rec["histories"]) == 2
    asked = rec["histories"][1][-1]["text"]
    assert asked.startswith("બે મિનિટ પછી ફોન કરો") and agent.CALLBACK_NOW in asked
    said = [h["text"] for h in client.get(f"/calls/{call_id}").json()["transcript"]]
    assert agent.HOLD not in said


def test_an_overloaded_model_falls_back_for_the_notes_too(monkeypatch):
    tried = []

    def handler(request):
        name = request.url.path.split("/")[-1].split(":")[0]
        tried.append(name)
        if name == llm.model():
            return llm.httpx.Response(503, text="high demand")
        return llm.httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    _gemini(monkeypatch, handler)
    assert asyncio.run(llm.generate("sys", [])) == "ok"
    assert tried == [llm.model(), llm.fallback_model()]



def _saved(client, call_id, key, seconds=3.0):
    """The call as saved, once `key` is filled in (the notes are written just after the call)."""
    deadline = time.monotonic() + seconds
    while True:
        call = client.get(f"/calls/{call_id}").json()
        if call.get(key) or time.monotonic() > deadline:
            return call
        time.sleep(0.05)


def test_the_notes_are_written_after_the_call(phone):
    client, call_id, rec = phone
    rec["notes"] = {**rec["notes"], "owner_action": "WhatsApp પર સ્ટેટમેન્ટ મોકલવું"}
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે, ક્યારે આવશે?", "સારું, આભાર. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે, ક્યારે આવશે?"})
        time.sleep(0.6)
        say(ws, "10 તારીખે RTGS, સ્ટેટમેન્ટ મોકલજો")
        until(ws, {"type": "end"})
    call = _saved(client, call_id, "outcome")
    assert call["outcome"] == "promised" and call["promised_date"] == "2026-11-10"
    assert call["owner_action"] == "WhatsApp પર સ્ટેટમેન્ટ મોકલવું" and call["payment_mode"] == "RTGS"
    assert call["status"] == "completed" and len(call["transcript"]) == 5  # (kept as said)
    assert "Customer: 10 તારીખે RTGS, સ્ટેટમેન્ટ મોકલજો" in rec["notes_asked"][0]


def test_the_after_call_check_tells_the_owner_what_she_said(phone, monkeypatch):
    """A threat no word list caught was said; after the call, the audit puts it on the call."""
    client, call_id, rec = phone
    asked = []

    async def audit(lines):
        asked.append(lines)
        return [f"supply: {line}" for line in lines if "રવાના" in line]
    monkeypatch.setattr(guard, "audit", audit)
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે, ક્યારે આવશે?",
                      "અચ્છા. તમારી એક પણ લાઈન રવાના નહીં થાય.", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "₹1,00,000 બાકી છે, ક્યારે આવશે?"})
        time.sleep(0.6)
        say(ws, "જોઉં છું")
        until(ws, {"text": "તમારી એક પણ લાઈન રવાના નહીં થાય."})
        time.sleep(0.6)
        say(ws, "સારું")
        until(ws, {"type": "end"})
    call = _saved(client, call_id, "outcome")
    assert call["audit"] == ["supply: તમારી એક પણ લાઈન રવાના નહીં થાય."]
    assert call["flags"] == []  # (it was said: not something the checker stopped)
    assert GREETING not in asked[0] and "હા નમસ્તે." not in asked[0]  # fixed lines aren't sent,
    assert INTRO_NO.split(". ")[1] not in asked[0]  # sentence by sentence either


def test_no_notes_when_nobody_answered_and_a_failure_keeps_the_call(phone, monkeypatch):
    client, call_id, rec = phone
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"type": "end"})  # silence throughout
    assert rec["notes_asked"] == [] and client.get(f"/calls/{call_id}").json()["outcome"] is None

    async def broken(*a):
        raise llm.LLMError("503")

    monkeypatch.setattr(llm, "generate_json", broken)
    call = client.post("/calls", json={"customer": "રમેશભાઈ"}).json()
    client.post(f"/calls/{call['id']}/status", json={"status": "in_progress"})
    with client.websocket_connect(f"/calls/{call['id']}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"type": "end"})
    time.sleep(0.3)
    saved = client.get(f"/calls/{call['id']}").json()
    assert saved["status"] == "completed" and saved["transcript"] and saved["outcome"] is None


def test_the_public_demo_gets_a_few_calls_a_day_the_owner_always(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setenv("LIVE_CALLS_PER_DAY", "1")
    monkeypatch.setenv("DEMO_KEY", "owner-secret")
    rec["replies"] = ["સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:  # the day's one public call
        until(ws, {"type": "end"})
    assert client.get("/calls/hours").json()["demo_left"] == 0
    refused = client.post("/calls", json={"customer": "રમેશભાઈ"})
    assert refused.status_code == 429 and "used up" in refused.json()["detail"]

    owner = client.post("/calls", params={"k": "owner-secret"}, json={"customer": "રમેશભાઈ"}).json()
    client.post(f"/calls/{owner['id']}/status", json={"status": "in_progress"})
    with client.websocket_connect(f"/calls/{owner['id']}/live?k=owner-secret") as ws:
        until(ws, {"type": "end"})  # never refused
    assert client.get("/calls/hours", params={"k": "owner-secret"}).json()["demo_left"] is None

    stranger = client.post("/calls", params={"k": "owner-secret"}, json={"customer": "રમેશભાઈ"}).json()
    client.post(f"/calls/{stranger['id']}/status", json={"status": "in_progress"})
    with pytest.raises(WebSocketDisconnect) as closed:  # a ringing call answered without the key
        with client.websocket_connect(f"/calls/{stranger['id']}/live") as ws:
            ws.receive()
    assert closed.value.code == 4429


# ---------- how long she takes to answer (Phase 4) ----------

def test_each_answer_is_timed_and_saved_with_the_call(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        talk(ws, 0.6)  # their words, as audio: our detector hears them stop
        hush(ws, 0.4)
        ws.send_bytes("TEXT:10 તારીખે કરી દઈશ".encode())
        until(ws, {"type": "end"})
    timings = client.get(f"/calls/{call_id}").json()["timings"]
    assert len(timings) == 2  # the intro answers "હા બોલો", then Gemini's reply
    intro, reply = timings
    assert intro["est"] and "llm" in intro  # (no audio from them: estimated from Gnani's silence)
    assert "est" not in reply and reply["commit"] is False
    assert 0 <= reply["transcript"] <= reply["sound"] <= reply["words"]
    assert reply["sound"] <= reply["llm"] + 200 and reply["tts"] >= 0
    assert reply["at"] > intro["at"]
    calls = client.get("/calls").json()
    assert calls[0]["timings"] == timings


def test_a_reply_cut_off_before_any_sound_is_not_timed(phone):
    client, call_id, rec = phone
    rec["replies"] = [(0.5, "હા જી. શું કહો છો?"), "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})
        time.sleep(0.3)
        say(ws, "એક વાત કહું")  # (more words before her slow reply started)
        until(ws, {"type": "end"})
    timings = client.get(f"/calls/{call_id}").json()["timings"]
    assert len(timings) == 2 and all("sound" in t for t in timings)


def test_turn_timing_record():
    t = live.TurnTiming(stopped=10.0, estimated=False, transcript=10.4, started=2.0, committed=True)
    t.mark("sound", 10.5)
    t.mark("sound", 11.0)  # (the first time counts)
    t.mark("words", 11.2)
    t.tts = 0.31
    assert t.record() == {"at": 8.0, "transcript": 400, "sound": 500, "words": 1200, "tts": 310, "commit": True}


def test_latency_report():
    import importlib.util
    spec = importlib.util.spec_from_file_location("latency", Path(__file__).parent.parent / "scripts" / "latency.py")
    latency = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(latency)
    calls = [{"id": 1, "timings": [{"at": 5.0, "transcript": 600, "sound": 700, "words": 1500, "commit": True},
                                   {"at": 9.0, "transcript": 800, "sound": 3400, "est": True}]},
             {"id": 2, "timings": [{"at": 4.0, "transcript": 500, "sound": 900}]}]
    out = "\n".join(latency.summary(calls))
    assert "2 calls, 3 answered turns (1 committed early, 1 with the stop estimated, 0 said over her" in out
    assert "sound           3    0.90s   3.40s   3.40s" in out
    assert "NOT met" in out and "slow: call 1 at 9.0s" in out
    assert latency.summary([]) == ["no timed turns"]
    assert latency.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == 9


def test_a_line_drop_mid_reply_ends_with_the_goodbye_only(phone):
    client, call_id, rec = phone
    rec["replies"] = [(0.4, "સારું, આભાર રમેશભાઈ. આવજો.")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})
        time.sleep(0.3)
        say(ws, "હા, 10 તારીખે")
        ws.send_bytes(b"DROP")  # (while Gemini is still writing)
        events, _ = until(ws, {"type": "end"})
    said = [t for who, t in lines(events) if who == "agent"]
    assert said[-1] == live.LINE_DROP_BYE and "આવજો." not in said
    assert client.get(f"/calls/{call_id}").json()["transcript"][-1]["text"].endswith(live.LINE_DROP_BYE)


def test_their_stop_closes_gnanis_utterance_at_once(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", "સારું. આવજો. <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        ws.send_bytes("OPEN:10 તારીખે કરી દઈશ".encode())
        talk(ws, 0.6)
        hush(ws, 0.4)  # our detector: stopped, so the words are asked for
        events, _ = until(ws, {"type": "end"})
        assert ("customer", "10 તારીખે કરી દઈશ") in lines(events)
    assert rec["stt"].commits == 1
    reply = client.get(f"/calls/{call_id}").json()["timings"][-1]
    assert reply["commit"] is True and "est" not in reply


def test_commit_only_for_open_words_and_not_over_her_voice():
    async def run():
        async def nothing(_):
            pass
        call = live.LiveCall({}, {}, clock.today(), None, nothing, nothing)
        sent = []

        async def commit():
            sent.append(call._now())
        call.commit_stt = commit
        await call._commit()
        assert sent == []  # Gnani heard no speech: nothing to close
        call._heard_at = call._now()
        call._speaking_until = call._now() + 2  # her voice is playing: may be her echo
        await call._commit()
        assert sent == []
        call._paused_at = call._now()  # paused, talked over: her voice is not playing
        await call._commit()
        await call._commit()
        assert len(sent) == 1  # once per utterance

    asyncio.run(run())


def test_commit_can_be_turned_off(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setenv("STT_COMMIT", "0")
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        ws.send_bytes(b"START")
        talk(ws, 0.6)
        hush(ws, 0.4)
        say(ws, "હા બોલો")
        until(ws, {"text": INTRO})
        ws.close()
    assert rec["stt"].commits == 0


def test_ji_is_said_the_moment_their_words_arrive(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", (0.6, "સારું. તો 10 તારીખે, બરાબર ને? <END>")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        say(ws, "10 તારીખે કરી દઈશ")
        _, audio = until(ws, {"text": "તો 10 તારીખે, બરાબર ને?"})
        assert audio > 0
        events, _ = until(ws, {"type": "end"})
    reply = client.get(f"/calls/{call_id}").json()["timings"][-1]
    assert reply["sound"] - reply["transcript"] < 150  # "જી." long before Gemini's 0.6 s
    assert reply["words"] - reply["transcript"] >= 550
    said = [h["text"] for h in client.get(f"/calls/{call_id}").json()["transcript"] if h["who"] == "agent"]
    assert said[-1] == "તો 10 તારીખે, બરાબર ને?"  # (Gemini's "સારું." dropped)


def test_no_ack_at_once_when_turned_off(phone, monkeypatch):
    client, call_id, rec = phone
    monkeypatch.setenv("ACK_AT_ONCE", "0")
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", "સારું. તો 10 તારીખે, બરાબર ને? <END>"]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        say(ws, "10 તારીખે કરી દઈશ")
        events, _ = until(ws, {"type": "end"})
    assert ("agent", "સારું.") in lines(events)


def test_ack_at_once_lines_ship_with_the_app():
    shipped = Path(speech.__file__).parent / "clips"  # (conftest hides it from the other tests)
    assert set(live.ACK_AT_ONCE) <= set(live.FIXED_LINES)
    assert all((shipped / f"{speech.clip_key(a)}.wav").exists() for a in live.ACK_AT_ONCE)


def test_a_clip_is_sent_without_holding_any_back():
    async def run():
        sent = []

        async def audio(pcm):
            sent.append(len(pcm))

        async def event(_):
            pass
        call = live.LiveCall({}, {}, clock.today(), None, audio, event)
        for cached in (True, False):
            sent.clear()
            out = live.Audio(cached=cached)
            for _ in range(3):
                out.put_nowait(LOUD * 160)  # 10 ms chunks
            out.put_nowait(None)
            await call._play("જી.", out)
            assert sent == ([320] * 3 if cached else [960])  # (Timbre's: held until the end, it's short)

    asyncio.run(run())


# ---------- Timbre's realtime websocket ----------

class FakeTimbreSocket:
    """Answers each request as Timbre does: start, audio chunks, complete (is_final), complete."""

    def __init__(self, chunks=3, fail_on=None):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.close_code = None
        self.sent: list[str] = []
        self.chunks, self.fail_on = chunks, fail_on

    async def send(self, raw):
        text = json.loads(raw)["text"]
        self.sent.append(text)
        if text == self.fail_on:
            await self.inbox.put({"type": "error", "message": "Invalid text"})
            return
        await self.inbox.put({"type": "start", "message": "Streaming started"})
        for i in range(self.chunks):
            audio = __import__("base64").b64encode(f"{text}:{i};".encode()).decode()
            await self.inbox.put({"type": "audio", "data": {"chunk_index": i, "audio": audio, "is_final": False}})
        await self.inbox.put({"type": "complete", "data": {"audio": "", "is_final": True}})
        await self.inbox.put({"type": "complete", "message": "Streaming completed"})

    async def recv(self):
        return json.dumps(await self.inbox.get())

    async def close(self):
        self.close_code = 1000


@pytest.fixture
def timbre_ws(monkeypatch):
    monkeypatch.setenv("TTS_TRANSPORT", "websocket")
    monkeypatch.setenv("GNANI_API_KEY", "k")
    rec = {"sockets": [], "sse": []}

    async def connect(url, **kw):
        if rec.get("refuse"):
            raise OSError("no route")
        sock = FakeTimbreSocket(**rec.get("socket", {}))
        rec["sockets"].append(sock)
        return sock

    async def sse(text, voice=None, speed=None):
        rec["sse"].append(text)
        yield b"sse:" + text.encode()

    monkeypatch.setattr(gnani.websockets, "connect", connect)
    monkeypatch.setattr(gnani, "_synthesize_stream", sse)
    return rec


def _say(text):
    async def go():
        return b"".join([c async for c in gnani.synthesize_stream(text)])
    return go()


def test_timbre_websocket_is_kept_open_and_skips_the_last_requests_tail(timbre_ws):
    async def run():
        await gnani.warm_tts()
        assert await _say("એક") == b"".join(f"એક:{i};".encode() for i in range(3))
        assert await _say("બે") == b"".join(f"બે:{i};".encode() for i in range(3))
        assert len(timbre_ws["sockets"]) == 1 and timbre_ws["sse"] == []
    asyncio.run(run())


def test_a_sentence_given_up_halfway_drops_the_socket_and_sse_covers_while_it_reopens(timbre_ws):
    async def run():
        await gnani.warm_tts()
        gen = gnani.synthesize_stream("એક")
        await gen.__anext__()
        await gen.aclose()  # (interrupted)
        assert await _say("બે") == "sse:બે".encode()  # no waiting for a new socket
        await gnani._realtime().connect_soon()
        assert await _say("ત્રણ") == b"".join(f"ત્રણ:{i};".encode() for i in range(3))
        assert len(timbre_ws["sockets"]) == 2 and timbre_ws["sockets"][0].close_code == 1000
    asyncio.run(run())


def test_a_timbre_websocket_error_before_any_audio_falls_back_to_sse(timbre_ws):
    timbre_ws["socket"] = {"fail_on": "ખરાબ"}

    async def run():
        await gnani.warm_tts()
        assert await _say("ખરાબ") == "sse:ખરાબ".encode()
        timbre_ws["refuse"] = True
        assert await _say("ફરી") == "sse:ફરી".encode()  # (reopening failed: SSE still)
    asyncio.run(run())


def test_timbre_over_sse_when_asked(timbre_ws, monkeypatch):
    monkeypatch.setenv("TTS_TRANSPORT", "sse")

    async def run():
        await gnani.warm_tts()
        assert await _say("એક") == "sse:એક".encode()
        assert timbre_ws["sockets"] == []
    asyncio.run(run())


def test_a_timbre_websocket_that_never_starts_falls_back_to_sse_quickly(timbre_ws, monkeypatch):
    monkeypatch.setattr(gnani, "TTS_START_TIMEOUT", 0.2)
    timbre_ws["socket"] = {"chunks": 3}

    async def run():
        await gnani.warm_tts()
        sock = timbre_ws["sockets"][0]

        async def silent(raw):  # (takes the request, never answers)
            sock.sent.append(json.loads(raw)["text"])
        sock.send = silent
        t0 = time.monotonic()
        assert await _say("એક") == "sse:એક".encode()
        assert time.monotonic() - t0 < 1.0 and not gnani._realtime().ready()
    asyncio.run(run())


def test_an_interrupted_reply_stops_fetching_its_unsaid_sentences(phone, monkeypatch):
    client, call_id, rec = phone
    rec["replies"] = ["અચ્છા. આવજો. <END>"]
    _long_reply(rec)
    rec["replies"][0] += " બાકીનું પેમેન્ટ ક્યારે થશે?"  # (fetched slowly, after the long line)
    fake = gnani.synthesize_stream
    seen = {}

    async def slow_for_the_rest(text):
        if text.startswith("બાકીનું"):
            seen["asked"] = True
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                seen["cancelled"] = True
                raise
        async for chunk in fake(text):
            yield chunk
    monkeypatch.setattr(gnani, "synthesize_stream", slow_for_the_rest)
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        _start_long_reply(ws)
        ws.send_bytes(b"START")
        ws.send_bytes("TEXT:મેં તો પેમેન્ટ કરી દીધું છે".encode())
        until(ws, {"type": "clear"})
        time.sleep(0.3)
        assert seen == {"asked": True, "cancelled": True}  # at once, not at the end of the call
        until(ws, {"type": "end"})


def test_a_quick_answer_right_after_her_reply_still_gets_ji_at_once(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", "સારું. શું તારીખ?", (0.6, "બરાબર. આવજો. <END>")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        say(ws, "હા")
        until(ws, {"text": "શું તારીખ?"})
        time.sleep(0.5)  # (well within 4 s of her last "જી.")
        say(ws, "10 તારીખે")
        until(ws, {"type": "end"})
    *_, before, last = client.get(f"/calls/{call_id}").json()["timings"]
    assert before["sound"] - before["transcript"] < 150 and last["sound"] - last["transcript"] < 150
    assert last["words"] - last["transcript"] >= 550


def test_a_restarted_reply_does_not_say_ji_twice(phone):
    client, call_id, rec = phone
    rec["replies"] = ["જી. ₹1,00,000 બાકી છે. પેમેન્ટ ક્યારે આવશે?", (0.8, "સારું."), (0.5, "બરાબર. આવજો. <END>")]
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"text": "પેમેન્ટ ક્યારે આવશે?"})
        time.sleep(0.7)
        say(ws, "10 તારીખે")
        time.sleep(0.3)
        say(ws, "RTGS કરી દઈશ")  # (more words before her slow reply said anything)
        until(ws, {"type": "end"})
    said = [h["text"] for h in client.get(f"/calls/{call_id}").json()["transcript"] if h["who"] == "agent"]
    assert said[-1] == "આવજો."  # (Gemini's "બરાબર." dropped: the customer already heard "જી.")
    timings = client.get(f"/calls/{call_id}").json()["timings"]
    assert timings[-1]["sound"] - timings[-1]["transcript"] >= 450  # no second "જી.": silent until Gemini


def test_words_said_over_her_are_timed_from_when_she_stops():
    t = live.TurnTiming(stopped=10.0, estimated=False, transcript=10.4, started=0.0, committed=False)
    t.stopped, t.over = 12.0, True  # (her audio ended at 12.0)
    t.mark("sound", 12.3)
    assert t.record() == {"at": 12.0, "transcript": 0, "sound": 300, "commit": False, "over": True}


def test_a_filler_waits_for_her_to_finish_instead_of_being_skipped(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIO_CACHE", str(tmp_path / "tts"))
    for text in live.FILLERS:
        speech._save(speech.clip_key(text), LOUD * 1600)
    monkeypatch.setattr(live, "FILLER_AFTER", 0.05)
    monkeypatch.setattr(live, "FILLER_AFTER_HER", 0.1)

    async def run():
        sent = []

        async def audio(pcm):
            sent.append(call._now())

        async def event(_):
            pass
        call = live.LiveCall({}, {}, clock.today(), None, audio, event)
        call._speaking_until = call._now() + 0.3  # (her last sentence plays for 0.3 s more)
        t0 = call._now()
        await call._filler_later()
        assert len(sent) == 1 and sent[0] - t0 >= 0.39  # after she stops, plus FILLER_AFTER_HER

    asyncio.run(run())


def test_a_discarded_transcript_uses_up_its_stop():
    async def run():
        async def nothing(_):
            pass
        call = live.LiveCall({}, {}, clock.today(), None, nothing, nothing)
        call._stage = "greeting"  # (no reply is started; only the timing is looked at)
        call._stopped_at = call._now()
        await call.heard({"type": "transcript", "text": ""})  # (nothing said: thrown away)
        await call.heard({"type": "transcript", "text": "હા બોલો"})
        assert call._answer_to.estimated  # (not timed from the earlier stop)

    asyncio.run(run())


def test_a_sound_that_was_cleared_before_it_played_is_not_kept():
    t = live.TurnTiming(stopped=10.0, estimated=False, transcript=10.4, started=0.0, committed=False)
    t.mark("sound", 12.0)  # (queued behind her audio)
    t.mark("words", 12.5)
    t.tts = 0.3
    t.drop_after(11.0)  # (interrupted at 11.0: the phone dropped it)
    assert "sound" not in t.times and "words" not in t.times and t.tts is None
    t.mark("sound", 11.2)
    assert t.record()["sound"] == 1200


def test_calls_can_be_listed_past_the_newest_50(phone):
    from ugharani import db, followup
    client, _, _ = phone
    conn = db.connect()
    try:
        for _ in range(55):
            followup.start_call(conn, "રમેશભાઈ", 100000)
    finally:
        conn.close()
    total = len(client.get("/calls", params={"limit": 500}).json())
    assert total > 55 and len(client.get("/calls").json()) == 50
    assert client.get("/calls", params={"limit": 0}).status_code == 422


def test_a_pause_moves_the_start_of_a_turn_said_over_her():
    t = live.TurnTiming(stopped=10.0, estimated=False, transcript=10.4, started=0.0, committed=False)
    t.stopped, t.over = 12.0, True  # (timed from the end of her audio, at 12.0)
    t.mark("sound", 12.3)
    t.shift_after(11.0, 2.0)  # (paused at 11.0 for 2 s: her end and the answer both move)
    assert t.record()["sound"] == 300


def _call_for_timings():
    async def nothing(_):
        pass
    return live.LiveCall({}, {}, clock.today(), None, nothing, nothing)


def test_an_interruption_while_paused_drops_sound_that_never_played():
    async def run():
        call = _call_for_timings()
        now = call._now()
        call._timing = live.TurnTiming(now - 1, False, now - 0.5, now - 10, False)
        call._timing.mark("sound", now + 1.0)  # (queued behind her audio)
        call._speaking_until = now + 3
        call._paused_at = now  # (paused, talked over, before it played)
        await asyncio.sleep(0.05)
        await call._interrupt()  # (later than the queued sound was due, but it never played)
        assert "sound" not in call._timing.times

    asyncio.run(run())


def test_a_saved_turn_whose_sound_was_cleared_is_removed_and_a_pause_shifts_it():
    async def run():
        call = _call_for_timings()
        now = call._now()
        t = live.TurnTiming(now - 1, False, now - 0.5, now - 10, False)
        t.mark("sound", now + 0.5)  # (all sent, still to play)
        call._end_timing(t)
        assert len(call.timings) == 1
        call._speaking_until = now + 2
        call._paused_at = now
        await asyncio.sleep(0.05)
        await call._resume("test")  # (held ~0.05 s: it plays that much later)
        assert call.timings[0]["sound"] >= 1500 + 40
        call._paused_at = call._now()
        await call._interrupt()  # (cleared before it played)
        assert call.timings == []

    asyncio.run(run())


def test_only_timed_calls_can_be_listed(phone):
    client, call_id, rec = phone
    assert client.get("/calls", params={"timed": "true"}).json() == []
    with client.websocket_connect(f"/calls/{call_id}/live") as ws:
        until(ws, {"who": "agent"})
        say(ws, "હા બોલો")
        until(ws, {"type": "end"})
    assert [c["id"] for c in client.get("/calls", params={"timed": "true"}).json()] == [call_id]
