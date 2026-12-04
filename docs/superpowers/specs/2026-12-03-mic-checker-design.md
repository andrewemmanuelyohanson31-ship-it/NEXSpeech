# Mic checker: design

Date: 2026-12-03 · Size: small project (backend + `frontend/index.html` + tests) · Status: awaiting approval

## Intent
NEX will ship as a PC installer that lecturers run on a classroom PC or their own laptop. Rooms differ: the class PC may have a room mic, a USB mic, a webcam mic, or the presenter brings a laptop. Before a talk, the presenter must be able to see which inputs exist, pick the right one, and be sure NEX hears them well enough to act on commands, without starting a session.

## Decisions made with the user
- The end product is a **PC installer** (Windows, and macOS), not an Android APK. Packaging it is a separate, later project.
- The check is **live level + a test phrase**: a level bar that moves as you speak, and a "Tes" button where you say a command and see what NEX heard and whether it would act on it.
- **Approach:** NEX opens the mic itself with the same capture code (`nex/audio.py` `Mic`) a session uses. Rejected: the browser's own mic access (its device list and names differ from what NEX records from, so the check could pass on a different mic), and a throwaway real session (presses keys, logs a fake session, slow).

## Goals
- A "Mikrofon" dropdown in the "Sesi baru" card listing every input by name, with the system default marked, and a ↻ button that re-reads the list.
- The choice is remembered **by name**, survives restarts, and is used by the next session.
- A level bar and a plain verdict while the check runs ("Bagus", "Terlalu pelan", "Tidak ada suara").
- "Tes": NEX listens for one phrase and shows e.g. `"lanjut" → Berikutnya ✓`, or what it heard and why it wouldn't act.
- No keys pressed, no session or events stored, during any check.

## Non-goals
- Switching mic during a session (stop and start again).
- Output/speaker checks, noise suppression, gain control.
- The installer itself.

## Anti-goals
- The check passing on one mic while the session records from another.
- The mic staying open (OS mic indicator on) after the presenter has moved on.
- A check that can press slide keys.

## Behaviour (my calls, correct any)
- **Listing:** each entry shows the device name; the system default is labelled "(bawaan sistem)". A first entry "Bawaan sistem" means "whatever the OS default is" and is the default choice.
- **Refresh (↻):** re-reads the device list, so a mic plugged in after NEX started appears. PortAudio only re-scans devices when it is re-initialised, so refresh re-initialises it, and only while no mic stream is open (refused with a message during a session or a running check).
- **Saved by name:** a new setting `device_name` (string, `null` = system default) replaces the numeric `device` index, which shifts when devices are plugged in or out. At session start NEX resolves the name to the current index. If the saved mic is not connected, the session uses the system default and the page shows a notice naming the missing mic. An old numeric `device` setting is ignored.
- **When the mic opens:** not on page load (no surprise OS mic prompt). The check starts when the presenter picks a mic or presses "Cek mikrofon", and stops on: starting a session, picking "Stop", 20 s without a test, or the page being hidden/closed. Starting a session always stops a running check first.
- **Level verdict:** while checking, the level bar follows the live RMS. After about 2 s of quiet to learn the room's noise (the same calibration the recognizer does), the verdict compares the speaking level with the recognizer's speech threshold: well above → "Bagus", close to it → "Terlalu pelan, dekatkan mikrofon", nothing above it for a few seconds of speaking → "Tidak ada suara".
- **Test phrase:** "Tes" shows "Diam sebentar…" while calibrating, then "Ucapkan \"lanjut\"" (or "NEX lanjut" when the wake word is on). The first final utterance is parsed with the current app profile and wake-word setting. Result line: the text heard, the action it maps to, and ✓ if it would act; if nothing is heard within ~8 s, "Tidak ada suara terdengar". Needs the speech model loaded: the first test may take a few seconds and says "Memuat model…" meanwhile.
- **In the live view:** once a session runs, the hero's session line includes the mic name ("Latihan presentasi · 12 slide · Samsung USB C Earphone").

## Interfaces (builder may adjust names)
- `GET /api/microphones?refresh=1` → `{microphones: [{name, default}], selected: device_name, selected_missing: bool}`.
- `PUT /api/settings {device_name}` (existing endpoint; 409 during a session, as today).
- `POST /api/mic/check {device_name}` starts level monitoring; websocket events `{"type": "mic_level", "rms", "verdict"}`. 409 while a session runs.
- `POST /api/mic/check/test` starts a one-phrase test on the open check; events `{"type": "mic_test", "stage": "loading"|"calibrating"|"listening"|"result", "text", "action", "ok"}`.
- `POST /api/mic/check/stop`.
- One owner of the microphone at a time: a check and a session never hold a stream together.

## Constraints
- Reuse `Mic`, `StreamingRecognizer`, `parse`, and `_get_transcriber`; tests inject the fake mic/transcriber the same way session tests do (`app.state.mic_factory`, `transcriber_factory`).
- UI in Indonesian, Calm focus styling, inside the existing "Sesi baru" setup card.
- Must work the same on Windows and macOS (device names come from PortAudio on both).

## Left to the builder
Exact verdict thresholds, the auto-stop timer value, wording of hints, the level bar's look, and endpoint/event names.
