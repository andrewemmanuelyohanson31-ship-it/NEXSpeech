"""NEX backend API. Run: python -m nex  (serves on http://127.0.0.1:8000, docs at /docs)

Binds to localhost only: this server can press keys on the machine, so it must not be reachable
from the network.
"""
import asyncio
import os
import threading
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import keys
from .audio import list_devices, rescan, resolve_device
from .db import DB
from .engine import Engine
from .miccheck import MicCheck
from .profiles import get_profile as _get_profile_def

@asynccontextmanager
async def lifespan(app):
    app.state.loop = asyncio.get_running_loop()  # engine thread posts WebSocket events onto this loop
    yield
    _stop_mic_check()
    if app.state.engine:
        app.state.engine.stop()


app = FastAPI(title="NEX backend", version="0.2.0", lifespan=lifespan)
app.state.db = DB()
app.state.engine = None
app.state.transcriber = None
app.state.transcriber_factory = None  # tests inject a fake; default loads faster-whisper
app.state.mic_factory = None
app.state.mic_check = None  # the running (or last) MicCheck
app.state.loading = False
clients: set[WebSocket] = set()
_model_lock = threading.Lock()
_mic_lock = threading.Lock()  # one mic owner at a time: a check and a session never start together


# --- schemas ---------------------------------------------------------------
class ScriptIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    platform: Optional[str] = Field(None, max_length=50)
    slides: list[str] = Field(default_factory=list, max_length=500)  # script text per slide
    vocab: str = Field("", max_length=2000)  # extra words appended to the Whisper prompt


class SettingsIn(BaseModel):
    model: Optional[Literal["tiny", "base", "small", "medium"]] = None
    language: Optional[Literal["id", "en", ""]] = None  # "" = auto-detect
    chunk_s: Optional[float] = Field(None, ge=0.25, le=3)
    silence_s: Optional[float] = Field(None, ge=0.25, le=2)
    jump_mode: Optional[Literal["number", "arrows"]] = None
    device_name: Optional[str] = Field(None, max_length=200)  # "" = system default mic
    profile: Optional[Literal["canva", "powerpoint", "google_slides"]] = None
    disabled_shortcuts: Optional[list[str]] = None
    wake_word: Optional[bool] = None  # only "NEX <command>" counts


class ProfileIn(BaseModel):
    profile: Literal["canva", "powerpoint", "google_slides"]
    disabled_shortcuts: list[str] = Field(default_factory=list)


class StartIn(BaseModel):
    title: str = Field("Sesi tanpa judul", max_length=200)
    script_id: Optional[int] = None
    slides_total: Optional[int] = Field(None, ge=1, le=500)


class MicCheckIn(BaseModel):
    device_name: str = Field("", max_length=200)  # "" = system default mic


class ActionIn(BaseModel):
    action: Literal["next", "prev", "goto", "undo"]
    slide: Optional[int] = Field(None, ge=1, le=500)


class FeedbackIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)  # participant code (U1..U5), never a name
    role: Optional[str] = Field(None, max_length=100)
    ease: int = Field(ge=1, le=5)
    responsiveness: int = Field(ge=1, le=5)
    quality: int = Field(ge=1, le=5)
    satisfaction: int = Field(ge=1, le=5)
    useful: Optional[str] = Field(None, max_length=2000)
    confusing: Optional[str] = Field(None, max_length=2000)
    missing: Optional[str] = Field(None, max_length=2000)
    session_id: Optional[int] = None


# --- live events -------------------------------------------------------------
def emit(ev):
    """Called from the engine thread; hands the event to the asyncio loop for all browsers."""
    loop = getattr(app.state, "loop", None)
    if loop and clients:
        asyncio.run_coroutine_threadsafe(_broadcast(ev), loop)


async def _broadcast(ev):
    for ws in list(clients):
        try:
            await ws.send_json(ev)
        except Exception:
            clients.discard(ws)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    eng = app.state.engine
    await ws.send_json({"type": "state", **(eng.info() if eng else {"state": "idle"})})
    try:
        while True:
            await ws.receive_text()  # keep-alive; the UI sends actions over REST
    except WebSocketDisconnect:
        clients.discard(ws)


# --- model -------------------------------------------------------------------
def _get_transcriber(settings, vocab=""):
    from .asr import PROMPT, Transcriber

    with _model_lock:
        t = app.state.transcriber
        if t is None or (t.model_size, t.language) != (settings["model"], settings["language"]):
            app.state.loading = True
            try:
                factory = app.state.transcriber_factory or Transcriber
                t = app.state.transcriber = factory(model_size=settings["model"], language=settings["language"])
            finally:
                app.state.loading = False
        t.prompt = PROMPT + (", " + vocab if vocab else "")
        if settings.get("wake_word"):  # teach Whisper to write the wake word as "NEX"
            from .commands import WAKE_PROMPT

            t.prompt = WAKE_PROMPT + ", " + t.prompt
        return t


