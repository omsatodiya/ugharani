"""Phase 3's scorer (ugharani/hearing.py), the eval's session loop with a fake Prisma, and the clip
format. No network."""

import asyncio
import importlib.util
import io
import json
import struct
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from ugharani import gnani, hearing


def _script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent.parent / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stt_eval = _script("stt_eval")
stt_data = _script("stt_data")

DAY = "2026-11-28"  # a Saturday


def meta(prompt_id, **kw):
    return {"id": prompt_id, "source": "recorded", "speaker": "s1", "prompt_id": prompt_id,
            "recorded_on": DAY, **kw}


# ---------- score ----------

def test_amount_right_and_wrong():
    assert hearing.score(meta("a01"), "3,50,000 બાકી છે, ખબર છે.")["amounts_ok"] is True
    wrong = hearing.score(meta("a01"), "3,05,000 બાકી છે, ખબર છે.")
    assert wrong["amounts_ok"] is False
    assert "amount 350,000" in wrong["failed"][0]


def test_rtgs_in_gujarati_script_counts():
    s = hearing.score(meta("a06"), "75,000 કાલે આરટીજીએસ કરું છું.")
    assert s["amounts_ok"] and s["date_ok"] and s["names_ok"]
    assert hearing.score(meta("a06"), "75,000 કાલે આર ટી જી એસ કરું છું.")["names_ok"] is True
    assert hearing.score(meta("a06"), "75,000 કાલે કરું છું.")["names_ok"] is False


def test_gujarati_names_through_the_matcher():
    # a vowel slip and a different case ending still count; another name does not
    s = hearing.score(meta("n01"), "હું રમેશભાઇ પટેલ બોલું છું, પટેલ ટ્રેડર્સ, ગોંડળથી.")
    assert s["names_ok"] is True
    assert hearing.score(meta("n06"), "જામનગરની દુકાનમાં માલ પહોંચ્યો નથી.")["names_ok"] is False


def test_digits_with_spaces_and_gujarati_numerals():
    assert hearing.score(meta("u01"), "UTR નંબર છે 45 28 71.")["digits_ok"] is True
    assert hearing.score(meta("u01"), "યુટીઆર નંબર છે ૪૫૨૮૭૧")["digits_ok"] is True
    assert hearing.score(meta("u02"), "ચેક નંબર 3962")["digits_ok"] is False


def test_digits_must_be_a_whole_group():
    # the target is a whole digit run, not a piece of a longer one
    assert hearing.score(meta("u03"), "છેલ્લા ચાર આંકડા છે 1990.")["digits_ok"] is True
    assert hearing.score(meta("u03"), "છેલ્લા ચાર આંકડા છે 19901.")["digits_ok"] is False
    assert hearing.score(meta("u03"), "છેલ્લા ચાર આંકડા છે 11990")["digits_ok"] is False
    assert hearing._digit_groups("16 અને 6") == ["16", "6"]
    assert hearing._digit_groups("45, 28 71 છે") == ["452871"]


def test_digits_said_as_words():
    # the prompts' own texts: a digit word counts in a run of two or more, or beside digits
    assert hearing.score(meta("u01"), "UTR નંબર છે ચાર પાંચ બે આઠ સાત એક.")["digits_ok"] is True
    assert hearing.score(meta("u02"), "ચેક નંબર શૂન્ય શૂન્ય ત્રણ નવ છ બે.")["digits_ok"] is True
    assert hearing.score(meta("u03"), "છેલ્લા ચાર આંકડા છે એક નવ નવ શૂન્ય.")["digits_ok"] is True
    assert hearing.score(meta("u02"), "ચેક નંબર 0039 છે બે")["digits_ok"] is False  # "છે" is not "છ"
    assert hearing._digit_groups("चार पांच दो आठ सात एक") == ["452871"]  # Hindi, Devanagari
    assert hearing._digit_groups("zero zero three nine six two") == ["003962"]
    assert hearing._digit_groups("45 બે 71") == ["45271"]
    assert hearing._digit_groups("છેલ્લા ચાર આંકડા") == []


