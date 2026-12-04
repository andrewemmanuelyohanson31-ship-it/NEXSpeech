# Mic Checker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the presenter pick a microphone by name, see its live level with a verdict, and run a one-phrase recognition test, all before starting a session.

**Architecture:** NEX opens the mic itself with the existing `Mic` capture class. A new `MicCheck` (own thread, own `StreamingRecognizer`) owns the mic while checking and emits websocket events; a session always stops any check first, so one stream at a time. The mic choice is stored as a device *name* and resolved to a PortAudio index at session start.

**Tech Stack:** Python 3.10, FastAPI, sounddevice/PortAudio, faster-whisper (via existing `_get_transcriber`), pytest, vanilla JS in `frontend/index.html`.

**Spec:** `docs/superpowers/specs/2026-12-03-mic-checker-design.md`

## Global Constraints
- Run tests with `"/Users/keananjulian/Documents/CODE/SPEECH RECOG/NEXSpeech/.venv/bin/python" -m pytest -q` from the repo root. Baseline 366 passed; every task ends green.
- Do not commit. The user commits; `frontend/index.html` already holds their uncommitted dashboard work that must be kept.
- No key presses and no DB writes (sessions, events) during a check.
- UI copy in Indonesian, Calm focus styling, inside the existing `#setupCard`.
- `device_name` setting: `""` = system default (not `null`: `PUT /api/settings` drops `None` values, so `""` is the only way back to default).
- Tests inject fakes as session tests do: `app.state.mic_factory`, `app.state.transcriber_factory`, and the fake PortAudio module from Task 1.

## Review Focus
1. Saved mic unplugged between sessions → session starts on the system default and the response names the missing mic (Task 2 test `test_session_falls_back_when_saved_mic_missing`).
2. Pressing "Mulai sesi" while a check is open → the check stops before the session opens its stream; never two streams (Task 3 test `test_session_start_stops_running_check`).
3. Mic fails to open during a check (busy, permission) → an `error` event and the check stops; the API never 500s (Task 3 test `test_check_reports_mic_open_error`).
4. Presenter walks away mid-check → it stops by itself after the timeout and emits `mic_check` `stopped` (Task 3 test `test_check_auto_stops_after_timeout`).
5. Refresh pressed while a check or session holds the mic → 409 with an Indonesian message, list unchanged (Task 1 + Task 3 tests `test_refresh_refused_while_mic_open`).

---

### Task 1: Device listing, refresh, and name resolution

**Files:**
- Modify: `nex/audio.py`
- Test: `tests/test_audio.py` (create)

**Interfaces:**
- Produces:
  - `_sd()` → the `sounddevice` module (single import point so tests can monkeypatch `nex.audio._sd`).
  - `list_devices(refresh: bool = False) -> list[dict]`: `[{"id": int, "name": str, "default": bool}]`, input devices only (unchanged shape). `refresh=True` calls `sd._terminate()` then `sd._initialize()` first so newly plugged devices appear.
  - `resolve_device(name: str) -> tuple[int | None, bool]`: `""` → `(None, False)`; an exact name match → `(id, False)`; not found → `(None, True)`.

- [ ] **Step 1: Write failing tests** in `tests/test_audio.py` with a `FakeSD` class (`query_devices()` returning a list of dicts with `name`/`max_input_channels`, `default.device = [in_idx, out_idx]`, `_terminate`/`_initialize` that swap in a second device list and count calls), monkeypatched via `monkeypatch.setattr("nex.audio._sd", lambda: fake)`:
  - `test_list_devices_inputs_only`: output-only devices are excluded; default flagged on the right one.
  - `test_refresh_rescans`: `list_devices()` doesn't show a newly plugged mic; `list_devices(refresh=True)` does, and `_terminate`/`_initialize` each ran once.
  - `test_resolve_device`: `resolve_device("") == (None, False)`; `resolve_device("Samsung USB C Earphone") == (0, False)`; `resolve_device("Gone Mic") == (None, True)`.
- [ ] **Step 2:** Run `... -m pytest -q tests/test_audio.py` → FAIL (no `_sd`, no `resolve_device`).
- [ ] **Step 3:** Implement `_sd`, `list_devices(refresh)`, `resolve_device` in `nex/audio.py`; make `Mic` use `_sd()` too.
- [ ] **Step 4:** Run the full suite → all pass.

### Task 2: `device_name` setting and session mic resolution

**Files:**
- Modify: `nex/db.py` (DEFAULT_SETTINGS), `nex/app.py` (SettingsIn, `start_session`, `/api/microphones`), `nex/engine.py` (`info()`)
- Test: `tests/test_api.py`

