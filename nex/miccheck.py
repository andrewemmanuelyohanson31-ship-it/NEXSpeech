"""Mic checker: open the mic NEX will use, show a live level verdict, and test one spoken phrase.

Uses the same capture (Mic), threshold formula, recognizer, and parser as a session, but never
presses keys or writes to the DB. One check per POST, auto-stopped after CHECK_TIMEOUT_S idle.
"""
import queue
import threading
import time
from collections import deque

import numpy as np

from .asr import BLOCK_S, NOISE_FLOOR, StreamingRecognizer, rms
from .audio import open_error
from .commands import parse

CHECK_TIMEOUT_S = 20  # stop when nobody started or tested for this long
TEST_TIMEOUT_S = 8  # a test phrase must end (final text) within this long after "listening"
CALIB_BLOCKS = int(2 / BLOCK_S)  # 8 blocks = 2 s of room noise, like StreamingRecognizer
WINDOW_BLOCKS = int(3 / BLOCK_S)  # 12 blocks = 3 s: verdict uses the loudest of these
OPEN_WAIT_S = 2.0  # start() waits this long for the mic to open (or fail) before returning


def action_str(action):
    """("next", None) -> "next", ("goto", 4) -> "goto:4", ("shortcut", "blackout") -> "shortcut:blackout"."""
    if action is None:
        return None
    kind, arg = action
    return kind if arg is None else f"{kind}:{arg}"


