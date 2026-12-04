"""Mic checker: level verdict, one-phrase test, and the /api/mic/check endpoints."""
import queue
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from nex import miccheck
from nex.app import app
from nex.asr import SR
from nex.miccheck import MicCheck
from test_api import FakeMic, FakeTranscriber, wait_for
from test_audio import FakeSD, dev
from test_recognizer import N, loud, quiet


def zeros(n):
    """What a mic without OS permission delivers: exact digital silence."""
    return [np.zeros(N, dtype=np.float32) for _ in range(n)]


def medium(n, level=0.0045):
    """Blocks with an RMS between the 0.003 noise-floor threshold and twice it."""
    t = np.arange(N) / SR
    return [(level * np.sqrt(2) * np.sin(2 * np.pi * 220 * t)).astype(np.float32) for _ in range(n)]


class LiveMic:
    """A mic the test feeds by hand (blocks arrive only when pushed), counting open streams."""

    def __init__(self, on_open=None, on_close=None):
        self.on_close = on_close
        self.q = queue.Queue()
        self.open = self.max_open = self.opened = 0
        self.devices = []
        self.on_open = on_open
        self._lock = threading.Lock()

    def push(self, blocks):
        for b in blocks:
            self.q.put(b)

    def __call__(self, device=None):
        self.devices.append(device)
        return _Stream(self)


class _Stream:
    def __init__(self, mic):
        self.mic = mic

    def __enter__(self):
        m = self.mic
        if m.on_open:
            m.on_open()
        with m._lock:
            m.open += 1
            m.opened += 1
            m.max_open = max(m.max_open, m.open)
        return self

    def __exit__(self, *a):
        if self.mic.on_close:
            self.mic.on_close()
        with self.mic._lock:
            self.mic.open -= 1

    def read(self, timeout=0.5):
        return self.mic.q.get(timeout=0.02)


@pytest.fixture(autouse=True)
def _no_leftover_threads():
    yield
    mc = getattr(app.state, "mic_check", None)
    if mc:
        mc.stop()
        assert not mc.thread.is_alive()
    app.state.mic_check = None
    eng = app.state.engine
    if eng:
        eng.stop()


@pytest.fixture
def events(monkeypatch):
    seen = []
    monkeypatch.setattr("nex.app.emit", seen.append)
    return seen


def _fake_transcriber(text="lanjut"):
    fake = FakeTranscriber()
    fake.script = [text]
    app.state.transcriber_factory = lambda **kw: fake
    app.state.transcriber = None
    return fake


def _tests(evs, stage=None):
    return [e for e in evs if e["type"] == "mic_test" and (stage is None or e["stage"] == stage)]


SETTINGS = {"chunk_s": 1.0, "silence_s": 0.6, "profile": "powerpoint", "disabled_shortcuts": [],
            "wake_word": False, "model": "tiny", "language": "id", "mic_name": "Bawaan sistem"}


# --- MicCheck unit tests -----------------------------------------------------------
def test_level_verdicts():
    seen = []
    mic = FakeMic(quiet(8) + loud(4) + quiet(20) + medium(2))
    mc = MicCheck(mic, None, seen.append, lambda s: FakeTranscriber(), SETTINGS)
    mc.start()
    try:
        assert wait_for(lambda: not mic.blocks)
        assert wait_for(lambda: sum(e["type"] == "mic_level" for e in seen) == 34)
    finally:
        mc.stop()
    levels = [e for e in seen if e["type"] == "mic_level"]
    verdicts = [e["verdict"] for e in levels]
    assert verdicts[:8] == ["calibrating"] * 8
    assert verdicts[8] == "good"
    assert verdicts[31] == "silent"  # 12+ quiet blocks after the loud ones: nothing above the threshold
    assert verdicts[-1] == "quiet"  # above the threshold but under twice it
    assert all(isinstance(e["rms"], float) for e in levels)
    assert mc.threshold == pytest.approx(miccheck.NOISE_FLOOR, rel=0.05)
    assert seen[0] == {"type": "mic_check", "state": "running", "mic": "Bawaan sistem"}
    assert seen[-1] == {"type": "mic_check", "state": "stopped", "mic": "Bawaan sistem"}
    assert not mc.running


def test_check_auto_stops_after_timeout(monkeypatch):
    monkeypatch.setattr("nex.miccheck.CHECK_TIMEOUT_S", 0.2)
    seen = []
    mc = MicCheck(LiveMic(), None, seen.append, lambda s: FakeTranscriber(), SETTINGS)
    mc.start()
    try:
        assert mc.running
        assert wait_for(lambda: not mc.running, timeout=3)
        assert wait_for(lambda: {"type": "mic_check", "state": "stopped", "mic": "Bawaan sistem"} in seen)
    finally:
        mc.stop()