def test_a_longer_name_that_starts_with_the_name_is_not_it():
    assert not hearing._name_heard("રમેશ", "રમેશ્વર પટેલ બોલું છું")
    assert not hearing._name_heard("રમેશ", "Rameshwar બોલું છું")
    assert not hearing._name_heard("રમેશભાઈ", "રમેશ્વરભાઈ બોલું છું")
    for heard in ["રમેશ બોલું છું", "રમેશભાઈ", "રમેશ ભાઈ", "રમેશની દુકાન", "રમેશબેન", "Ramesh"]:
        assert hearing._name_heard("રમેશ", heard), heard
    assert hearing._name_heard("પોલીપ્લાસ્ટ", "પોલીપ્લાસ્ટમાંથી ફોન")  # two case endings
    assert hearing._name_heard("ગોંડલ", "ગોંડળથી")  # a similar whole word, with its ending


def test_a_clip_without_a_recording_day_uses_the_india_day(monkeypatch):
    monkeypatch.setenv("UGHARANI_TODAY", DAY)
    assert hearing.score(meta("d01", recorded_on=""), "પરમ દિવસે")["date_ok"] is True
    assert hearing._day("") == hearing.clock.today()


def test_every_prompt_scores_on_its_own_text():
    for p in hearing.BY_ID.values():
        assert hearing.score(meta(p.id), p.text)["failed"] == [], p.id


def test_date_same_and_different():
    assert hearing.score(meta("d01"), "પરમ દિવસે પેમેન્ટ થઈ જશે.")["date_ok"] is True
    s = hearing.score(meta("d01"), "કાલે પેમેન્ટ થઈ જશે.")
    assert s["date_ok"] is False and s["failed"][0].startswith("date 2026-11-30")
    # the day depends on when it was recorded
    assert hearing.score(meta("d01"), "પરમ દિવસે")["date_ok"] is True
    assert hearing.score(meta("a01"), "3,50,000")["date_ok"] is None  # not a dated prompt


def test_hindi_prompt_in_devanagari():
    s = hearing.score(meta("h03"), "दो लाख का चेक कल जमा हो जाएगा।")
    assert s["date_ok"] is True
    s = hearing.score(meta("h03"), "2,00,000 કા ચેક કલ જમા હો જાએગા.")
    assert s["amounts_ok"] is True and s["date_ok"] is True


def test_fleurs_gets_only_wer_and_cer():
    clip = {"id": "x", "source": "fleurs", "speaker": "fleurs-male", "text": "હોંગકોંગના શ્રેષ્ઠ દૃશ્યો, ટાપુ."}
    s = hearing.score(clip, "હોંગકોંગના શ્રેષ્ઠ દૃશ્ય ટાપુ")
    assert [s[k] for k in ("amounts_ok", "date_ok", "names_ok", "digits_ok")] == [None] * 4
    assert s["wer"] == pytest.approx(0.25)
    assert 0 < s["cer"] < 0.1
    assert hearing.score(clip, "હોંગકોંગના શ્રેષ્ઠ દૃશ્યો ટાપુ।")["wer"] == 0


def test_normalize():
    assert hearing.normalize("₹50,000 બાકી છે। ઑક્ટોબર, ૧૨") == "50000 બાકી છે ઓક્ટોબર 12"
    assert hearing.normalize("એટલે ​​કે, (શ્વાસ)") == "એટલે કે શ્વાસ"  # FLEURS' zero-width spaces


# ---------- report ----------

def test_report_lists_the_misses():
    results = [
        {"meta": meta("a01", text="સાડા ત્રણ લાખ બાકી છે, ખબર છે."), "heard": "3,05,000 બાકી છે",
         "scores": hearing.score(meta("a01"), "3,05,000 બાકી છે")},
        {"meta": meta("d01", text="પરમ દિવસે પેમેન્ટ થઈ જશે.", region="Kutch"), "heard": "પરમ દિવસે પેમેન્ટ",
         "scores": hearing.score(meta("d01"), "પરમ દિવસે પેમેન્ટ")},
        {"meta": meta("u01", text="..."), "heard": "", "scores": None, "error": "live STT refused"},
    ]
    md = hearing.report(results)
    assert "| amounts | 0/1 (0%) |" in md and "| dates | 1/1 (100%) |" in md
    assert "## Misses (1)" in md and "recorded/a01" in md and "3,05,000 બાકી છે" in md
    assert "amount 350,000" in md
    assert "| Kutch |" in md and "| amount |" in md
    assert "live STT refused" in md


