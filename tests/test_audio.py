import pytest

from nex import audio


def dev(name, inputs=1, hostapi=0):
    return {"name": name, "max_input_channels": inputs, "hostapi": hostapi}


class _Default:
    def __init__(self, device, hostapi):
        self.device, self.hostapi = device, hostapi


class FakeSD:
    """Stand-in for sounddevice that caches like PortAudio does.

    `hardware` is what is plugged in now (plug/unplug/set_default change it); query_devices() and
    `default` show the snapshot taken at the last _initialize(), so changes only become visible
    after a re-scan. `busy` (optional callable) says a stream is open: re-scanning then fails the
    test, because re-initialising PortAudio would close that stream under its owner.
    """

    def __init__(self, devices=None, default_input=2, hostapi=0):
        self.hardware = list(devices) if devices is not None else [
            dev("Samsung USB C Earphone"), dev("Speakers", 0), dev("MacBook Microphone")]
        self.hw_default = self.hardware[default_input]["name"] if default_input is not None else None
        self.hw_hostapi = hostapi
        self.terminated = self.initialized = 0
        self.busy = None
        self._snapshot()

    def _snapshot(self):
        self.devices = [dict(d) for d in self.hardware]
        names = [d["name"] for d in self.devices]
        self.default = _Default([names.index(self.hw_default) if self.hw_default in names else -1, 1],
                                self.hw_hostapi)

    # what the OS sees right now
    def plug(self, device):
        self.hardware.append(device)

    def unplug(self, name):
        self.hardware = [d for d in self.hardware if d["name"] != name]

    def set_default(self, name):
        self.hw_default = name

    # sounddevice API
    def query_devices(self):
        return self.devices

    def _terminate(self):
        assert not (self.busy and self.busy()), "PortAudio re-initialised while a mic stream is open"
        self.terminated += 1

    def _initialize(self):
        self.initialized += 1
        self._snapshot()


def _patch(monkeypatch, *a, **kw):
    fake = FakeSD(*a, **kw)
    monkeypatch.setattr("nex.audio._sd", lambda: fake)
    return fake


def test_list_devices_inputs_only(monkeypatch):
    _patch(monkeypatch)
    assert audio.list_devices() == [
        {"id": 0, "name": "Samsung USB C Earphone", "default": False},
        {"id": 2, "name": "MacBook Microphone", "default": True},
    ]


def test_list_is_cached_until_refresh(monkeypatch):
    fake = _patch(monkeypatch)
    fake.plug(dev("New Mic"))
    fake.unplug("Samsung USB C Earphone")
    assert [d["name"] for d in audio.list_devices()] == ["Samsung USB C Earphone", "MacBook Microphone"]
    assert fake.terminated == 0
    assert audio.list_devices(refresh=True) == [
        {"id": 1, "name": "MacBook Microphone", "default": True},  # indexes shift after a re-scan
        {"id": 2, "name": "New Mic", "default": False},
    ]
    assert (fake.terminated, fake.initialized) == (1, 1)


def test_rescan_recovers_after_a_failed_reinit(monkeypatch):
    """A re-init that failed leaves PortAudio terminated; the next re-scan must still initialise it."""
    fake = _patch(monkeypatch)

    def not_initialized():
        raise OSError("PortAudio not initialized")

    fake._terminate = not_initialized
    fake.plug(dev("New Mic"))
    audio.rescan()
    assert fake.initialized == 1 and "New Mic" in [d["name"] for d in audio.list_devices()]


def test_only_the_default_host_api_is_listed(monkeypatch):
    # Windows: every mic once per host API, with different names (MME truncates to 31 chars)
    _patch(monkeypatch, [dev("Microsoft Sound Mapper - Input", hostapi=0),
                         dev("Microphone (Samsung USB C Earph", hostapi=0),
                         dev("Microphone (Realtek(R) Audio)", hostapi=0),
                         dev("Speakers (Realtek(R) Audio)", 0, hostapi=0),
                         dev("Primary Sound Capture Driver", hostapi=1),
                         dev("Microphone (Samsung USB C Earphone)", hostapi=1),
                         dev("Microphone (Samsung USB C Earphone)", hostapi=2),
                         dev("Microphone (Realtek HD Audio Mic input)", hostapi=3)],
           default_input=2, hostapi=0)
    assert audio.list_devices() == [
        {"id": 1, "name": "Microphone (Samsung USB C Earph", "default": False},
        {"id": 2, "name": "Microphone (Realtek(R) Audio)", "default": True},
    ]
    assert audio.resolve_device("Microphone (Samsung USB C Earph") == (1, False)
    assert audio.resolve_device("Microphone (Samsung USB C Earphone)") == (None, True)  # WASAPI name
    assert audio.resolve_device("Microsoft Sound Mapper - Input") == (None, True)  # = "Bawaan sistem"


@pytest.mark.parametrize("name", ["Microsoft Sound Mapper - Input", "Primary Sound Capture Driver"])
def test_windows_mapper_entries_are_hidden(monkeypatch, name):
    _patch(monkeypatch, [dev(name), dev("Mic A")], default_input=0)
    assert audio.list_devices() == [{"id": 1, "name": "Mic A", "default": False}]


def test_resolve_device(monkeypatch):
    _patch(monkeypatch)
    assert audio.resolve_device("") == (None, False)
    assert audio.resolve_device("Samsung USB C Earphone") == (0, False)
    assert audio.resolve_device("Gone Mic") == (None, True)
    assert audio.resolve_device("Speakers") == (None, True)
