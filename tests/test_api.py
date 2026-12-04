import queue
import time

import numpy as np
from fastapi.testclient import TestClient

from nex.app import app
from test_audio import FakeSD, dev
from test_recognizer import loud, quiet


class FakeTranscriber:
    """Stands in for faster-whisper: says whatever the test scripted, one final per utterance."""

    def __init__(self, model_size="small", language="id", **kw):
        self.model_size, self.language, self.prompt = model_size, language, ""
        self.script = ["lanjut", "slide 4", "balik", "the next topic is speech recognition"]

    def __call__(self, audio):
        return self.script[0]


class FakeMic:
    def __init__(self, blocks):
        self.blocks = list(blocks)
        self.device = "unset"

    def __call__(self, device=None):
        self.device = device
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def read(self, timeout=0.5):
        if not self.blocks:
            time.sleep(0.01)
            raise queue.Empty
        return self.blocks.pop(0)


def wait_for(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.02)
    return False


def utterances(n):
    return quiet(8) + sum((loud(2) + quiet(4) for _ in range(n)), [])


def test_live_page_is_served():
    c = TestClient(app)
    r = c.get("/")
    assert r.status_code == 200 and "Transkrip live" in r.text
    logo = c.get("/logo.png")
    assert logo.status_code == 200 and logo.headers["content-type"].startswith("image/png")
    for font in ("/fonts/InterVariable.woff2", "/fonts/InterVariable-Italic.woff2"):
        assert c.get(font).status_code == 200


def test_scripts_crud_and_validation():
    c = TestClient(app)
    s = c.post("/api/scripts", json={"title": "Pengantar SR", "platform": "PowerPoint",
                                     "slides": ["a", "b", "c"], "vocab": "gradient descent"}).json()
    assert s["slides"] == ["a", "b", "c"]
    assert c.get(f"/api/scripts/{s['id']}").json()["title"] == "Pengantar SR"
    assert c.put(f"/api/scripts/{s['id']}", json={"title": "X", "slides": []}).json()["title"] == "X"
    assert c.post("/api/scripts", json={"title": ""}).status_code == 422
    assert c.delete(f"/api/scripts/{s['id']}").status_code == 204
    assert c.get(f"/api/scripts/{s['id']}").status_code == 404


def test_feedback_and_settings_validation():
    c = TestClient(app)
    ok = {"code": "U1", "ease": 4, "responsiveness": 4, "quality": 3, "satisfaction": 5}
    assert c.post("/api/feedback", json=ok).status_code == 201
    assert c.post("/api/feedback", json={**ok, "ease": 9}).status_code == 422
    assert c.put("/api/settings", json={"model": "gpt"}).status_code == 422
    assert c.put("/api/settings", json={"chunk_s": 0.5}).json()["chunk_s"] == 0.5
    c.put("/api/settings", json={"chunk_s": 1.0})


def test_voice_session_end_to_end():
    """fake mic -> recognizer -> speech-to-action -> slide moves -> stats in Riwayat."""
    fake = FakeTranscriber()
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(utterances(1))
    with TestClient(app) as c:
        with c.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "state"
            r = c.post("/api/session/start", json={"title": "demo", "slides_total": 5})
            assert r.status_code == 201
            assert c.post("/api/session/start", json={}).status_code == 409  # one session at a time

            seen = []
            while not any(e["type"] == "command" for e in seen):
                seen.append(ws.receive_json())
            cmd = next(e for e in seen if e["type"] == "command")
            assert (cmd["action"], cmd["slide"], cmd["source"]) == ("next", 2, "voice")
            assert cmd["latency"] is not None and cmd["latency"] >= 0
            assert any(e["type"] == "final" and e["text"] == "lanjut" for e in seen)

        assert c.post("/api/session/action", json={"action": "goto", "slide": 5}).json()["slide"] == 5
        assert c.post("/api/session/action", json={"action": "next"}).json()["type"] == "rejected"  # past last slide
        assert c.post("/api/session/action", json={"action": "goto"}).status_code == 422
        assert c.post("/api/session/pause").json()["state"] == "paused"
        assert c.post("/api/session/resume").json()["state"] == "listening"
        summary = c.post("/api/session/stop").json()
        assert summary["voice_commands"] == 1 and summary["manual_commands"] == 1
        assert summary["ended"] is not None
        assert c.post("/api/session/pause").status_code == 409
        assert c.get(f"/api/sessions/{summary['id']}").json()["events"]