# ---------- the clip format ----------

def tone(seconds=0.2):
    return struct.pack(f"<{int(16000 * seconds)}h", *([3000, -3000] * int(8000 * seconds)))


def test_clip_round_trip(tmp_path):
    clip = hearing.Clip(id="a01-tarika", source="synthetic", speaker="Tarika", text="સાડા ત્રણ લાખ",
                        recorded_on=DAY, prompt_id="a01")
    hearing.write_clip(tmp_path, clip, tone())
    (tmp_path / "synthetic" / "orphan.json").write_text("{}")  # no WAV: skipped
    [back] = hearing.load_clips(tmp_path)
    assert back.meta() == clip.meta() and back.pcm() == tone()
    assert json.loads((tmp_path / "synthetic" / "a01-tarika.json").read_text(encoding="utf-8")).keys() == \
        {"id", "source", "speaker", "text", "lang", "recorded_on", "prompt_id"}
    assert hearing.load_clips(tmp_path, ["fleurs"]) == []


def test_float_wav_at_another_rate_becomes_16k_pcm16():
    n = 4800  # 0.1 s at 48 kHz
    body = struct.pack(f"<{n}f", *([0.5, -0.5] * (n // 2)))
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 48000 * 4, 4, 32)
    wav = (b"RIFF" + struct.pack("<I", 4 + 24 + 8 + len(body)) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
           + b"data" + struct.pack("<I", len(body)) + body)
    pcm, rate = hearing.to_pcm16(wav)
    assert rate == 48000 and struct.unpack("<2h", pcm[:4]) == (16383, -16383)
    assert len(hearing.resample(pcm, rate)) == 1600 * 2


def test_fleurs_tsv_and_clip(tmp_path):
    tsv = "2003\t123.wav\tહોંગકોંગના, દૃશ્યો.\tહોંગકોંગના દૃશ્યો\tહ ો |\t3200\tFEMALE\n"
    rows = stt_data.fleurs_rows(tsv)
    clip = stt_data.fleurs_clip("123.wav", rows["123.wav"], hearing.wav_bytes(tone()), tmp_path)
    [back] = hearing.load_clips(tmp_path, ["fleurs"])
    assert (back.id, back.speaker, back.text, back.prompt_id) == ("123", "fleurs-female", "હોંગકોંગના, દૃશ્યો.", None)
    assert clip.wav == back.wav


def test_pull_unpacks_the_export(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("recorded/a01-ab12.wav", hearing.wav_bytes(tone()))
        z.writestr("recorded/a01-ab12.json", json.dumps({"id": "a01-ab12", "speaker": "ab12", "prompt_id": "a01",
                                                         "text": "સાડા ત્રણ લાખ", "recorded_on": DAY}))
        z.writestr("../evil.py", "x")
    assert stt_data.unpack(buf.getvalue(), tmp_path) == 1
    [clip] = hearing.load_clips(tmp_path)
    assert (clip.source, clip.prompt_id) == ("recorded", "a01")
    assert not (tmp_path / "evil.py").exists() and not (tmp_path.parent / "evil.py").exists()


def test_pull_mirrors_the_export(tmp_path, capsys):
    def export(*ids):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for i in ids:
                z.writestr(f"recorded/{i}.wav", hearing.wav_bytes(tone()))
                z.writestr(f"recorded/{i}.json", json.dumps({"id": i, "speaker": "ab12", "prompt_id": "a01",
                                                             "text": "સાડા ત્રણ લાખ", "recorded_on": DAY}))
        return buf.getvalue()

    assert stt_data.unpack(export("a01-ab12", "a02-ab12"), tmp_path) == 2
    assert stt_data.unpack(export("a01-ab12"), tmp_path) == 1  # a02 was deleted on the server
    assert [c.id for c in hearing.load_clips(tmp_path)] == ["a01-ab12"]
    assert not (tmp_path / "recorded" / "a02-ab12.json").exists()
    assert "removed 1 local recordings" in capsys.readouterr().out


def test_synthetic_redoes_a_clip_cut_short(monkeypatch, tmp_path):
    made = []

    async def synthesize_stream(text, voice=None, speed=None):
        made.append(text)
        yield tone()

    async def trim(pcm):
        return pcm

    monkeypatch.setattr(stt_data.gnani, "synthesize_stream", synthesize_stream)
    monkeypatch.setattr(stt_data, "_trim", trim)
    first = stt_data.PROMPTS[0]
    (tmp_path / "synthetic").mkdir()
    (tmp_path / "synthetic" / f"{first.id}-tarika.wav").write_bytes(b"half")  # no .json: interrupted
    assert asyncio.run(stt_data.synthetic(["Tarika"], 1, tmp_path)) == 1
    assert asyncio.run(stt_data.synthetic(["Tarika"], 1, tmp_path)) == 0  # both files now: kept
    assert len(made) == 1


def _transport(monkeypatch, handler):
    """httpx in stt_data answered by handler(request) -> httpx.Response, no network."""
    import httpx
    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(stt_data.httpx, "Client", lambda **kw: real_client(transport=transport, **kw))

    def get(url, **kw):
        with real_client(transport=transport, follow_redirects=True) as c:
            return c.get(url, params=kw.get("params"), headers=kw.get("headers"))

    monkeypatch.setattr(stt_data.httpx, "get", get)


def test_fleurs_reports_a_failed_download(monkeypatch, tmp_path):
    import httpx
    _transport(monkeypatch, lambda request: httpx.Response(404, text="<html>not found</html>"))
    with pytest.raises(SystemExit, match="HTTP 404"):
        stt_data.fleurs("test", 2, tmp_path)


def test_indicvoices_pages_and_reports_a_failed_row(monkeypatch, tmp_path, capsys):
    import httpx
    asked = []

    def handler(request):
        if request.url.host == "datasets-server.huggingface.co":
            offset, length = int(request.url.params["offset"]), int(request.url.params["length"])
            asked.append((offset, length))
            rows = [{"row_idx": i, "row": {"audio": [{"src": f"https://cdn.test/{i}.wav"}], "text": "ક"}}
                    for i in range(offset, min(offset + length, 130))]
            return httpx.Response(200, json={"rows": rows})
        if request.url.path == "/7.wav":
            return httpx.Response(403)
        return httpx.Response(200, content=hearing.wav_bytes(tone(0.01)))

    _transport(monkeypatch, handler)
    monkeypatch.setenv("HF_TOKEN", "t")
    assert stt_data.indicvoices(150, tmp_path) == 129  # 130 rows in the split, one refused
    assert asked == [(0, 100), (100, 50)]
    assert "skipped row 7: audio download HTTP 403" in capsys.readouterr().out


def test_indicvoices_without_a_token_says_how(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    assert stt_data.indicvoices(5, tmp_path) == 0
    assert "HF_TOKEN" in capsys.readouterr().out


# ---------- the eval's session loop, with a fake Prisma ----------

class FakeSTT:
    """Hears the clip's words once it has been sent all of them, after a short delay; then an
    empty transcript for the trailing silence, as Prisma sends."""

    def __init__(self, words, audio_bytes):
        self.words, self.audio_bytes = words, audio_bytes
        self.queue = asyncio.Queue()
        self.sent = 0
        self.bad = 0
        self.said = False

    async def send(self, pcm):
        self.bad += len(pcm) != gnani.FRAME_BYTES
        self.sent += len(pcm)
        if not self.said and self.sent >= self.audio_bytes:
            self.said = True
            await self.queue.put({"type": "speech_start"})
            for part in self.words:
                await self.queue.put({"type": "transcript", "text": part, "detected_language_code": "gu-IN"})
            await self.queue.put({"type": "transcript", "text": ""})

    async def events(self):
        while True:
            yield await self.queue.get()


@pytest.fixture
def fake_prisma(monkeypatch, tmp_path):
    opened = []
    heard = []  # what the fake hears, once the clip's audio is in

    @asynccontextmanager
    async def live_stt(keyterms=None, substitutions=None):
        opened.append({"keyterms": keyterms, "substitutions": substitutions})
        yield FakeSTT(heard, len(tone(0.5)))

    monkeypatch.setattr(gnani, "live_stt", live_stt)
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "no-ledger.db"))  # (the default business name)
    monkeypatch.setenv("GNANI_DAILY_LIMIT", "150")  # (a run raises it; restored after the test)
    return opened, heard


def test_eval_streams_a_clip_and_scores_it(fake_prisma, tmp_path, monkeypatch):
    opened, heard = fake_prisma
    clip = hearing.Clip(id="a06-x", source="synthetic", speaker="x", text="પંચોતેર હજાર કાલે RTGS કરું છું.",
                        recorded_on=DAY, prompt_id="a06")
    hearing.write_clip(tmp_path / "data", clip, tone(0.5))
    heard += ["75,000 કાલે", "આરટીજીએસ કરું છું."]
    monkeypatch.setattr(stt_eval, "QUIET", 0.05)
    monkeypatch.setenv("GNANI_DAILY_LIMIT", "150")  # (the run raises it; restored after the test)
    code = stt_eval.main(["--data", str(tmp_path / "data"), "--out", str(tmp_path / "out"), "--speed", "200",
                          "--run", "t"])
    assert code == 0
    data = json.loads((tmp_path / "out" / "t.json").read_text(encoding="utf-8"))
    [r] = data["results"]
    assert r["heard"] == "75,000 કાલે આરટીજીએસ કરું છું."
    assert r["detected_language_code"] == "gu-IN"
    assert r["scores"]["amounts_ok"] and r["scores"]["date_ok"] and r["scores"]["names_ok"]
    assert opened[0]["keyterms"][0] == "જીનિયસ પોલીપ્લાસ્ટ" and "RTGS" in opened[0]["keyterms"]
    assert "રમેશભાઈ" not in opened[0]["keyterms"]  # never the prompts' own names
    assert "# Prisma hearing: t" in (tmp_path / "out" / "t.md").read_text(encoding="utf-8")


def test_hear_live_paces_frames_and_waits_for_quiet(monkeypatch):
    sessions = []

    @asynccontextmanager
    async def live_stt(keyterms=None, substitutions=None):
        stt = FakeSTT(["પરમ દિવસે"], 3200)
        sessions.append(stt)
        yield stt

    monkeypatch.setattr(gnani, "live_stt", live_stt)
    pcm = tone(0.1) + b"\x01"  # not a whole number of frames
    got = asyncio.run(stt_eval.hear_live(pcm, None, speed=100, quiet=0.05))
    assert got["heard"] == "પરમ દિવસે"
    assert sessions[0].bad == 0  # every frame is 1024 bytes
    assert sessions[0].sent >= len(pcm) + int(stt_eval.SILENCE_AFTER * 32000) - gnani.FRAME_BYTES


def test_eval_keeps_a_failed_session(monkeypatch, tmp_path):
    @asynccontextmanager
    async def live_stt(keyterms=None, substitutions=None):
        raise gnani.GnaniError("live STT refused: bad key")
        yield

    monkeypatch.setattr(gnani, "live_stt", live_stt)
    clip = hearing.Clip(id="d01-x", source="synthetic", speaker="x", text="પરમ દિવસે", recorded_on=DAY,
                        prompt_id="d01")
    hearing.write_clip(tmp_path, clip, tone())
    [r] = asyncio.run(stt_eval.evaluate(hearing.load_clips(tmp_path), None, speed=100, quiet=0.05))
    assert r["scores"] is None and "bad key" in r["error"]


def test_eval_retries_a_dropped_connection(monkeypatch, tmp_path):
    import websockets
    tries = []

    async def hear_live(pcm, terms, substitutions=None, speed=1.0, quiet=None):
        tries.append(1)
        if len(tries) == 1:
            raise websockets.ConnectionClosedError(None, None)
        return {"heard": "પરમ દિવસે", "detected_language_code": "gu-IN", "errors": []}

    monkeypatch.setattr(stt_eval, "hear_live", hear_live)
    monkeypatch.setattr(stt_eval, "RETRY_PAUSE", 0)
    clip = hearing.Clip(id="d01-y", source="synthetic", speaker="x", text="પરમ દિવસે", recorded_on=DAY,
                        prompt_id="d01")
    hearing.write_clip(tmp_path, clip, tone())
    [r] = asyncio.run(stt_eval.evaluate(hearing.load_clips(tmp_path), None, speed=100, quiet=0.05))
    assert len(tries) == 2 and "error" not in r and r["scores"]["date_ok"] is True


def test_eval_tries_again_when_a_session_hears_nothing(monkeypatch, tmp_path):
    heard = iter(["", "પરમ દિવસે"])

    async def hear_live(pcm, terms, substitutions=None, speed=1.0, quiet=None):
        return {"heard": next(heard), "detected_language_code": "gu-IN", "errors": []}

    monkeypatch.setattr(stt_eval, "hear_live", hear_live)
    monkeypatch.setattr(stt_eval, "RETRY_PAUSE", 0)
    hearing.write_clip(tmp_path, hearing.Clip(id="d01-z", source="synthetic", speaker="x", text="પરમ દિવસે",
                                              recorded_on=DAY, prompt_id="d01"), tone())
    [r] = asyncio.run(stt_eval.evaluate(hearing.load_clips(tmp_path), None, speed=100, quiet=0.05))
    assert r["heard"] == "પરમ દિવસે"


def test_max_sessions_refuses_before_opening_any(fake_prisma, tmp_path, capsys):
    opened, _ = fake_prisma
    for n in range(3):
        hearing.write_clip(tmp_path, hearing.Clip(id=f"c{n}", source="fleurs", speaker="x", text="ક"), tone())
    code = stt_eval.main(["--data", str(tmp_path), "--out", str(tmp_path / "out"), "--max-sessions", "2"])
    assert code == 2 and opened == []
    out = capsys.readouterr().out
    assert "3 live Prisma sessions" in out and "refused" in out


def _clips(tmp_path, n=1):
    for k in range(n):
        hearing.write_clip(tmp_path, hearing.Clip(id=f"d01-{k}", source="synthetic", speaker="x", text="પરમ દિવસે",
                                                  recorded_on=DAY, prompt_id="d01"), tone())
    return hearing.load_clips(tmp_path)


def _fake_hear(monkeypatch, answer):
    """hear_live replaced by answer(clip_index, try_number) -> dict, or raising."""
    tries = []

    async def hear_live(pcm, terms, substitutions=None, speed=1.0, quiet=None):
        tries.append(pcm)
        return answer(len(tries))

    monkeypatch.setattr(stt_eval, "hear_live", hear_live)
    monkeypatch.setattr(stt_eval, "RETRY_PAUSE", 0)
    return tries


def _got(heard, errors=()):
    return {"heard": heard, "detected_language_code": "gu-IN", "errors": list(errors)}


def test_any_failure_stays_with_its_clip(monkeypatch, tmp_path):
    def answer(n):
        if n <= 2:
            raise ValueError("odd payload")  # (not a network error: still only this clip's)
        return _got("પરમ દિવસે")

    _fake_hear(monkeypatch, answer)
    first, second = asyncio.run(stt_eval.evaluate(_clips(tmp_path, 2), None, concurrency=1))
    assert first["scores"] is None and "ValueError: odd payload" in first["error"]
    assert second["scores"]["date_ok"] is True


def test_ctrl_c_still_stops_the_run(monkeypatch, tmp_path):
    def answer(n):
        raise KeyboardInterrupt

    _fake_hear(monkeypatch, answer)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(stt_eval.evaluate(_clips(tmp_path), None))


def test_a_last_attempt_that_failed_is_not_scored(monkeypatch, tmp_path):
    def answer(n):
        if n == 1:
            return _got("")
        raise gnani.GnaniError("live STT closed mid-clip")

    _fake_hear(monkeypatch, answer)
    [r] = asyncio.run(stt_eval.evaluate(_clips(tmp_path), None))
    assert r["scores"] is None and "mid-clip" in r["error"]


def test_only_prisma_errors_is_not_run(monkeypatch, tmp_path):
    tries = _fake_hear(monkeypatch, lambda n: _got("", ["audio format not supported"]))
    [r] = asyncio.run(stt_eval.evaluate(_clips(tmp_path), None))
    assert len(tries) == 2 and r["scores"] is None
    assert r["stt_errors"] == ["audio format not supported"]
    md = hearing.report([r])
    assert "## Not run (1)" in md and "audio format not supported" in md


def test_the_session_budget_counts_retries(monkeypatch, tmp_path):
    tries = _fake_hear(monkeypatch, lambda n: _got(""))  # every session hears nothing: each wants a retry
    results = asyncio.run(stt_eval.evaluate(_clips(tmp_path, 3), None, concurrency=3, max_sessions=4))
    assert len(tries) == 4
    assert [r.get("error") for r in results].count(stt_eval.BUDGET_USED) == 2
    assert all(r["scores"] is None for r in results if r.get("error"))


def test_the_run_states_the_worst_case(fake_prisma, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "none.db"))
    opened, _ = fake_prisma
    _clips(tmp_path / "data", 2)
    stt_eval.main(["--data", str(tmp_path / "data"), "--out", str(tmp_path / "out"), "--max-sessions", "1"])
    out = capsys.readouterr().out
    assert "2 clips: 2 live Prisma sessions, at worst 4 with retries" in out and opened == []


@pytest.mark.parametrize("body", ["{not json", '{"patterns": ["x"], "replacement": "y"}',
                                  '[{"patterns": ["x"]}]', json.dumps([{"patterns": ["x"], "replacement": "y"}] * 11)])
def test_a_bad_substitutions_file_stops_before_any_session(fake_prisma, tmp_path, body):
    opened, _ = fake_prisma
    _clips(tmp_path / "data")
    (tmp_path / "subs.json").write_text(body, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        stt_eval.main(["--data", str(tmp_path / "data"), "--out", str(tmp_path / "out"),
                       "--substitutions", str(tmp_path / "subs.json")])
    assert e.value.code == 2 and opened == []


def test_call_keyterms_use_the_owners_business_name(tmp_path, monkeypatch, capsys):
    from ugharani import db, followup
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "missing.db"))
    assert stt_eval.keyterms("call")[0] == followup.DEFAULTS["business_name_spoken"]
    assert "default" in capsys.readouterr().out
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "ledger.db"))
    conn = db.connect()
    followup.update_settings(conn, {"business_name_spoken": "શ્રીજી ટ્રેડર્સ"})
    conn.close()
    assert stt_eval.keyterms("call")[0] == "શ્રીજી ટ્રેડર્સ"
    assert "owner's" in capsys.readouterr().out


