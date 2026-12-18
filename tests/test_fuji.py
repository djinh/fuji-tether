"""Tests for FujiCamera.start_liveview() DeviceBusy handling."""
import pytest

from fujiptp import fuji
from fujiptp.fuji import CameraError, FujiCamera, RC_DeviceBusy
from fujiptp.ptp import PTPError


class FakePTP:
    def __init__(self, busy_count, handles=()):
        self.busy_count = busy_count
        self.handles = list(handles)
        self.calls = 0

    def transaction(self, op, params=()):
        self.calls += 1
        if self.calls <= self.busy_count:
            raise PTPError(op, RC_DeviceBusy)
        return [], b""

    def object_handles(self, sid=0xFFFFFFFF, fmt=0, parent=0):
        return list(self.handles)


def test_start_liveview_stays_busy_raises(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)
    cam = FujiCamera()
    fake = FakePTP(busy_count=100, handles=[])
    cam.ptp = fake

    with pytest.raises(CameraError, match="live view did not start: camera stayed busy"):
        cam.start_liveview()

    assert cam.liveview is False
    assert fake.calls == 10


def test_start_liveview_busy_then_success(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)
    cam = FujiCamera()
    fake = FakePTP(busy_count=3, handles=[])
    cam.ptp = fake

    cam.start_liveview()

    assert cam.liveview is True
    assert fake.calls == 4


def test_start_liveview_busy_with_live_handles(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)
    cam = FujiCamera()
    fake = FakePTP(busy_count=100, handles=[1])
    cam.ptp = fake

    cam.start_liveview()

    assert cam.liveview is True
    assert fake.calls == 1