**Interfaces:**
- Consumes: `list_devices(refresh)`, `resolve_device(name)` from Task 1.
- Produces:
  - Setting `device_name: str` (default `""`), replacing `device` in `DEFAULT_SETTINGS`; `SettingsIn.device_name: Optional[str] = Field(None, max_length=200)`; remove `SettingsIn.device`.
  - `start_session` resolves the name and passes `{**settings, "device": idx, "mic_name": shown_name}` to `Engine` (Engine keeps reading `settings.get("device")`). `shown_name` = the device name, or `"Bawaan sistem"` for default/fallback. The 201 response (`eng.info()`) gains `"mic": shown_name` and, when the saved mic was missing, `"mic_missing": saved_name`.
  - `Engine.info()` adds `"mic": settings.get("mic_name")`.
  - `GET /api/microphones?refresh=0|1` → `{"microphones": [{"name", "default"}], "selected": device_name, "selected_missing": bool}`; 409 `"Hentikan cek mikrofon atau sesi sebelum memuat ulang daftar"` when `refresh=1` and a session is running (Task 3 extends this to a running check).

- [ ] **Step 1: Write failing tests** (use the FakeSD from Task 1 via monkeypatch; reset `device_name` to `""` in `finally`):
  - `test_device_name_round_trip`: PUT `{"device_name": "Samsung USB C Earphone"}` then GET `/api/microphones` → `selected` equals it, `selected_missing` False; PUT `{"device_name": ""}` → back to default.
  - `test_session_uses_saved_mic_by_name`: with the saved name present, the `mic_factory` receives that device's index and the start response has `"mic": "Samsung USB C Earphone"`.
  - `test_session_falls_back_when_saved_mic_missing`: saved `"Gone Mic"` → `mic_factory` receives `None`, response `"mic": "Bawaan sistem"`, `"mic_missing": "Gone Mic"`.
  - `test_refresh_refused_while_mic_open` (session part): during a running session `GET /api/microphones?refresh=1` → 409.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement the interfaces above. `FakeMic.__call__(device=None)` in tests already records nothing; extend it to store `self.device = device` for the assertions.
- [ ] **Step 4:** Full suite → pass.

### Task 3: `MicCheck` with level verdict, test phrase, and API

**Files:**
- Create: `nex/miccheck.py`
- Modify: `nex/app.py` (endpoints, `start_session` stops a check, refresh guard, lifespan shutdown stops a check)
- Test: `tests/test_miccheck.py` (create)

