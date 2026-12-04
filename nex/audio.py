"""Microphone capture as a stream of 0.25 s, 16 kHz mono float32 blocks."""
import queue
import threading

from .asr import BLOCK_S, SR


def _sd():
    """The sounddevice module (single import point so tests can patch it)."""
    import sounddevice

    return sounddevice


# Windows' MME lists these besides the real mics; "Bawaan sistem" in the UI already means the same
_HIDDEN = {"Microsoft Sound Mapper - Input", "Primary Sound Capture Driver"}
_lock = threading.RLock()  # a re-scan must not run while another thread reads the device list


def rescan():
    """Re-initialise PortAudio so it re-reads the devices (and the OS default input).

    PortAudio scans only when it initialises: until then an unplugged mic stays listed, a new one
    is missing, indexes may point at other mics, and device None opens the old default.
    Closes any open stream, so callers only do this while no mic is open.
    """
    sd = _sd()
    with _lock:
        try:
            sd._terminate()
        except Exception:  # already terminated (an earlier re-init failed): just initialise again
            pass
        sd._initialize()


def list_devices(refresh=False):
    """Input devices as [{id, name, default}]. refresh=True re-scans PortAudio first.

    Only the default host API's devices: Windows lists each mic once per host API (MME, DirectSound,
    WASAPI, WDM-KS) under different names, and WASAPI/WDM-KS often refuse a 16 kHz stream; the
    default (MME) resamples. macOS has one host API (Core Audio), so nothing is dropped there.
    """
    sd = _sd()
    with _lock:
        if refresh:
            rescan()
        default, hostapi = sd.default.device[0], sd.default.hostapi
        return [{"id": i, "name": d["name"], "default": i == default}
                for i, d in enumerate(sd.query_devices())
                if d["max_input_channels"] > 0 and d["hostapi"] == hostapi and d["name"] not in _HIDDEN]


def resolve_device(name):
    """Map a saved device name to (id, missing): "" -> (None, False); unknown -> (None, True)."""
    if not name:
        return None, False
    for d in list_devices():
        if d["name"] == name:
            return d["id"], False
    return None, True


def open_error(e):
    """The message for a mic that would not open (unplugged since the last scan, busy, no access)."""
    return f"Mikrofon tidak bisa dibuka (dicabut?). Tekan ↻ lalu pilih lagi. ({e})"


class Mic:
    def __init__(self, device=None):
        sd = _sd()
        self.q = queue.Queue()
        self.stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", device=device,
                                     blocksize=int(SR * BLOCK_S), callback=self._cb)

    def _cb(self, indata, frames, t, status):
        self.q.put(indata[:, 0].copy())

    def __enter__(self):
        self.stream.start()
        return self

    def __exit__(self, *exc):
        self.stream.stop()
        self.stream.close()

    def read(self, timeout=0.5):
        return self.q.get(timeout=timeout)
