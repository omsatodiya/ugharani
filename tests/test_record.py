"""The recording page's API (Phase 3.1): off by default, a volunteer key that only records and
deletes its own clips, the owner's summary / export / delete-all, and the WAV checks."""

import io
import json
import struct
import wave
import zipfile

import pytest
from fastapi.testclient import TestClient

from ugharani import clock, main, recordings
from ugharani.lang.gu_prompts import BY_ID, PROMPTS

KEY, OWNER = "vol-key", "owner-key"
ME = "v-abc123-0123456789abcdef"
MINE = "v-mine01-0123456789abcdef"
OTHER = "v-other1-0123456789abcdef"
ONE = "v-one111-0123456789abcdef"
TWO = "v-two222-0123456789abcdef"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "recorded"
    monkeypatch.setenv("RECORDINGS_DIR", str(path))
    monkeypatch.setenv("RECORD_KEY", KEY)
    monkeypatch.setenv("DEMO_KEY", OWNER)
    return path


@pytest.fixture
def client(folder):
    return TestClient(main.app)


def wav(seconds=1.0, rate=16000, channels=1, width=2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * width * channels * int(rate * seconds))
    return buf.getvalue()


def upload(client, audio=None, **fields):
    data = {"k": KEY, "speaker": ME, "prompt_id": "a01", "consent": "1", **fields}
    data = {k: v for k, v in data.items() if v is not None}
    return client.post("/record/clips", data=data,
                       files={"audio": ("clip.wav", wav() if audio is None else audio, "audio/wav")})


def test_off_without_record_key(tmp_path, monkeypatch):
    monkeypatch.delenv("RECORD_KEY", raising=False)
    monkeypatch.setenv("DEMO_KEY", OWNER)
    monkeypatch.setenv("RECORDINGS_DIR", str(tmp_path))
    client = TestClient(main.app)
    assert client.get("/record/prompts", params={"k": "anything"}).status_code == 404
    assert upload(client, k="anything").status_code == 404
    assert client.delete("/record/clips", params={"k": "x", "speaker": ME}).status_code == 404
    for path in ("/record/summary", "/record/export"):
        assert client.get(path, params={"k": OWNER}).status_code == 404
    assert client.delete("/record/all", params={"k": OWNER}).status_code == 404


def test_wrong_or_missing_key_is_refused(client):
    assert client.get("/record/prompts", params={"k": "nope"}).status_code == 403
    assert client.get("/record/prompts").status_code == 403
    assert client.get("/record/prompts", params={"k": OWNER}).status_code == 403  # not a record key
    assert upload(client, k="nope").status_code == 403


def test_prompts_are_listed(client):
    got = client.get("/record/prompts", params={"k": KEY}).json()
    assert len(got) == len(PROMPTS)
    assert got[0] == {"id": "a01", "text": BY_ID["a01"].text, "kind": "amount", "lang": "gu"}


def test_upload_saves_wav_and_json(client, folder):
    r = upload(client, region="kutch", prompt_id="h01")
    assert r.status_code == 200, r.text
    clip_id = r.json()["id"]
    assert (folder / f"{clip_id}.wav").read_bytes() == wav()
    meta = json.loads((folder / f"{clip_id}.json").read_text(encoding="utf-8"))
    assert meta == {"id": clip_id, "source": "recorded", "speaker": ME, "prompt_id": "h01",
                    "text": BY_ID["h01"].text, "lang": "hi",
                    "recorded_on": clock.real_today().isoformat(), "region": "kutch"}


def test_region_is_optional(client, folder):
    clip_id = upload(client, region="").json()["id"]
    assert json.loads((folder / f"{clip_id}.json").read_text(encoding="utf-8"))["region"] is None
    assert upload(client, region="mumbai").status_code == 400


@pytest.mark.parametrize("audio", [
    wav(rate=8000), wav(rate=48000), wav(channels=2), wav(width=1), wav(seconds=0.2), wav(seconds=21),
    b"not a wav at all", b"RIFF\x00\x00\x00\x00WAVEjunk", b"",
    wav(seconds=1.0)[:20] + struct.pack("<H", 3) + wav(seconds=1.0)[22:],  # float, not PCM
], ids=["8k", "48k", "stereo", "8bit", "short", "long", "text", "broken", "empty", "float"])
def test_bad_wavs_are_rejected(client, folder, audio):
    r = upload(client, audio=audio)
    assert r.status_code == 400, r.text
    assert not folder.exists() or not list(folder.iterdir())


