"""Tests for FujiCamera robustness and DeviceBusy handling."""
import subprocess
import types

import pytest
import usb.core

from fujiptp import fuji
from fujiptp.fuji import (CameraError, FujiCamera, OP_TerminateOpenCapture,
                          RC_DeviceBusy, release_from_gvfs)
from fujiptp.ptp import OP_SetDevicePropValue, PTPError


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


def test_set_retries_device_busy_after_pausing_liveview(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)

    class SetPTP:
        def __init__(self):
            self.ops, self.set_calls, self.value = [], 0, None

        def transaction(self, op, params=()):
            self.ops.append(op)
            return [], b""

        def set_prop(self, code, dtype, value):
            self.set_calls += 1
            if self.set_calls <= 2:
                raise PTPError(OP_SetDevicePropValue, RC_DeviceBusy)
            self.value = value

        def get_prop(self, code, dtype):
            return self.value

    cam, fake = FujiCamera(), SetPTP()
    cam.ptp, cam.liveview = fake, True

    assert cam.set("iso", 800) == 800
    assert cam.liveview is False
    assert OP_TerminateOpenCapture in fake.ops
    assert fake.set_calls == 3


def test_release_from_gvfs_unmount_timeout_does_not_escape_connect(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["gio", "mount", "-l"]:
            return types.SimpleNamespace(stdout="Mount(0): X-T3 -> gphoto2://FUJIFILM_X-T3/\n")
        if cmd[:3] == ["gio", "mount", "-u"]:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 10))
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(fuji.subprocess, "run", fake_run)
    assert release_from_gvfs() is False

    cam, attempts = FujiCamera(), 0

    def fake_open():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise usb.core.USBError("resource busy", errno=16)
        cam.ptp = object()

    monkeypatch.setattr(cam, "_open", fake_open)
    cam.connect()
    assert cam.connected is True and attempts == 2


def test_disconnect_drops_ptp_when_terminate_raises_usb_error():
    class FailingTerminatePTP:
        closed = False

        def transaction(self, op, params=()):
            raise usb.core.USBError("device disconnected")

        def close(self):
            self.closed = True

    cam, fake = FujiCamera(), FailingTerminatePTP()
    cam.ptp, cam.liveview = fake, True
    cam.disconnect()
    assert fake.closed is True and cam.ptp is None and cam.liveview is False


def test_connect_retries_after_usb_reset_slow_reenumeration(monkeypatch):
    sleeps = []
    monkeypatch.setattr(fuji.time, "sleep", sleeps.append)

    class FakeUSBDevice:
        reset_calls = 0

        def reset(self):
            self.reset_calls += 1

    fake_dev = FakeUSBDevice()
    monkeypatch.setattr(fuji.usb.core, "find", lambda **kwargs: fake_dev)
    cam, attempts = FujiCamera(), 0

    def fake_open():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise usb.core.USBError("I/O error", errno=5)
        if attempts == 2:
            raise RuntimeError("no PTP camera found on USB")
        cam.ptp = object()

    monkeypatch.setattr(cam, "_open", fake_open)
    cam.connect()
    assert cam.connected is True and fake_dev.reset_calls == 1
    assert attempts == 3 and sleeps == [1.5, 1.5]


def test_connect_fails_fast_when_not_plugged_in(monkeypatch):
    sleeps = []
    monkeypatch.setattr(fuji.time, "sleep", sleeps.append)
    cam, attempts = FujiCamera(), 0

    def fake_open():
        nonlocal attempts
        attempts += 1
        raise RuntimeError("no PTP camera found on USB")

    monkeypatch.setattr(cam, "_open", fake_open)
    with pytest.raises(CameraError, match="no PTP camera found on USB"):
        cam.connect()
    assert attempts == 1 and sleeps == []
