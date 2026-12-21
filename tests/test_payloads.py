"""Malformed payloads (#22), read_event()/recover() bounds (#23), string
setting checks (#24), and Reader/pack_value round trips (#25)."""
import struct
import threading

import pytest
import usb.core

from fujiptp import fuji
from fujiptp.fuji import CameraError, FujiCamera, SettingValueError
from fujiptp.ptp import (EVENT, TYPE_STR, PTPDevice, PTPError, PTPFramingError,
                         PTPPayloadError, Reader, pack_value)


# --- Reader ------------------------------------------------------------------

@pytest.mark.parametrize("buf, call", [
    (b"", lambda r: r.take("H")),
    (b"\x01", lambda r: r.take("H")),
    (b"\x05a\x00b\x00", lambda r: r.string()),       # 5 chars announced, 2 present
    (b"\x02a\x00b", lambda r: r.string()),            # odd byte count
    (b"\xff\xff\xff\xff\x01\x00", lambda r: r.array("H")),
    (b"\x00\x00", lambda r: r.value(0x9999)),
])
def test_reader_raises_payload_error(buf, call):
    with pytest.raises(PTPPayloadError):
        call(Reader(buf))


def test_reader_replaces_invalid_utf16():
    # an unpaired surrogate from the camera does not raise
    assert Reader(b"\x02\x00\xd8\x00\x00").string() == "\ufffd"


@pytest.mark.parametrize("dtype, value", [
    (TYPE_STR, ""), (TYPE_STR, "L 3:2"), (TYPE_STR, "Ä€✓"),
    (1, -5), (2, 250), (3, -30000), (4, 65535), (5, -100000), (6, 0xFFFFFFFF),
    (7, -(1 << 40)), (8, 1 << 60),
])
def test_pack_value_reader_round_trip(dtype, value):
    r = Reader(pack_value(dtype, value))
    assert r.value(dtype) == value
    assert r.off == len(r.buf)


def test_reader_array_and_scalar_mix():
    buf = struct.pack("<HI3H", 7, 3, 10, 20, 30)
    r = Reader(buf)
    assert r.take("H") == 7
    assert r.value(0x4004) == [10, 20, 30]


# --- FujiCamera turns payload errors into camera errors -----------------------

class PayloadPTP:
    def __init__(self, bad_codes=()):
        self.bad_codes = set(bad_codes)
        self.closed = False

    def prop_desc(self, code):
        if code in self.bad_codes:
            raise PTPPayloadError("short PTP payload")
        return {"code": code, "type": 4, "writable": True, "default": 1, "current": 1,
                "enum": [1]}

    def get_prop(self, code, dtype):
        raise PTPPayloadError("short PTP payload")

    def close(self):
        self.closed = True


def test_settings_skips_a_property_it_cannot_read():
    cam, ptp = FujiCamera(), PayloadPTP(bad_codes={0x5007})
    cam.ptp = ptp
    names = [s["name"] for s in cam.settings()]
    assert "aperture" not in names and "film_sim" in names


def test_payload_error_becomes_camera_error_and_keeps_session():
    cam, ptp = FujiCamera(), PayloadPTP()
    cam.ptp = ptp
    with pytest.raises(CameraError, match="unexpected reply from camera"):
        cam.is_bulb()
    assert cam.ptp is ptp and not ptp.closed  # stream is still in step


def test_connect_retries_a_malformed_device_info(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)
    attempts = []

    def bad_open(self):
        attempts.append(1)
        self.ptp = PayloadPTP()
        raise PTPPayloadError("short PTP payload")
    monkeypatch.setattr(FujiCamera, "_open", bad_open)
    cam = FujiCamera()
    with pytest.raises(CameraError, match="could not connect"):
        cam.connect()
    assert len(attempts) == 3
    assert cam.ptp is None


# --- read_event() and recover() (#23) ----------------------------------------

class Endpoint:
    def __init__(self, reads):
        self.reads = list(reads)
        self.calls = 0

    def read(self, size, timeout):
        self.calls += 1
        r = self.reads.pop(0) if self.reads else b""
        if isinstance(r, Exception):
            raise r
        return r


def _ptp(ep_in=None, ep_int=None):
    ptp = object.__new__(PTPDevice)
    ptp.ep_in, ptp.ep_int, ptp.lock, ptp.session = ep_in, ep_int, threading.RLock(), True
    return ptp


@pytest.mark.parametrize("buf", [b"", b"\x0c\x00\x00", struct.pack("<IHHI", 4, EVENT, 0x4002, 1)])
def test_read_event_rejects_short_or_invalid(buf):
    with pytest.raises(PTPFramingError):
        _ptp(ep_int=Endpoint([buf])).read_event()


def test_read_event_parses_params():
    buf = struct.pack("<IHHIII", 20, EVENT, 0x4002, 1, 0x10000001, 42)
    assert _ptp(ep_int=Endpoint([buf])).read_event() == (0x4002, [0x10000001, 42])


def test_recover_stops_on_usb_error():
    ep = Endpoint([b"stale", usb.core.USBError("timeout")])
    ptp = _ptp(ep_in=ep)
    ptp.recover()
    assert ep.calls == 2 and ptp.session is False


def test_recover_is_bounded_when_reads_never_fail():
    ep = Endpoint([])  # returns empty reads forever
    _ptp(ep_in=ep).recover()
    assert ep.calls == PTPDevice.RECOVER_READS


# --- string settings (#24) ---------------------------------------------------

@pytest.mark.parametrize("value", ["\ud800", "L\udc00", "L\x003:2"])
def test_set_rejects_unencodable_or_nul_string(monkeypatch, value):
    cam = FujiCamera()
    monkeypatch.setattr(cam, "_call", lambda fn: pytest.fail("camera touched"))
    with pytest.raises(SettingValueError, match="Image size"):
        cam.set("image_size", value)


def test_set_accepts_valid_string(monkeypatch):
    cam = FujiCamera()
    seen = []
    monkeypatch.setattr(cam, "_call", lambda fn: seen.append(fn) or "ok")
    assert cam.set("image_size", "L 3:2") == "ok"
    assert seen
