import pytest

from ugharani import speech


@pytest.fixture(autouse=True)
def no_bundled_clips(tmp_path, monkeypatch):
    """Tests use fake Timbre audio; keep the real clips shipped in ugharani/clips/ out of the way."""
    monkeypatch.setattr(speech, "BUNDLED_DIR", tmp_path / "no-bundled-clips")


@pytest.fixture(autouse=True)
def fresh_demo_budget(monkeypatch):
    """The public demo's daily call budget starts full in every test."""
    from ugharani import main
    monkeypatch.setattr(main, "_demo_calls", {})
    monkeypatch.setenv("LIVE_CALLS_PER_DAY", "1000")


@pytest.fixture(autouse=True)
def fresh_gemini_order(monkeypatch):
    """llm remembers which model answered last; every test starts without that memory."""
    from ugharani import llm
    monkeypatch.setattr(llm, "_last_winner", None)


@pytest.fixture(autouse=True)
def timbre_over_sse(monkeypatch):
    """No test opens Timbre's realtime websocket unless it asks for it (TTS_TRANSPORT=websocket)."""
    monkeypatch.setenv("TTS_TRANSPORT", "sse")


TODAY = "2026-11-03"  # a Tuesday early in the month: "10 તારીખે" is within the owner's limits


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    """Every test runs on the same date, so none depends on the day it happens to run."""
    monkeypatch.setenv("UGHARANI_TODAY", TODAY)


@pytest.fixture(autouse=True)
def audit_finds_nothing(request, monkeypatch):
    """The after-call check (Gemini) finds nothing, unless the test is marked real_audit (then it
    runs, with whatever llm fake the test sets) or sets its own."""
    if request.node.get_closest_marker("real_audit"):
        return
    from ugharani import guard

    async def audit(lines):
        return []
    monkeypatch.setattr(guard, "audit", audit)