def test_test_keeps_check_alive_while_loading(monkeypatch):
    """A slow first model load must not be cut off by the idle auto-stop."""
    monkeypatch.setattr("nex.miccheck.CHECK_TIMEOUT_S", 0.2)
    release = threading.Event()

    def slow_load(settings):
        release.wait(3)
        return FakeTranscriber()

    seen = []
    mic = LiveMic()
    mc = MicCheck(mic, None, seen.append, slow_load, SETTINGS)
    mc.start()
    try:
        assert mc.test() is True
        assert mc.test() is False  # one test at a time
        mic.push(quiet(8))
        time.sleep(0.5)
        assert mc.running  # still loading, so not idle
        assert [e["stage"] for e in _tests(seen)] == ["loading"]
        release.set()
    finally:
        release.set()
        mc.stop()


def test_level_events_flow_while_loading():
    release = threading.Event()
    seen = []
    mic = LiveMic()
    mc = MicCheck(mic, None, seen.append, lambda s: (release.wait(3), FakeTranscriber())[1], SETTINGS)
    mc.start()
    try:
        mc.test()
        mic.push(quiet(4))
        assert wait_for(lambda: sum(e["type"] == "mic_level" for e in seen) == 4)
    finally:
        release.set()
        mc.stop()


def test_test_load_failure_reports_result():
    def broken(settings):
        raise RuntimeError("model missing")

    seen = []
    mc = MicCheck(LiveMic(), None, seen.append, broken, SETTINGS)
    mc.start()
    try:
        mc.test()
        assert wait_for(lambda: _tests(seen, "result"))
        res = _tests(seen, "result")[0]
        assert (res["text"], res["action"], res["ok"]) == ("", None, False)
        assert "model missing" in res["error"]
        assert mc.running and mc.test() is True  # can try again
    finally:
        mc.stop()


# --- API ------------------------------------------------------------------------------
def _start_check(c, mic, device_name=""):
    app.state.mic_factory = mic
    r = c.post("/api/mic/check", json={"device_name": device_name})
    assert r.status_code == 200, r.text
    return r.json()


def _calibrate(mic):
    mic.push(quiet(8))
    assert wait_for(lambda: app.state.mic_check.threshold is not None)