@app.post("/api/model/load")
def load_model():
    t = _get_transcriber(app.state.db.settings())
    return {"model": t.model_size, "language": t.language, "loaded": True}


@app.get("/api/status")
def status():
    t, eng = app.state.transcriber, app.state.engine
    try:
        mics = list_devices()
    except Exception as e:
        mics, mic_error = [], str(e)
    else:
        mic_error = None
    settings = app.state.db.settings()
    return {"model": {"loaded": t is not None, "loading": app.state.loading,
                      "name": getattr(t, "model_size", None)},
            "microphones": mics, "mic_error": mic_error,
            "session": eng.info() if eng else {"state": "idle"},
            "settings": settings,
            "dry_run": keys.DRY_RUN,
            "profile": settings.get("profile", "powerpoint")}


# --- profile -----------------------------------------------------------------
@app.get("/api/profile")
def get_profile():
    settings = app.state.db.settings()
    profile_name = settings.get("profile", "powerpoint")
    p = _get_profile_def(profile_name)
    p["jump_mode"] = settings.get("jump_mode") or p["jump_mode"]  # the mode a session will really use
    disabled = set(settings.get("disabled_shortcuts", []))
    for sid in disabled:
        if sid in p["shortcuts"]:
            p["shortcuts"][sid]["enabled"] = False
    return {"profile": profile_name, **p}


@app.put("/api/profile")
def put_profile(body: ProfileIn):
    """Switch profile — allowed mid-session."""
    # a manual jump-mode override belongs to the old app: reset it to the new app's default
    app.state.db.save_settings({"profile": body.profile,
                                 "disabled_shortcuts": body.disabled_shortcuts,
                                 "jump_mode": _get_profile_def(body.profile)["jump_mode"]})
    from .commands import invalidate_trigger_cache
    invalidate_trigger_cache()
    eng = app.state.engine
    if eng and eng.state != "stopped":
        eng.set_profile(body.profile, body.disabled_shortcuts)
    return get_profile()


# --- scripts (Naskah) ----------------------------------------------------------
@app.get("/api/scripts")
def list_scripts():
    return app.state.db.scripts()


@app.post("/api/scripts", status_code=201)
def create_script(s: ScriptIn):
    return app.state.db.script(app.state.db.save_script(s.title, s.platform, s.slides, s.vocab))


@app.get("/api/scripts/{sid}")
def get_script(sid: int):
    return app.state.db.script(sid) or _404("script")


@app.put("/api/scripts/{sid}")
def update_script(sid: int, s: ScriptIn):
    get_script(sid)
    return app.state.db.script(app.state.db.save_script(s.title, s.platform, s.slides, s.vocab, sid))


@app.delete("/api/scripts/{sid}", status_code=204)
def delete_script(sid: int):
    if not app.state.db.delete_script(sid):
        _404("script")


# --- microphones ----------------------------------------------------------------
@app.get("/api/microphones")
def microphones(refresh: bool = False):
    if refresh:
        with _mic_lock:  # no check or session can open a mic while PortAudio re-initialises
            if _mic_open():
                raise HTTPException(409, "Hentikan cek mikrofon atau sesi sebelum memuat ulang daftar")
            _portaudio(rescan)
    mics = {}  # two identical mics share a name: one entry, as resolve_device picks the first
    for d in _portaudio(list_devices):
        m = mics.setdefault(d["name"], {"name": d["name"], "default": False})
        m["default"] = m["default"] or d["default"]
    selected = app.state.db.settings()["device_name"]
    return {"microphones": list(mics.values()), "selected": selected,
            "selected_missing": _portaudio(resolve_device, selected)[1]}


def _portaudio(fn, *args):
    """Device-list calls: a PortAudio failure becomes a clear 503 instead of a bare 500."""
    try:
        return fn(*args)
    except Exception as e:
        raise HTTPException(503, f"Daftar mikrofon tidak bisa dibaca: {e}")


def _mic_open():
    """True while a session or a check may hold a mic stream. A stopping check counts until its
    thread has ended (running turns False as soon as stop is asked, before the stream is closed);
    an engine is "stopped" only after its stream is closed."""
    eng, mc = app.state.engine, app.state.mic_check
    return bool((eng and eng.state != "stopped") or (mc and mc.thread.is_alive()))


def _rescan():
    """Re-read the device list before opening a mic (caller holds _mic_lock, no stream open), so an
    unplugged or newly plugged mic and a changed OS default are seen without a manual ↻."""
    if not _mic_open():  # e.g. a check thread that did not stop in time: keep the cached list
        _portaudio(rescan)