class SequenceTranscriber(FakeTranscriber):
    """Returns the scripted texts in order, one per finished utterance."""

    def __init__(self, texts):
        super().__init__()
        self.texts = list(texts)

    def __call__(self, audio):
        return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]


def voice_session(monkeypatch, texts, slides_total=None):
    """Speak `texts` one utterance each; return the finished session summary."""
    monkeypatch.setattr("nex.engine.COOLDOWN_S", 0)
    fake = SequenceTranscriber(texts)
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(utterances(len(texts)))
    with TestClient(app) as c:
        # no partials (chunk > utterance), so each utterance makes exactly one transcriber call
        c.put("/api/settings", json={"chunk_s": 3.0})
        try:
            c.post("/api/session/start", json={"title": "deck commands", "slides_total": slides_total})
            eng = app.state.engine
            assert wait_for(lambda: not app.state.mic_factory.blocks)  # all audio consumed
            time.sleep(0.2)
            slide, state = eng.slide, eng.state
            summary = c.post("/api/session/stop").json()
        finally:
            c.put("/api/settings", json={"chunk_s": 1.0})
    return slide, state, summary


def test_voice_stop_and_mulai(monkeypatch):
    # "stop" pauses; "lanjut" while paused is ignored; "mulai" resumes; then "lanjut" works
    slide, state, s = voice_session(monkeypatch, ["stop", "lanjut", "mulai", "lanjut"], slides_total=10)
    assert slide == 2 and state == "listening"
    assert s["voice_commands"] == 1
    types = [(e["type"], e["action"]) for e in s["events"] if e["type"] in ("control", "command")]
    assert types == [("control", "pause"), ("control", "resume"), ("command", "next")]
    finals = [e["text"] for e in s["events"] if e["type"] == "final"]
    assert "lanjut" in finals and finals.count("lanjut") == 1  # the paused "lanjut" was not stored


def test_voice_first_and_last_slide(monkeypatch):
    slide, _, _ = voice_session(monkeypatch, ["slide terakhir"], slides_total=12)
    assert slide == 12
    slide, _, _ = voice_session(monkeypatch, ["slide 5", "slide pertama"], slides_total=12)
    assert slide == 1


def test_last_slide_without_slide_count_is_rejected(monkeypatch):
    slide, _, s = voice_session(monkeypatch, ["slide terakhir"], slides_total=None)
    assert slide == 1
    assert any(e["type"] == "rejected" and e["action"] == "last" for e in s["events"])


def test_mulai_while_listening_does_nothing(monkeypatch):
    _, state, s = voice_session(monkeypatch, ["kita mulai"])
    assert state == "listening" and not any(e["type"] == "control" for e in s["events"])


def test_tail_of_forced_cut_does_not_move_slide(monkeypatch):
    """12 s of nonstop talk is cut at 8 s; even if the tail reads "berikutnya"-like "lanjut", no action."""
    monkeypatch.setattr("nex.engine.COOLDOWN_S", 0)  # so only the cut rule can block the 2nd action
    fake = FakeTranscriber()
    fake.script = ["lanjut"]
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(quiet(8) + loud(48) + quiet(4))
    with TestClient(app) as c:
        c.post("/api/session/start", json={"title": "long talk"})
        sid = app.state.engine.session_id
        assert wait_for(lambda: sum(e["type"] == "final"
                                    for e in c.get(f"/api/sessions/{sid}").json()["events"]) >= 2)
        assert c.post("/api/session/stop").json()["voice_commands"] == 1  # the first part only


def test_long_sentence_does_not_move_slide():
    fake = FakeTranscriber()
    fake.script = ["the next topic is speech recognition"]
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(utterances(1))
    with TestClient(app) as c:
        c.post("/api/session/start", json={"title": "talk"})
        sid = app.state.engine.session_id
        assert wait_for(lambda: any(e["type"] == "final" for e in c.get(f"/api/sessions/{sid}").json()["events"]))
        assert app.state.engine.slide == 1
        assert c.post("/api/session/stop").json()["voice_commands"] == 0


# --- Profile API tests -------------------------------------------------------