class MicCheck:
    def __init__(self, mic_factory, device, emit, get_transcriber, settings):
        self.mic_factory, self.device, self.emit = mic_factory, device, emit
        self.get_transcriber = get_transcriber
        self.settings = dict(settings)  # snapshot: a check lasts <= CHECK_TIMEOUT_S and restarts per POST
        self.mic_name = settings.get("mic_name")
        self.threshold = None
        self.error = None
        self._calib = []
        self._window = deque(maxlen=WINDOW_BLOCKS)
        # exact digital silence all through calibration: the OS gives NEX no mic access (macOS
        # privacy, Windows "let desktop apps access your microphone"), not a quiet room
        self._no_signal = False
        self._heard = False  # the test phrase's audio crossed the speech threshold
        # test phrase: None | "loading" | "ready" | "calibrating" | "listening"
        self._test = None
        self._transcriber = self._rec = self._deadline = None
        self._last_activity = time.monotonic()
        self._alive = False
        self._stop = threading.Event()
        self._opened = threading.Event()  # set once the mic is open or failed to open
        self._lock = threading.Lock()  # test state: API thread, loader thread, audio thread
        self.thread = threading.Thread(target=self._run, daemon=True)
        self._loader = None

    @property
    def running(self):
        return self._alive and not self._stop.is_set()

    def start(self):
        self._alive = True
        self._last_activity = time.monotonic()
        self.thread.start()
        self._opened.wait(OPEN_WAIT_S)  # so the caller can report "running" or the open error

    def stop(self):
        """Stop and wait for the audio (and model-loading) threads. Safe to call more than once."""
        self._stop.set()
        with self._lock:  # test() starts the loader under this lock: it is either seen here or refused
            loader = self._loader
        me = threading.current_thread()
        for t in (self.thread, loader):
            if t is not None and t.is_alive() and t is not me:
                t.join(timeout=5)

    def test(self):
        """Start a one-phrase test. False if the check isn't running or a test is in progress."""
        with self._lock:
            if not self.running or self._test is not None:
                return False
            self._test = "loading"
            self._last_activity = time.monotonic()
            self._emit_test("loading")  # before the loader can emit its (error) result
            self._loader = threading.Thread(target=self._load, daemon=True)
            self._loader.start()
        return True

    # --- audio thread -------------------------------------------------------------
    def _run(self):
        try:
            factory = self.mic_factory
            if factory is None:
                from .audio import Mic

                factory = Mic
            with factory(self.device) as mic:
                self._opened.set()
                self.emit({"type": "mic_check", "state": "running", "mic": self.mic_name})
                while not self._stop.is_set() and not self._idle():
                    try:
                        block = mic.read(timeout=0.5)
                    except queue.Empty:
                        block = None
                    if block is not None:
                        self._level(block)
                    self._step_test(block)
        except Exception as e:  # mic busy, unplugged, permission denied
            # a mic that won't open was most likely unplugged since the last scan (raw error kept)
            self.error = str(e) if self._opened.is_set() else open_error(e)
            self.emit({"type": "error", "message": self.error})
        finally:
            with self._lock:
                self._alive = False
                self._test = None
                self._transcriber = self._rec = None
            self._opened.set()
            self.emit({"type": "mic_check", "state": "stopped", "mic": self.mic_name})

    def _idle(self):
        with self._lock:  # a test in progress (even a slow first model load) counts as activity
            return self._test is None and time.monotonic() - self._last_activity > CHECK_TIMEOUT_S

    def _level(self, block):
        level = rms(block)
        if self.threshold is None:  # learn the room's noise first, same formula as StreamingRecognizer
            self._calib.append(level)
            if len(self._calib) >= CALIB_BLOCKS:
                self.threshold = max(3 * float(np.median(self._calib)), NOISE_FLOOR)
                self._no_signal = all(x == 0.0 for x in self._calib)
            verdict = "calibrating"
        elif self._no_signal and level == 0.0:
            verdict = "no_signal"
        else:
            self._no_signal = False  # real audio arrived: from now on zeros are just a pause
            self._window.append(level)
            peak = max(self._window)
            verdict = ("silent" if peak < self.threshold
                       else "quiet" if peak < 2 * self.threshold else "good")
        self.emit({"type": "mic_level", "rms": level, "verdict": verdict})

    def _step_test(self, block):
        """Advance the test phrase by one block (None = no audio this round, only check the deadline)."""
        with self._lock:
            stage = self._test
        if stage in (None, "loading"):
            return
        if stage in ("ready", "calibrating"):
            if self.threshold is None:
                if stage == "ready":
                    with self._lock:
                        self._test = "calibrating"
                    self._emit_test("calibrating")
                return
            s = self.settings
            self._rec = StreamingRecognizer(self._transcriber, chunk_s=s.get("chunk_s", 1.0),
                                            silence_s=s.get("silence_s", 0.6), threshold=self.threshold)
            self._deadline = time.monotonic() + TEST_TIMEOUT_S
            with self._lock:
                self._test = "listening"
            self._emit_test("listening")
            return
        # listening
        if block is not None:
            if rms(block) > self.threshold:
                self._heard = True
            for ev in self._rec.feed(block):
                if ev["type"] == "final":
                    self._result(ev["text"])
                    return
        now = time.monotonic()
        if now > self._deadline:
            # still inside an utterance: let it end, up to the longest one the recognizer allows
            if self._rec.buf and now <= self._deadline + self._rec.max_utt_s:
                return
            finals = [ev["text"] for ev in self._rec.flush() if ev["type"] == "final"]
            self._result(finals[0] if finals else "")

    def _result(self, text):
        s = self.settings
        action = (parse(text, s.get("profile", "powerpoint"), s.get("disabled_shortcuts", ()),
                        wake_word=bool(s.get("wake_word", False))) if text else None)
        # nothing understood: no mic access, sound without words, or no sound at all
        reason = (None if text else "no_signal" if self._no_signal
                  else "unrecognized" if self._heard else "silence")
        self._end_test()
        self._emit_test("result", text, action_str(action), action is not None, reason=reason)

    # --- loader thread ------------------------------------------------------------
    def _load(self):
        try:
            transcriber = self.get_transcriber(self.settings)  # slow the first time: off the audio thread
        except Exception as e:  # e.g. model download failed: end the test, keep the level check
            with self._lock:
                current = self._test == "loading"
            if current:
                self._end_test()
                self._emit_test("result", error=str(e))
            return
        with self._lock:
            if self._test == "loading":  # not stopped meanwhile
                self._transcriber = transcriber
                self._test = "ready"

    # --- helpers --------------------------------------------------------------------
    def _end_test(self):
        """Clear the test before emitting its result, so the page can start the next one at once."""
        with self._lock:
            self._test = None
            self._transcriber = self._rec = self._deadline = None
            self._heard = False
            self._last_activity = time.monotonic()

    def _emit_test(self, stage, text="", action=None, ok=False, error=None, reason=None):
        ev = {"type": "mic_test", "stage": stage, "text": text, "action": action, "ok": ok}
        if error:
            ev["error"] = error
        if reason:  # only on an empty result: "silence" | "unrecognized" | "no_signal"
            ev["reason"] = reason
        self.emit(ev)