def test_too_large_is_rejected(client):
    r = upload(client, audio=wav(seconds=1.0) + b"\x00" * recordings.MAX_BYTES)
    assert r.status_code == 400
    assert "large" in r.json()["detail"]


def test_unknown_prompt_and_missing_consent_are_rejected(client, folder):
    assert upload(client, prompt_id="zz9").status_code == 400
    assert upload(client, prompt_id="../a01").status_code == 400
    assert upload(client, consent=None).status_code == 400
    assert upload(client, consent="0").status_code == 400
    assert not folder.exists() or not list(folder.iterdir())


@pytest.mark.parametrize("speaker", ["../../etc", "short", "v-0123456789abcdef0", "UPPER" + ME, "a" * 65,
                                     ME.replace("-", "_"), ME.replace("-", " "), "", ME + "/x"])
def test_unsafe_speaker_ids_are_rejected(client, speaker):
    assert upload(client, speaker=speaker).status_code == 400
    assert client.delete("/record/clips", params={"k": KEY, "speaker": speaker}).status_code == 400


def test_volunteer_deletes_only_their_own(client, folder):
    mine = [upload(client, speaker=MINE, prompt_id=p).json()["id"] for p in ("a01", "d01")]
    theirs = upload(client, speaker=OTHER).json()["id"]
    r = client.delete("/record/clips", params={"k": KEY, "speaker": MINE})
    assert r.json() == {"deleted": 2}
    assert not any((folder / f"{i}{s}").exists() for i in mine for s in (".wav", ".json"))
    assert (folder / f"{theirs}.wav").exists() and (folder / f"{theirs}.json").exists()
    assert client.delete("/record/clips", params={"k": KEY, "speaker": MINE}).json() == {"deleted": 0}
    assert client.delete("/record/clips", params={"k": "nope", "speaker": OTHER}).status_code == 403


def test_owner_summary_export_and_delete_all(client, folder):
    upload(client, speaker=ONE, prompt_id="a01", region="north")
    upload(client, speaker=ONE, prompt_id="d01", audio=wav(seconds=2.5), region="north")
    upload(client, speaker=TWO, prompt_id="a01")

    s = client.get("/record/summary", params={"k": OWNER}).json()
    assert s == {"clips": 3, "seconds": 4.5, "speakers": {ONE: 2, TWO: 1},
                 "regions": {"north": 2, "none": 1}, "kinds": {"amount": 2, "date": 1}, "prompts": 2}

    r = client.get("/record/export", params={"k": OWNER})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert sorted(names) == sorted(p.name for p in folder.iterdir()) and len(names) == 6

    assert client.delete("/record/all", params={"k": OWNER}).json() == {"deleted": 3}
    assert list(folder.iterdir()) == []
    assert client.get("/record/summary", params={"k": OWNER}).json()["clips"] == 0


def test_record_key_cannot_use_owner_routes(client):
    upload(client)
    assert client.get("/record/summary", params={"k": KEY}).status_code == 403
    assert client.get("/record/export", params={"k": KEY}).status_code == 403
    assert client.get("/record/export").status_code == 403
    assert client.delete("/record/all", params={"k": KEY}).status_code == 403


def test_owner_routes_need_a_demo_key_set(client, monkeypatch):
    monkeypatch.setenv("DEMO_KEY", "")
    assert client.get("/record/summary", params={"k": ""}).status_code == 403


def test_stray_files_are_ignored(client, folder):
    upload(client)
    (folder / "notes.json").write_text("{}")
    (folder / "0123456789abcdef.json").write_text("{}")  # no .wav beside it
    assert client.get("/record/summary", params={"k": OWNER}).json()["clips"] == 1