def test_profile_crud():
    c = TestClient(app)
    # Default profile
    p = c.get("/api/profile").json()
    assert p["profile"] == "powerpoint"
    assert "blackout" in p["shortcuts"]
    assert "laser" in p["shortcuts"]

    # Switch to canva
    r = c.put("/api/profile", json={"profile": "canva"}).json()
    assert r["profile"] == "canva"
    assert "laser" not in r["shortcuts"]   # Canva has no laser
    assert "blackout" in r["shortcuts"]

    # Disable a shortcut
    r = c.put("/api/profile", json={"profile": "canva", "disabled_shortcuts": ["blackout"]}).json()
    assert r["shortcuts"]["blackout"]["enabled"] is False

    # Switch to google_slides
    r = c.put("/api/profile", json={"profile": "google_slides"}).json()
    assert r["profile"] == "google_slides"
    assert "whiteout" in r["shortcuts"]
    assert "laser" not in r["shortcuts"]

    # Reset for other tests
    c.put("/api/profile", json={"profile": "powerpoint", "disabled_shortcuts": []})


def test_status_includes_dry_run_and_profile():
    c = TestClient(app)
    s = c.get("/api/status").json()
    assert "dry_run" in s
    assert "profile" in s
    assert isinstance(s["dry_run"], bool)


def test_mid_session_profile_switch(monkeypatch):
    """Switching profile during a live session updates the engine."""
    monkeypatch.setattr("nex.engine.COOLDOWN_S", 0)
    fake = SequenceTranscriber(["lanjut"])
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(utterances(1))
    with TestClient(app) as c:
        c.put("/api/profile", json={"profile": "powerpoint"})
        c.post("/api/session/start", json={"title": "switch test"})
        # Switch to canva mid-session
        r = c.put("/api/profile", json={"profile": "canva"}).json()
        assert r["profile"] == "canva"
        assert app.state.engine.profile == "canva"
        assert app.state.engine.jump_mode == "arrows"  # Canva defaults to arrows
        c.post("/api/session/stop")
        # Reset
        c.put("/api/profile", json={"profile": "powerpoint", "disabled_shortcuts": []})


def _start_and_get_engine(c):
    app.state.transcriber_factory = lambda **kw: SequenceTranscriber(["lanjut"])
    app.state.transcriber = None
    app.state.mic_factory = FakeMic(utterances(0))
    c.post("/api/session/start", json={"title": "jump mode test"})
    eng = app.state.engine
    c.post("/api/session/stop")
    return eng


def test_canva_selected_before_start_uses_arrows():
    """Picking Canva, then starting a session, must jump with arrows (Canva has no number jump)."""
    with TestClient(app) as c:
        c.put("/api/profile", json={"profile": "canva"})
        try:
            assert c.get("/api/profile").json()["jump_mode"] == "arrows"
            assert _start_and_get_engine(c).jump_mode == "arrows"
        finally:
            c.put("/api/profile", json={"profile": "powerpoint", "disabled_shortcuts": []})


def test_manual_jump_mode_override_is_used_and_shown():
    """The drawer's jump-mode radio overrides the profile default, and the UI reads the override back."""
    with TestClient(app) as c:
        c.put("/api/profile", json={"profile": "canva"})
        try:
            c.put("/api/settings", json={"jump_mode": "number"})
            assert c.get("/api/profile").json()["jump_mode"] == "number"
            assert _start_and_get_engine(c).jump_mode == "number"
        finally:
            c.put("/api/profile", json={"profile": "powerpoint", "disabled_shortcuts": []})


def test_switching_profile_resets_jump_mode_override():
    """A manual override belongs to the app it was set for; switching apps goes back to that app's default."""
    with TestClient(app) as c:
        c.put("/api/profile", json={"profile": "powerpoint"})
        c.put("/api/settings", json={"jump_mode": "arrows"})
        c.put("/api/profile", json={"profile": "canva"})
        try:
            assert c.get("/api/profile").json()["jump_mode"] == "arrows"
            c.put("/api/profile", json={"profile": "google_slides"})
            assert c.get("/api/profile").json()["jump_mode"] == "number"
            assert _start_and_get_engine(c).jump_mode == "number"
        finally:
            c.put("/api/profile", json={"profile": "powerpoint", "disabled_shortcuts": []})


# --- Undo ("batal") ------------------------------------------------------------

def test_voice_undo_goes_back(monkeypatch):
    slide, _, s = voice_session(monkeypatch, ["lanjut", "batal"], slides_total=10)
    assert slide == 1
    undo = [e for e in s["events"] if e["type"] == "command" and e["action"] == "undo"]
    assert len(undo) == 1 and undo[0]["slide"] == 1 and undo[0]["source"] == "voice"
    assert s["voice_commands"] == 2