def test_keyterms_options(tmp_path):
    assert stt_eval.keyterms("none") is None
    (tmp_path / "terms.txt").write_text("RTGS\n\nગોંડલ\n", encoding="utf-8")
    assert stt_eval.keyterms(str(tmp_path / "terms.txt")) == ["RTGS", "ગોંડલ"]


# ---------- substitutions on the live headers ----------

def test_live_headers_unchanged_without_substitutions(monkeypatch):
    monkeypatch.setenv("GNANI_API_KEY", "k")
    plain = gnani.live_headers(["RTGS"])
    assert gnani.live_headers(["RTGS"], None) == plain
    assert "enable_substitution" not in plain and "substitution_map" not in plain


def test_live_headers_with_substitutions(monkeypatch):
    monkeypatch.setenv("GNANI_API_KEY", "k")
    rules = [{"patterns": ["આરટીજીએસ"], "replacement": "RTGS"}]
    headers = gnani.live_headers(None, rules)
    assert headers["enable_substitution"] == "true"
    assert json.loads(headers["substitution_map"]) == rules
    assert headers["substitution_map"].isascii()  # (headers are ASCII)
    with pytest.raises(gnani.GnaniError):
        gnani.live_headers(None, rules * 11)


@pytest.mark.parametrize("bad", [{"patterns": ["x"]}, [{"patterns": "x", "replacement": "y"}],
                                 [{"patterns": [], "replacement": "y"}], [{"patterns": ["x"]}],
                                 [{"patterns": ["x"], "replacement": 1}], ["x"]])
def test_bad_substitution_maps_are_refused(bad):
    with pytest.raises(gnani.GnaniError):
        gnani.check_substitutions(bad)


def test_a_bad_map_is_refused_before_it_costs_a_call(monkeypatch):
    monkeypatch.setenv("GNANI_API_KEY", "k")
    monkeypatch.setattr(gnani, "_calls", {})

    async def go():
        async with gnani.live_stt(None, [{"patterns": ["x"], "replacement": "y"}] * 11):
            pass

    with pytest.raises(gnani.GnaniError, match="at most"):
        asyncio.run(go())
    assert sum(gnani._calls.values()) == 0