def test_test_phrase_recognizes_command(monkeypatch, events):
    def no_keys(*a, **kw):
        raise AssertionError("a mic check must never press keys")

    monkeypatch.setattr("nex.keys.send", no_keys)
    monkeypatch.setattr("nex.keys.send_shortcut", no_keys)
    _fake_transcriber("lanjut")
    mic = LiveMic()
    with TestClient(app) as c:
        sessions_before = len(c.get("/api/sessions").json())
        try:
            body = _start_check(c, mic)
            assert body == {"state": "running", "mic": "Bawaan sistem"}
            assert c.post("/api/mic/check/test").status_code == 200  # before calibration
            assert c.post("/api/mic/check/test").status_code == 409  # a test is already in progress
            _calibrate(mic)
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(loud(2) + quiet(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
        assert [e["stage"] for e in _tests(events)] == ["loading", "calibrating", "listening", "result"]
        res = _tests(events, "result")[0]
        assert res == {"type": "mic_test", "stage": "result", "text": "lanjut", "action": "next", "ok": True}
        assert len(c.get("/api/sessions").json()) == sessions_before  # nothing stored


@pytest.mark.parametrize("text, action", [("slide 4", "goto:4"), ("layar hitam", "shortcut:blackout"),
                                          ("batal", "undo"), ("balik", "prev"),
                                          ("dan selanjutnya kita bahas", None)])
def test_test_phrase_action_strings(events, text, action):
    _fake_transcriber(text)
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            _calibrate(mic)
            c.post("/api/mic/check/test")
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(loud(2) + quiet(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
    res = _tests(events, "result")[0]
    assert (res["action"], res["ok"]) == (action, action is not None)


def test_test_phrase_respects_wake_word(events):
    fake = _fake_transcriber("lanjut")
    mic = LiveMic()
    with TestClient(app) as c:
        c.put("/api/settings", json={"wake_word": True, "chunk_s": 3.0})
        try:
            _start_check(c, mic)
            _calibrate(mic)
            for text in ("lanjut", "nex lanjut"):
                fake.script = [text]
                n = len(_tests(events, "result"))
                assert c.post("/api/mic/check/test").status_code == 200
                assert wait_for(lambda: len(_tests(events, "listening")) == n + 1)
                mic.push(loud(2) + quiet(4))
                assert wait_for(lambda: len(_tests(events, "result")) == n + 1)
        finally:
            c.post("/api/mic/check/stop")
            c.put("/api/settings", json={"wake_word": False, "chunk_s": 1.0})
    first, second = _tests(events, "result")
    assert (first["text"], first["ok"], first["action"]) == ("lanjut", False, None)
    assert (second["text"], second["ok"], second["action"]) == ("nex lanjut", True, "next")
    # calibrated before each test: no calibrating stage
    assert [e["stage"] for e in _tests(events)] == ["loading", "listening", "result"] * 2


def test_test_phrase_times_out(monkeypatch, events):
    monkeypatch.setattr("nex.miccheck.TEST_TIMEOUT_S", 0.3)
    _fake_transcriber("lanjut")
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            _calibrate(mic)
            c.post("/api/mic/check/test")
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(quiet(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
    res = _tests(events, "result")[0]
    assert (res["text"], res["action"], res["ok"], res["reason"]) == ("", None, False, "silence")


def test_check_reports_mic_open_error(events):
    def busy(device=None):
        raise RuntimeError("device busy")

    with TestClient(app) as c:
        app.state.mic_factory = busy
        r = c.post("/api/mic/check", json={"device_name": ""})
        assert r.status_code < 500
        error = r.json()["error"]
        assert r.json()["state"] == "stopped"
        assert error == "Mikrofon tidak bisa dibuka (dicabut?). Tekan ↻ lalu pilih lagi. (device busy)"
        assert wait_for(lambda: any(e["type"] == "mic_check" and e["state"] == "stopped" for e in events))
    err = next(i for i, e in enumerate(events) if e["type"] == "error")
    stopped = next(i for i, e in enumerate(events) if e["type"] == "mic_check" and e["state"] == "stopped")
    assert events[err]["message"] == error and err < stopped
    assert not app.state.mic_check.running


def test_check_restarts_and_stop_is_idempotent(events):
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            first = app.state.mic_check
            _start_check(c, mic)
            assert app.state.mic_check is not first and not first.running and app.state.mic_check.running
            assert mic.max_open == 1 and mic.opened == 2
        finally:
            # navigator.sendBeacon: no JSON body, text/plain or no content type at all
            assert c.post("/api/mic/check/stop").status_code == 200
            assert c.post("/api/mic/check/stop", content=b"",
                          headers={"content-type": "text/plain;charset=UTF-8"}).status_code == 200
            assert c.post("/api/mic/check/stop", content=b"x").status_code == 200
        assert not app.state.mic_check.running and mic.open == 0


def test_session_start_stops_running_check(events):
    state = {}

    def on_open():
        if mic.opened == 1:  # the second open is the session's
            mc = app.state.mic_check
            state["check_running"] = mc.running
            state["check_thread_alive"] = mc.thread.is_alive()

    mic = LiveMic(on_open)
    _fake_transcriber("lanjut")
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            assert app.state.mic_check.running
            r = c.post("/api/session/start", json={"title": "after check"})
            assert r.status_code == 201
            assert wait_for(lambda: mic.opened == 2)
            assert state == {"check_running": False, "check_thread_alive": False}
            assert mic.max_open == 1
            assert c.post("/api/mic/check/test").status_code == 409
        finally:
            c.post("/api/session/stop")


def test_check_refused_during_session(events):
    _fake_transcriber("lanjut")
    with TestClient(app) as c:
        app.state.mic_factory = FakeMic([])
        try:
            assert c.post("/api/session/start", json={"title": "busy"}).status_code == 201
            r = c.post("/api/mic/check", json={"device_name": ""})
            assert r.status_code == 409 and r.json()["detail"] == "Sesi sedang berjalan"
        finally:
            c.post("/api/session/stop")


def test_test_without_check():
    c = TestClient(app)
    app.state.mic_check = None
    assert c.post("/api/mic/check/test").status_code == 409
    assert c.post("/api/mic/check/stop").status_code == 200  # nothing to stop: still fine


def test_unknown_mic_404(monkeypatch):
    monkeypatch.setattr("nex.audio._sd", lambda: FakeSD())
    r = TestClient(app).post("/api/mic/check", json={"device_name": "Gone Mic"})
    assert r.status_code == 404 and r.json()["detail"] == "Mikrofon tidak ditemukan"
    assert app.state.mic_check is None


def test_check_uses_named_mic(monkeypatch, events):
    monkeypatch.setattr("nex.audio._sd", lambda: FakeSD())
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            body = _start_check(c, mic, "Samsung USB C Earphone")
            assert body["mic"] == "Samsung USB C Earphone" and mic.devices == [0]
        finally:
            c.post("/api/mic/check/stop")


def test_refresh_refused_while_mic_open(monkeypatch, events):
    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    with TestClient(app) as c:
        try:
            _start_check(c, LiveMic())
            n = fake.terminated  # the check start itself re-scanned, before opening the mic
            r = c.get("/api/microphones?refresh=1")
            assert r.status_code == 409
            assert fake.terminated == n
        finally:
            c.post("/api/mic/check/stop")
        assert c.get("/api/microphones?refresh=1").status_code == 200


def test_portaudio_errors_are_503(monkeypatch):
    class BrokenSD(FakeSD):
        def query_devices(self):
            raise OSError("PortAudio not initialized")

    monkeypatch.setattr("nex.audio._sd", lambda: BrokenSD())
    _fake_transcriber("lanjut")
    c = TestClient(app)
    r = c.get("/api/microphones")
    assert r.status_code == 503
    assert r.json()["detail"] == "Daftar mikrofon tidak bisa dibaca: PortAudio not initialized"
    assert c.post("/api/mic/check", json={"device_name": "Some Mic"}).status_code == 503
    c.put("/api/settings", json={"device_name": "Some Mic"})
    try:
        r = c.post("/api/session/start", json={"title": "x"})
        assert r.status_code == 503 and "PortAudio not initialized" in r.json()["detail"]
        assert app.state.engine is None or app.state.engine.state == "stopped"
    finally:
        c.put("/api/settings", json={"device_name": ""})


def test_shutdown_stops_check(events):
    mic = LiveMic()
    with TestClient(app) as c:
        _start_check(c, mic)
        mc = app.state.mic_check
    assert not mc.running and not mc.thread.is_alive() and mic.open == 0


# --- a mic without permission: exact zeros ---------------------------------------------
def test_all_zero_audio_is_no_signal():
    seen = []
    mic = FakeMic(zeros(8) + zeros(3) + loud(1) + zeros(2))
    mc = MicCheck(mic, None, seen.append, lambda s: FakeTranscriber(), SETTINGS)
    mc.start()
    try:
        assert wait_for(lambda: sum(e["type"] == "mic_level" for e in seen) == 14)
    finally:
        mc.stop()
    verdicts = [e["verdict"] for e in seen if e["type"] == "mic_level"]
    # once real audio arrived, zeros are just a pause again
    assert verdicts == ["calibrating"] * 8 + ["no_signal"] * 3 + ["good"] * 3


def test_quiet_room_is_not_no_signal():
    seen = []
    mic = FakeMic(zeros(7) + quiet(1) + zeros(2))
    mc = MicCheck(mic, None, seen.append, lambda s: FakeTranscriber(), SETTINGS)
    mc.start()
    try:
        assert wait_for(lambda: sum(e["type"] == "mic_level" for e in seen) == 10)
    finally:
        mc.stop()
    assert [e["verdict"] for e in seen if e["type"] == "mic_level"][8:] == ["silent"] * 2


def test_test_phrase_reports_no_signal(monkeypatch, events):
    monkeypatch.setattr("nex.miccheck.TEST_TIMEOUT_S", 0.3)
    _fake_transcriber("lanjut")
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            mic.push(zeros(8))
            assert wait_for(lambda: app.state.mic_check.threshold is not None)
            c.post("/api/mic/check/test")
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(zeros(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
    res = _tests(events, "result")[0]
    assert (res["text"], res["ok"], res["reason"]) == ("", False, "no_signal")


# --- test phrase timing and "heard but not understood" -----------------------------------
def test_test_phrase_does_not_time_out_mid_utterance(monkeypatch, events):
    monkeypatch.setattr("nex.miccheck.TEST_TIMEOUT_S", 0.3)
    _fake_transcriber("lanjut")
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            _calibrate(mic)
            c.post("/api/mic/check/test")
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(loud(2))  # speaking when the deadline passes
            assert wait_for(lambda: mic.q.empty())
            time.sleep(0.4)
            assert not _tests(events, "result")
            mic.push(quiet(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
    res = _tests(events, "result")[0]
    assert (res["text"], res["action"], res["ok"]) == ("lanjut", "next", True)


def test_test_phrase_gives_up_after_max_utterance(monkeypatch):
    """Buffered speech holds the deadline only up to the recognizer's max utterance length."""
    monkeypatch.setattr("nex.miccheck.TEST_TIMEOUT_S", 0.1)
    fake = FakeTranscriber()
    fake.script = ["lanjut"]
    seen = []
    mic = LiveMic()
    mc = MicCheck(mic, None, seen.append, lambda s: fake, {**SETTINGS, "chunk_s": 3.0})
    mc.start()
    try:
        mic.push(quiet(8))
        assert wait_for(lambda: mc.threshold is not None)
        mc.test()
        assert wait_for(lambda: _tests(seen, "listening"))
        mc._rec.max_utt_s = 0.3  # the cap: deadline + max_utt_s (one 0.25 s block stays buffered)
        mic.push(loud(1))  # speech starts, then the audio stops arriving
        assert wait_for(lambda: _tests(seen, "result"))
    finally:
        mc.stop()
    res = _tests(seen, "result")[0]
    assert (res["text"], res["action"]) == ("lanjut", "next")  # the buffered speech was still used


def test_test_phrase_heard_but_no_words(monkeypatch, events):
    monkeypatch.setattr("nex.miccheck.TEST_TIMEOUT_S", 0.3)
    _fake_transcriber("")  # Whisper found no words in the sound
    mic = LiveMic()
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            _calibrate(mic)
            c.post("/api/mic/check/test")
            assert wait_for(lambda: _tests(events, "listening"))
            mic.push(loud(2) + quiet(4))
            assert wait_for(lambda: _tests(events, "result"))
        finally:
            c.post("/api/mic/check/stop")
    res = _tests(events, "result")[0]
    assert (res["text"], res["ok"], res["reason"]) == ("", False, "unrecognized")


def test_stop_waits_for_the_model_loader():
    release = threading.Event()
    mc = MicCheck(LiveMic(), None, lambda e: None, lambda s: (release.wait(3), FakeTranscriber())[1], SETTINGS)
    mc.start()
    assert mc.test() is True
    threading.Timer(0.05, release.set).start()
    mc.stop()
    assert not mc._loader.is_alive() and not mc.thread.is_alive()


# --- device list re-scans, one mic owner ------------------------------------------------
def test_check_start_sees_plugged_and_unplugged_mics(monkeypatch, events):
    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    mic = LiveMic()
    fake.busy = lambda: mic.open > 0
    with TestClient(app) as c:
        try:
            _start_check(c, mic, "Samsung USB C Earphone")
            fake.plug(dev("New Mic"))
            fake.unplug("Samsung USB C Earphone")
            # no manual refresh: starting a check re-scans once the old check has closed its stream
            assert _start_check(c, mic, "New Mic")["mic"] == "New Mic"
            assert mic.devices == [0, 2]
            r = c.post("/api/mic/check", json={"device_name": "Samsung USB C Earphone"})
            assert r.status_code == 404
        finally:
            c.post("/api/mic/check/stop")
    assert mic.max_open == 1


def test_session_start_rescans_after_stopping_check(monkeypatch, events):
    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    mic = LiveMic()
    fake.busy = lambda: mic.open > 0
    _fake_transcriber("lanjut")
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            n = fake.initialized
            assert c.post("/api/session/start", json={"title": "x"}).status_code == 201
            assert fake.initialized == n + 1
        finally:
            c.post("/api/session/stop")


def test_refresh_refused_while_stopping_check_holds_stream(monkeypatch, events):
    """running is False as soon as stop is asked; the stream is only closed when the thread ends."""
    fake = FakeSD()
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    release = threading.Event()
    mic = LiveMic(on_close=lambda: release.wait(3))
    fake.busy = lambda: mic.open > 0
    with TestClient(app) as c:
        try:
            _start_check(c, mic)
            n = fake.terminated
            mc = app.state.mic_check
            mc._stop.set()  # stop asked, thread still closing the stream
            assert wait_for(lambda: not mc.running)
            assert mc.thread.is_alive()
            assert c.get("/api/microphones?refresh=1").status_code == 409
            assert fake.terminated == n
        finally:
            release.set()
            c.post("/api/mic/check/stop")
        assert c.get("/api/microphones?refresh=1").status_code == 200


def _blocked_by_mic_lock(request):
    """True if `request` waits while _mic_lock is held, and completes once it is released."""
    from nex.app import _mic_lock

    done = threading.Event()
    with _mic_lock:
        t = threading.Thread(target=lambda: (request(), done.set()), daemon=True)
        t.start()
        waited = not done.wait(0.2)
    return waited and done.wait(3)


def test_refresh_takes_mic_lock():
    c = TestClient(app)
    assert _blocked_by_mic_lock(lambda: c.get("/api/microphones?refresh=1"))


def test_stop_takes_mic_lock():
    """A pagehide beacon landing while a check starts must not stop the old check and miss the new one."""
    c = TestClient(app)
    assert _blocked_by_mic_lock(lambda: c.post("/api/mic/check/stop", content=b""))