def test_repeated_undo_walks_back(monkeypatch):
    # 1 -> 2 -> 5, then undo -> 2, undo -> 1
    slide, _, s = voice_session(monkeypatch, ["lanjut", "slide 5", "batal", "batalkan"], slides_total=10)
    assert slide == 1
    assert [e["slide"] for e in s["events"] if e["type"] == "command"] == [2, 5, 2, 1]


def test_undo_with_empty_history_is_rejected(monkeypatch):
    slide, _, s = voice_session(monkeypatch, ["batal"], slides_total=10)
    assert slide == 1
    assert any(e["type"] == "rejected" and e["action"] == "undo" for e in s["events"])
    assert s["voice_commands"] == 0


def test_undo_while_paused_is_ignored(monkeypatch):
    slide, state, s = voice_session(monkeypatch, ["lanjut", "stop", "batal"], slides_total=10)
    assert slide == 2 and state == "paused"
    assert not any(e.get("action") == "undo" for e in s["events"])


def manual_session(c, slides_total=10):
    """A running session with a silent mic, for driving the engine with the UI buttons."""
    app.state.transcriber_factory = lambda **kw: FakeTranscriber()
    app.state.transcriber = None
    app.state.mic_factory = FakeMic([])
    assert c.post("/api/session/start", json={"title": "undo", "slides_total": slides_total}).status_code == 201
    return app.state.engine


def test_manual_moves_are_undoable():
    with TestClient(app) as c:
        eng = manual_session(c)
        try:
            act = lambda body: c.post("/api/session/action", json=body).json()
            assert act({"action": "goto", "slide": 5})["slide"] == 5
            assert act({"action": "next"})["slide"] == 6
            assert act({"action": "goto", "slide": 11})["type"] == "rejected"  # rejected moves don't push
            eng.act(("shortcut", "blackout"), "manual")  # shortcuts aren't undoable either
            ev = act({"action": "undo"})
            assert (ev["type"], ev["action"], ev["slide"], ev["source"]) == ("command", "undo", 5, "manual")
            assert {"slides_total", "text", "latency"} <= ev.keys()
            assert act({"action": "undo"})["slide"] == 1
            ev = act({"action": "undo"})
            assert (ev["type"], ev["action"]) == ("rejected", "undo") and ev["reason"]
            assert eng.slide == 1
            assert c.post("/api/session/action", json={"action": "redo"}).status_code == 422
        finally:
            c.post("/api/session/stop")


def test_undo_history_is_capped():
    with TestClient(app) as c:
        eng = manual_session(c, slides_total=100)
        try:
            for n in range(2, 32):  # 30 moves
                eng.act(("goto", n), "manual")
            for _ in range(20):
                assert eng.act(("undo", None), "manual")["type"] == "command"
            assert eng.slide == 11  # back 20 of the 30 moves
            assert eng.act(("undo", None), "manual")["type"] == "rejected"
        finally:
            c.post("/api/session/stop")


def test_undo_in_arrows_mode_counts_from_current_slide(monkeypatch):
    sent = []
    monkeypatch.setattr("nex.keys.send", lambda action, current=None, jump_mode="number":
                        sent.append((action, current, jump_mode)))
    with TestClient(app) as c:
        eng = manual_session(c)
        try:
            eng.jump_mode = "arrows"
            eng.act(("goto", 2), "manual")
            eng.act(("goto", 7), "manual")
            sent.clear()
            assert eng.act(("undo", None), "manual")["slide"] == 2
            assert sent == [(("goto", 2), 7, "arrows")]
        finally:
            c.post("/api/session/stop")


# --- Wake word ---------------------------------------------------------------

def test_wake_word_setting_round_trip():
    c = TestClient(app)
    assert c.get("/api/settings").json()["wake_word"] is False  # off by default
    try:
        assert c.put("/api/settings", json={"wake_word": True}).json()["wake_word"] is True
        assert c.get("/api/settings").json()["wake_word"] is True
        assert c.get("/api/status").json()["settings"]["wake_word"] is True
        assert c.put("/api/settings", json={"wake_word": "kadang"}).status_code == 422
    finally:
        c.put("/api/settings", json={"wake_word": False})
    assert c.get("/api/settings").json()["wake_word"] is False


def wake_session(monkeypatch, texts, slides_total=10):
    c = TestClient(app)
    c.put("/api/settings", json={"wake_word": True})
    try:
        return voice_session(monkeypatch, texts, slides_total)
    finally:
        c.put("/api/settings", json={"wake_word": False})