**Interfaces:**
- Consumes: `Mic` / `app.state.mic_factory`, `resolve_device`, `_get_transcriber(settings)`, `StreamingRecognizer`, `parse`, `rms`, `NOISE_FLOOR`, `BLOCK_S`.
- Produces:
  - Module constants `CHECK_TIMEOUT_S = 20`, `TEST_TIMEOUT_S = 8`, `CALIB_BLOCKS = 8` (2 s), `WINDOW_BLOCKS = 12` (3 s).
  - `class MicCheck(mic_factory, device, emit, get_transcriber, settings)`: `start()`, `stop()`, `test()`, property `running: bool`. Runs in its own daemon thread.
  - Events: `{"type": "mic_check", "state": "running"|"stopped", "mic": name}`; `{"type": "mic_level", "rms": float, "verdict": "calibrating"|"silent"|"quiet"|"good"}` every block; `{"type": "mic_test", "stage": "loading"|"calibrating"|"listening"|"result", "text": str, "action": str|None, "ok": bool}`; `{"type": "error", "message": str}` on mic failure (then `stopped`).
  - Verdict: first `CALIB_BLOCKS` → `calibrating`, threshold = `max(3 * median, NOISE_FLOOR)` (same formula as `StreamingRecognizer`); then peak of the last `WINDOW_BLOCKS` levels: `< threshold` → `silent`, `< 2 * threshold` → `quiet`, else `good`.
  - Test phrase: emits `loading` while `get_transcriber(settings)` runs (off the audio thread), then a `StreamingRecognizer(transcriber, chunk_s, silence_s, threshold=<check threshold>)` (`calibrating` first if the check isn't calibrated yet), `listening`, and on the first final: `parse(text, profile, disabled_shortcuts, wake_word=...)` from settings → `result` with `action` as `"next"`, `"prev"`, `"goto:4"`, `"undo"`, `"shortcut:blackout"`, etc., `ok = action is not None`. No final within `TEST_TIMEOUT_S` → `result` with `text ""`, `ok False`. Never calls `keys` or the DB.
  - Auto-stop when no `start`/`test` activity for `CHECK_TIMEOUT_S`.
  - Endpoints: `POST /api/mic/check` body `{"device_name": str}` (409 `"Sesi sedang berjalan"` during a session; 404 `"Mikrofon tidak ditemukan"` for an unknown name; restarts if one is running); `POST /api/mic/check/test` (409 when no check is running or a test is already in progress); `POST /api/mic/check/stop` (always 200, idempotent, accepts an empty body so `navigator.sendBeacon` works). `app.state.mic_check` holds the current one. `start_session` calls `stop()` and joins before creating the Engine. The refresh guard from Task 2 also refuses while a check runs.

- [ ] **Step 1: Write failing tests** in `tests/test_miccheck.py`, reusing `FakeMic`, `utterances`, `loud`, `quiet`, `wait_for`, `SequenceTranscriber` patterns from `tests/test_api.py` / `tests/test_recognizer.py` and capturing emitted events (monkeypatch `nex.app.emit` or pass a list-appending `emit` when unit-testing `MicCheck` directly):
  - `test_level_verdicts`: quiet(8) then loud blocks → `calibrating` ×8, then `good`; a long run of quiet after → `silent`.
  - `test_test_phrase_recognizes_command`: transcriber says `"lanjut"` → a `mic_test` `result` with `action == "next"`, `ok is True`; `keys.send` was never called (monkeypatch it to fail) and no session rows exist.
  - `test_test_phrase_respects_wake_word`: with `wake_word` True and transcriber `"lanjut"` → `ok is False`; `"nex lanjut"` → `ok is True`.
  - `test_test_phrase_times_out` (monkeypatch `TEST_TIMEOUT_S` small, only quiet blocks) → `result` with `text == ""`, `ok is False`.
  - `test_check_auto_stops_after_timeout` (monkeypatch `CHECK_TIMEOUT_S` small) → `mic_check` `stopped` event and `running` False.
  - `test_check_reports_mic_open_error`: `mic_factory` raises `RuntimeError("device busy")` → `error` event containing it, then `stopped`; `POST /api/mic/check` still returns a non-500 response.
  - `test_session_start_stops_running_check`: start a check, start a session → check `running` False before the engine's mic opens (track open streams in the fake; max concurrently open == 1).
  - `test_check_refused_during_session` → 409; `test_test_without_check` → 409; `test_unknown_mic_404` → 404; `test_refresh_refused_while_mic_open` (check part) → 409.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement `nex/miccheck.py` and the endpoints.
- [ ] **Step 4:** Full suite → pass. Add the mic checker endpoints to the README's API table and a line in "Step 4: Find your microphone".

### Task 4: Mic checker UI in the "Sesi baru" card

**Files:**
- Modify: `frontend/index.html`

**Interfaces:**
- Consumes: `GET /api/microphones`, `PUT /api/settings {device_name}`, `POST /api/mic/check`, `/test`, `/stop`, and the `mic_check` / `mic_level` / `mic_test` / `error` events; the session start response's `mic` / `mic_missing`.
- Produces (ids): `#micSelect` (first option value `""` "Bawaan sistem", then each mic; the OS default labelled "(bawaan sistem)"), `#micRefresh` (↻), `#micCheckBtn` ("Cek mikrofon" / "Stop"), `#micMeter` (level bar), `#micVerdict`, `#micTestBtn` ("Tes"), `#micTestResult`.

- [ ] **Step 1:** Markup in `#setupCard` under the title/slides row, styled like the existing fields; level bar and verdict follow the Calm focus look (orange when `good`, amber `quiet`, grey `silent`/`calibrating`).
- [ ] **Step 2:** Behaviour: load the list on page load (no mic opened); changing `#micSelect` saves `device_name` and starts a check; `#micCheckBtn` toggles; `#micTestBtn` enabled only while a check runs. Copy: verdicts "Mengukur kebisingan…", "Coba bicara", "Terlalu pelan, dekatkan mikrofon", "Bagus"; test stages "Memuat model…", "Diam sebentar…", "Ucapkan \"lanjut\"" (or "\"NEX lanjut\"" when the wake word is on), result `"<text>" → <label> ✓` using the existing `ACTIONS` labels, or "Tidak dikenali sebagai perintah", or "Tidak ada suara terdengar". `#micSelect` shows "(tidak terhubung)" next to a saved mic that is missing.
- [ ] **Step 3:** `pagehide` and `visibilitychange` (hidden) → `navigator.sendBeacon("/api/mic/check/stop")`. Starting a session needs nothing extra (the server stops the check), but the UI resets the checker on `mic_check` `stopped`. On session start, if the response has `mic_missing`, show the existing `#notice` "Mikrofon \"<name>\" tidak terhubung, memakai bawaan sistem."; the hero session line appends the `mic` name.
- [ ] **Step 4:** Verify in the built-in browser with a dry-run server (`NEX_DRY_RUN=1`, `NEX_DB` in the scratchpad, never `data/nex.db`): list renders, ↻ works, check shows a moving level and verdicts, Tes returns a result, the mic indicator turns off after Stop / timeout / leaving the page, and the 375 px layout holds. Real mic use is fine here: the check never presses keys. Full suite → pass.