# --- mic checker ------------------------------------------------------------------
def _stop_mic_check():
    mc = app.state.mic_check
    if mc:
        mc.stop()  # joins its threads, so the mic is closed when this returns


@app.post("/api/mic/check")
def start_mic_check(body: MicCheckIn):
    """Open the mic and stream level events; restarts if a check is already running."""
    with _mic_lock:
        if app.state.engine and app.state.engine.state != "stopped":
            raise HTTPException(409, "Sesi sedang berjalan")
        _stop_mic_check()
        _rescan()
        idx, missing = _portaudio(resolve_device, body.device_name)
        if missing:
            raise HTTPException(404, "Mikrofon tidak ditemukan")
        shown = body.device_name if idx is not None else "Bawaan sistem"
        settings = {**app.state.db.settings(), "device": idx, "mic_name": shown}
        mc = app.state.mic_check = MicCheck(app.state.mic_factory, idx, emit, _get_transcriber, settings)
        mc.start()
    return {"state": "running" if mc.running else "stopped", "mic": shown,
            **({"error": mc.error} if mc.error else {})}


@app.post("/api/mic/check/test")
def mic_check_test():
    mc = app.state.mic_check
    if not mc or not mc.running:
        raise HTTPException(409, "Cek mikrofon belum berjalan")
    if not mc.test():
        raise HTTPException(409, "Tes mikrofon sedang berjalan")
    return {"state": "testing"}


@app.post("/api/mic/check/stop")
def stop_mic_check():
    """No body needed: the page calls this with navigator.sendBeacon when it is hidden or closed.
    Serialised with check start, so a beacon can't stop the old check while a new one opens."""
    with _mic_lock:
        _stop_mic_check()
    return {"state": "stopped"}


# --- live session --------------------------------------------------------------
@app.post("/api/session/start", status_code=201)
def start_session(body: StartIn):
    db = app.state.db
    with _mic_lock:  # no check can open the mic between stopping it and the engine opening it
        if app.state.engine and app.state.engine.state != "stopped":
            raise HTTPException(409, "A session is already running")
        script = get_script(body.script_id) if body.script_id else None
        total = body.slides_total or (len(script["slides"]) if script and script["slides"] else None)
        settings = db.settings()
        # before the model call: also waits for a check's test-phrase model load, so it can't
        # overwrite this session's prompt (vocab) after we set it
        _stop_mic_check()
        _rescan()  # the mic is closed now: re-read the devices, then map the saved name
        idx, missing = _portaudio(resolve_device, settings["device_name"])
        shown = settings["device_name"] if idx is not None else "Bawaan sistem"
        transcriber = _get_transcriber(settings, script["vocab"] if script else "")
        sid = db.start_session(body.title, body.script_id, settings["model"], settings["language"],
                               settings["chunk_s"], total)
        eng = app.state.engine = Engine(transcriber, db, emit, {**settings, "device": idx, "mic_name": shown},
                                        sid, total, app.state.mic_factory)
        eng.start()
    return {**eng.info(), **({"mic_missing": settings["device_name"]} if missing else {})}


def _engine():
    eng = app.state.engine
    if not eng or eng.state == "stopped":
        raise HTTPException(409, "No running session")
    return eng


@app.post("/api/session/pause")
def pause():
    _engine().pause()
    return app.state.engine.info()


@app.post("/api/session/resume")
def resume():
    _engine().resume()
    return app.state.engine.info()


@app.post("/api/session/stop")
def stop():
    eng = _engine()
    eng.stop()
    return app.state.db.session(eng.session_id)


@app.post("/api/session/action")
def manual_action(body: ActionIn):
    if body.action == "goto" and not body.slide:
        raise HTTPException(422, "goto needs a slide number")
    return _engine().act((body.action, body.slide), "manual")


# --- history (Riwayat), feedback (Review), settings (Pengaturan) -----------------
@app.get("/api/sessions")
def list_sessions():
    return app.state.db.sessions()


@app.get("/api/sessions/{sid}")
def get_session(sid: int):
    return app.state.db.session(sid) or _404("session")


@app.get("/api/feedback")
def list_feedback():
    return app.state.db.feedback()


@app.post("/api/feedback", status_code=201)
def add_feedback(f: FeedbackIn):
    return {"id": app.state.db.add_feedback(f.model_dump())}


@app.get("/api/settings")
def get_settings():
    return app.state.db.settings()


@app.put("/api/settings")
def put_settings(s: SettingsIn):
    if app.state.engine and app.state.engine.state != "stopped":
        raise HTTPException(409, "Stop the session before changing settings")
    return app.state.db.save_settings(s.model_dump(exclude_none=True))


def _404(what):
    raise HTTPException(404, f"{what} not found")


_frontend = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(_frontend):  # the web UI (Figma screens) goes here later
    app.mount("/", StaticFiles(directory=_frontend, html=True), name="frontend")