def test_wake_word_on_needs_nex(monkeypatch):
    slide, state, s = wake_session(monkeypatch, ["lanjut", "slide 4", "nex lanjut", "next slide 5"])
    assert slide == 5 and state == "listening"
    assert [e["text"] for e in s["events"] if e["type"] == "command"] == ["nex lanjut", "next slide 5"]
    assert sum(e["type"] == "final" for e in s["events"]) == 4  # plain speech is still transcribed
    eng = app.state.engine
    assert eng.info()["wake_word"] is True
    assert app.state.transcriber.prompt.startswith("NEX")  # Whisper is nudged to spell it "NEX"


def test_wake_word_off_by_default(monkeypatch):
    slide, _, _ = voice_session(monkeypatch, ["lanjut"], slides_total=10)
    assert slide == 2
    assert app.state.engine.info()["wake_word"] is False
    assert "NEX" not in app.state.transcriber.prompt


def test_wake_word_resume_needs_nex(monkeypatch):
    # "nex stop" pauses; plain "mulai" and "lanjut" are ignored; "nex mulai" resumes; "nex lanjut" works
    slide, state, s = wake_session(monkeypatch, ["stop", "nex stop", "mulai", "lanjut", "nex mulai", "nex lanjut"])
    assert slide == 2 and state == "listening"
    types = [(e["type"], e["action"]) for e in s["events"] if e["type"] in ("control", "command")]
    assert types == [("control", "pause"), ("control", "resume"), ("command", "next")]
    finals = [e["text"] for e in s["events"] if e["type"] == "final"]
    assert "mulai" not in finals and "lanjut" not in finals  # paused: not stored


# --- saved microphone (device_name) ----------------------------------------------
def _fake_sd(monkeypatch):
    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    return fake


def _run_session(c, saved):
    """Start a session with the saved mic name; return (start response, mic_factory), then stop."""
    fake = FakeTranscriber()
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    app.state.mic_factory = FakeMic([])
    c.put("/api/settings", json={"device_name": saved})
    r = c.post("/api/session/start", json={"title": "mic", "slides_total": 3})
    assert r.status_code == 201
    assert wait_for(lambda: app.state.mic_factory.device != "unset")
    return r.json(), app.state.mic_factory


def test_device_name_round_trip(monkeypatch):
    _fake_sd(monkeypatch)
    c = TestClient(app)
    try:
        c.put("/api/settings", json={"device_name": "Samsung USB C Earphone"})
        body = c.get("/api/microphones").json()
        assert body["selected"] == "Samsung USB C Earphone" and body["selected_missing"] is False
        assert body["microphones"] == [{"name": "Samsung USB C Earphone", "default": False},
                                       {"name": "MacBook Microphone", "default": True}]
        c.put("/api/settings", json={"device_name": ""})
        body = c.get("/api/microphones").json()
        assert body["selected"] == "" and body["selected_missing"] is False
    finally:
        c.put("/api/settings", json={"device_name": ""})


def test_microphones_flags_missing_selection(monkeypatch):
    _fake_sd(monkeypatch)
    c = TestClient(app)
    try:
        c.put("/api/settings", json={"device_name": "Gone Mic"})
        body = c.get("/api/microphones").json()
        assert body["selected"] == "Gone Mic" and body["selected_missing"] is True
    finally:
        c.put("/api/settings", json={"device_name": ""})


def test_microphones_dedupes_names(monkeypatch):
    # two identical mics in one host API: one entry, default if either one is
    monkeypatch.setattr("nex.audio._sd", lambda: FakeSD([dev("Mic A"), dev("Mic B"), dev("Mic A")], 2))
    mics = TestClient(app).get("/api/microphones").json()["microphones"]
    assert mics == [{"name": "Mic A", "default": True}, {"name": "Mic B", "default": False}]


def test_microphones_lists_one_host_api(monkeypatch):
    """Windows: only the default host API (MME) and no "Sound Mapper": one entry per mic."""
    monkeypatch.setattr("nex.audio._sd", lambda: FakeSD(
        [dev("Microsoft Sound Mapper - Input"), dev("Microphone (USB Mic)"),
         dev("Microphone (USB Mic)", hostapi=1), dev("Mic (USB Mic) WDM", hostapi=3)], 1))
    mics = TestClient(app).get("/api/microphones").json()["microphones"]
    assert mics == [{"name": "Microphone (USB Mic)", "default": True}]


def test_session_uses_saved_mic_by_name(monkeypatch):
    _fake_sd(monkeypatch)
    with TestClient(app) as c:
        try:
            info, mic = _run_session(c, "Samsung USB C Earphone")
            assert mic.device == 0
            assert info["mic"] == "Samsung USB C Earphone" and "mic_missing" not in info
        finally:
            c.post("/api/session/stop")
            c.put("/api/settings", json={"device_name": ""})


