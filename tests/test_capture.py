"""Tests for FujiCamera.capture() and _collect() against a fake PTP device."""
import pytest

from fujiptp import fuji
from fujiptp.fuji import (CC_BulbClose, CC_BulbOpen, CC_HalfPress, CC_Release,
                          CameraError, DPC_AFStatus, DPC_CaptureControl, FujiCamera,
                          OP_TerminateOpenCapture, RC_DeviceBusy, SHUTTER_BULB, STILL)
from fujiptp.ptp import OP_InitiateCapture, PTPError


class FakeClock:
    """Stands in for fuji.time: sleep() advances time() instead of waiting."""

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class CapturePTP:
    def __init__(self, clock, shutter=4000, leftovers=(), files=(("DSCF0001.JPG", b"jpg"),),
                 busy_on=(), arrive_after=0.0):
        self.clock = clock
        self.shutter = shutter
        self.still = list(leftovers)
        self.files = list(files)
        self.busy_on = dict(busy_on)  # capture-control value -> times it answers busy
        self.arrive_at = None
        self.arrive_after = arrive_after
        self.log = []
        self.cc = None
        self.deleted = []

    def transaction(self, op, params=()):
        self.log.append(("op", op))
        return [], b""

    def get_prop(self, code, dtype):
        if code == 0x500D:
            return self.shutter
        if code == DPC_AFStatus:
            return 2
        raise AssertionError(hex(code))

    def set_prop(self, code, dtype, value):
        assert code == DPC_CaptureControl
        self.cc = value
        self.log.append(("cc", value))

    def initiate_capture(self, sid=0, fmt=0):
        if self.busy_on.get(self.cc, 0) > 0:
            self.busy_on[self.cc] -= 1
            raise PTPError(OP_InitiateCapture, RC_DeviceBusy)
        self.log.append(("capture", self.cc))
        if self.cc in (CC_Release, CC_BulbClose):
            self.arrive_at = self.clock.now + self.arrive_after

    def object_handles(self, sid=0xFFFFFFFF, fmt=0, parent=0):
        assert sid == STILL
        if self.arrive_at is not None and self.clock.now >= self.arrive_at:
            for i in range(len(self.files)):
                h = 100 + i
                if h not in self.still and h not in self.deleted:
                    self.still.append(h)
        return list(self.still)

    def delete_object(self, h):
        self.still.remove(h)
        self.deleted.append(h)

    def object_info(self, h):
        return {"filename": self.files[h - 100][0]}

    def get_object(self, h):
        return self.files[h - 100][1]


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(fuji, "time", c)
    return c


def _camera(ptp, liveview=False):
    cam = FujiCamera()
    cam.ptp, cam.liveview = ptp, liveview
    return cam


def test_normal_capture_pauses_liveview_clears_leftovers_and_returns_file(clock):
    ptp = CapturePTP(clock, leftovers=[7])
    cam = _camera(ptp, liveview=True)
    assert cam.capture() == [("DSCF0001.JPG", b"jpg")]
    assert ("op", OP_TerminateOpenCapture) in ptp.log
    assert cam.liveview is False
    assert 7 in ptp.deleted
    assert [e for e in ptp.log if e[0] == "capture"] == [
        ("capture", CC_HalfPress), ("capture", CC_Release)]
    assert ptp.still == []  # downloaded files are deleted from the camera


def test_raw_plus_jpeg_waits_for_second_file(clock):
    ptp = CapturePTP(clock, files=(("DSCF0002.RAF", b"raf"), ("DSCF0002.JPG", b"jpg")))
    assert _camera(ptp).capture() == [("DSCF0002.RAF", b"raf"), ("DSCF0002.JPG", b"jpg")]


def test_bulb_opens_sleeps_and_closes(clock):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB)
    assert _camera(ptp).capture(bulb_seconds=30.0) == [("DSCF0001.JPG", b"jpg")]
    caps = [e[1] for e in ptp.log if e[0] == "capture"]
    assert caps == [CC_HalfPress, CC_BulbOpen, CC_BulbClose]
    assert 30.0 in clock.slept


def test_bulb_without_time_is_refused_before_release(clock):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB)
    with pytest.raises(CameraError, match="shutter dial is on B"):
        _camera(ptp).capture()
    assert not [e for e in ptp.log if e[0] == "capture"]


def test_bulb_close_retries_device_busy(clock):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB, busy_on={CC_BulbClose: 3})
    assert _camera(ptp).capture(bulb_seconds=2.0) == [("DSCF0001.JPG", b"jpg")]
    assert ("capture", CC_BulbClose) in ptp.log


def test_bulb_close_runs_even_if_the_exposure_is_interrupted(clock, monkeypatch):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB)

    def interrupted(seconds):
        if seconds == 5.0:
            raise KeyboardInterrupt
    monkeypatch.setattr(clock, "sleep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _camera(ptp).capture(bulb_seconds=5.0)
    assert ("capture", CC_BulbClose) in ptp.log


def test_bulb_close_is_not_sent_if_open_failed(clock):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB, busy_on={CC_BulbOpen: 1})
    with pytest.raises(CameraError, match="refused to release"):
        _camera(ptp).capture(bulb_seconds=5.0)
    assert ("cc", CC_BulbClose) not in ptp.log


def test_normal_shot_ignores_bulb_seconds_for_the_wait(clock):
    ptp = CapturePTP(clock, arrive_after=float("inf"))  # no image ever arrives
    start = clock.now
    with pytest.raises(CameraError, match="no image arrived"):
        _camera(ptp).capture(bulb_seconds=3600.0)
    assert clock.now - start < 120


def test_bulb_shot_waits_for_exposure_plus_margin(clock):
    ptp = CapturePTP(clock, shutter=SHUTTER_BULB, arrive_after=90.0)
    assert _camera(ptp).capture(bulb_seconds=100.0) == [("DSCF0001.JPG", b"jpg")]