def test_record_key_equal_to_demo_key_turns_recording_off(client, monkeypatch, caplog):
    monkeypatch.setenv("RECORD_KEY", OWNER)
    monkeypatch.setattr(main, "_warned_record_key", False)
    with caplog.at_level("WARNING", logger="uvicorn.error"):
        assert client.get("/record/prompts", params={"k": OWNER}).status_code == 503
    assert "RECORD_KEY is the same as DEMO_KEY" in caplog.text
    assert upload(client, k=OWNER).status_code == 503
    assert client.get("/record/mine", params={"k": OWNER, "speaker": ME}).status_code == 503
    assert client.delete("/record/clips", params={"k": OWNER, "speaker": ME}).status_code == 503
    for path in ("/record/summary", "/record/export"):
        assert client.get(path, params={"k": OWNER}).status_code == 503
    assert client.delete("/record/all", params={"k": OWNER}).status_code == 503


def test_non_ascii_key_is_refused_not_an_error(client):
    assert client.get("/record/prompts", params={"k": "ગ"}).status_code == 403
    assert upload(client, k="ગુજરાતી").status_code == 403


def test_mine_lists_the_speakers_saved_prompts(client, folder):
    for p in ("d01", "a01", "a01"):
        upload(client, prompt_id=p)
    upload(client, speaker=OTHER, prompt_id="h01")
    r = client.get("/record/mine", params={"k": KEY, "speaker": ME})
    assert r.status_code == 200 and r.json() == {"prompt_ids": ["a01", "d01"]}
    assert client.get("/record/mine", params={"k": KEY, "speaker": MINE}).json() == {"prompt_ids": []}
    assert client.get("/record/mine", params={"k": "nope", "speaker": ME}).status_code == 403
    assert client.get("/record/mine", params={"k": KEY, "speaker": "short"}).status_code == 400
    client.delete("/record/all", params={"k": OWNER})
    assert client.get("/record/mine", params={"k": KEY, "speaker": ME}).json() == {"prompt_ids": []}


@pytest.mark.parametrize("failing", [".wav", ".json"])
def test_a_failed_write_leaves_no_files(folder, monkeypatch, failing):
    real = {"write_bytes": recordings.Path.write_bytes, "write_text": recordings.Path.write_text}

    def broken(name):
        def write(self, data, *args, **kwargs):
            if self.suffix == failing:
                real[name](self, data[:10], *args, **kwargs)  # half-written, then the disk fails
                raise OSError("disk full")
            return real[name](self, data, *args, **kwargs)
        return write

    for name in real:
        monkeypatch.setattr(recordings.Path, name, broken(name))
    with pytest.raises(OSError):
        recordings.save(wav(), ME, "a01")
    assert list(folder.iterdir()) == []


def test_delete_all_and_delete_speaker_remove_orphans(client, folder):
    clip_id = upload(client).json()["id"]
    (folder / "fedcba9876543210.wav").write_bytes(wav())  # audio with no .json beside it
    (folder / f"{clip_id}.wav").unlink()  # this speaker's .json with no audio
    assert client.delete("/record/clips", params={"k": KEY, "speaker": ME}).json() == {"deleted": 1}
    assert [p.name for p in folder.iterdir()] == ["fedcba9876543210.wav"]
    upload(client)
    assert client.delete("/record/all", params={"k": OWNER}).json() == {"deleted": 1}
    assert list(folder.iterdir()) == []


def test_quotas(client, folder, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_CLIPS_PER_SPEAKER", 2)
    monkeypatch.setattr(recordings, "MAX_CLIPS", 3)
    assert upload(client).status_code == upload(client).status_code == 200
    r = upload(client)
    assert r.status_code == 429 and "per person" in r.json()["detail"]
    assert upload(client, speaker=OTHER).status_code == 200
    r = upload(client, speaker=TWO)
    assert r.status_code == 429 and "3 recordings" in r.json()["detail"]
    assert len(list(folder.glob("*.wav"))) == 3

    monkeypatch.setattr(recordings, "MAX_CLIPS", 3000)
    monkeypatch.setattr(recordings, "MAX_TOTAL_BYTES", 3 * len(wav()))
    r = upload(client, speaker=TWO)
    assert r.status_code == 429 and "full" in r.json()["detail"]