def test_session_falls_back_when_saved_mic_missing(monkeypatch):
    _fake_sd(monkeypatch)
    with TestClient(app) as c:
        try:
            info, mic = _run_session(c, "Gone Mic")
            assert mic.device is None
            assert info["mic"] == "Bawaan sistem" and info["mic_missing"] == "Gone Mic"
        finally:
            c.post("/api/session/stop")
            c.put("/api/settings", json={"device_name": ""})


def test_refresh_refused_while_mic_open(monkeypatch):
    fake = _fake_sd(monkeypatch)
    with TestClient(app) as c:
        try:
            _run_session(c, "")
            n = fake.terminated  # the session start itself re-scanned, before opening the mic
            assert c.get("/api/microphones?refresh=1").status_code == 409
            assert fake.terminated == n
        finally:
            c.post("/api/session/stop")
        assert c.get("/api/microphones?refresh=1").status_code == 200


# --- the device list is re-scanned whenever no stream is open ----------------------
def _session_device(c, fake, saved, change):
    """Save `saved`, change the hardware (no manual refresh), start a session; return (info, device)."""
    try:
        c.put("/api/settings", json={"device_name": saved})
        change(fake)
        return _run_session(c, saved)
    finally:
        c.post("/api/session/stop")
        c.put("/api/settings", json={"device_name": ""})


def test_session_start_sees_unplugged_mic(monkeypatch):
    fake = _fake_sd(monkeypatch)
    with TestClient(app) as c:
        info, mic = _session_device(c, fake, "Samsung USB C Earphone",
                                    lambda f: f.unplug("Samsung USB C Earphone"))
    assert mic.device is None
    assert info["mic"] == "Bawaan sistem" and info["mic_missing"] == "Samsung USB C Earphone"


def test_session_start_sees_plugged_mic(monkeypatch):
    fake = _fake_sd(monkeypatch)
    with TestClient(app) as c:
        info, mic = _session_device(c, fake, "New Mic", lambda f: f.plug(dev("New Mic")))
    assert mic.device == 3 and info["mic"] == "New Mic" and "mic_missing" not in info


def test_session_start_uses_current_index(monkeypatch):
    """Unplugging a mic shifts the indexes: a stale index would open a different mic."""
    fake = _fake_sd(monkeypatch)
    with TestClient(app) as c:
        _, mic = _session_device(c, fake, "MacBook Microphone", lambda f: f.unplug("Samsung USB C Earphone"))
    assert mic.device == 1  # was 2 before the re-scan


def test_session_start_follows_new_system_default(monkeypatch):
    """"Bawaan sistem" (device None) opens PortAudio's default, which is only updated by a re-scan."""
    fake = _fake_sd(monkeypatch)
    fake.plug(dev("USB Mic"))
    fake.set_default("USB Mic")
    seen = {}

    class Spy(FakeMic):
        def __call__(self, device=None):
            seen["default"] = fake.devices[fake.default.device[0]]["name"]
            return super().__call__(device)

    with TestClient(app) as c:
        app.state.mic_factory = Spy([])
        app.state.transcriber_factory = lambda **kw: FakeTranscriber()
        app.state.transcriber = None
        try:
            assert c.post("/api/session/start", json={"title": "x"}).status_code == 201
            assert wait_for(lambda: "default" in seen)
        finally:
            c.post("/api/session/stop")
    assert seen["default"] == "USB Mic"


def test_session_mic_open_error_is_explained(monkeypatch):
    seen = []
    monkeypatch.setattr("nex.app.emit", seen.append)

    def unplugged(device=None):
        raise OSError("Error opening InputStream: Invalid device [PaErrorCode -9996]")

    app.state.mic_factory = unplugged
    app.state.transcriber_factory = lambda **kw: FakeTranscriber()
    app.state.transcriber = None
    with TestClient(app) as c:
        try:
            assert c.post("/api/session/start", json={"title": "x"}).status_code == 201
            assert wait_for(lambda: any(e["type"] == "error" for e in seen))
        finally:
            c.post("/api/session/stop")
    err = next(e for e in seen if e["type"] == "error")
    assert err["message"] == ("Mikrofon tidak bisa dibuka (dicabut?). Tekan ↻ lalu pilih lagi. "
                              "(Error opening InputStream: Invalid device [PaErrorCode -9996])")
