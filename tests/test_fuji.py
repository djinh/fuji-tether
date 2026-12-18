"""Tests for FujiCamera robustness and DeviceBusy handling."""
import subprocess
import types

import pytest
import usb.core

from fujiptp import fuji
from fujiptp.fuji import (CameraError, FujiCamera, OP_TerminateOpenCapture,
                          RC_DeviceBusy, SettingValueError, _shutter,
                          release_from_gvfs)
from fujiptp.ptp import (OP_GetDevicePropDesc, OP_GetObject,
                         OP_SetDevicePropValue, PTPError, PTPFramingError)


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


def test_call_drops_connection_on_ptp_framing_error():
    class ClosingPTP:
        closed = False

        def close(self):
            self.closed = True

    cam, fake = FujiCamera(), ClosingPTP()
    cam.ptp, cam.liveview = fake, True

    def fail(ptp):
        raise PTPFramingError("short PTP container header (4 bytes)")

    with pytest.raises(CameraError, match="USB error: short PTP container header") as exc:
        cam._call(fail)

    assert isinstance(exc.value.__cause__, PTPFramingError)
    assert fake.closed is True
    assert cam.ptp is None
    assert cam.liveview is False


def test_liveview_frame_does_not_swallow_ptp_framing_error(monkeypatch):
    monkeypatch.setattr(fuji.time, "sleep", lambda _: None)

    class LiveViewPTP:
        def __init__(self):
            self.get_calls = 0
            self.closed = False

        def object_handles(self, sid=0xFFFFFFFF, fmt=0, parent=0):
            return [1]

        def get_object(self, handle):
            self.get_calls += 1
            if self.get_calls == 1:
                raise PTPError(OP_GetObject, 0x200F)  # swallowed by grab()
            raise PTPFramingError("truncated PTP container: got 100 of 1000 bytes")

        def delete_object(self, handle):
            raise AssertionError("delete_object should not be called")

        def close(self):
            self.closed = True

    cam, fake = FujiCamera(), LiveViewPTP()
    cam.ptp, cam.liveview = fake, True

    with pytest.raises(CameraError, match="USB error: truncated PTP container") as exc:
        cam.liveview_frame(timeout=2.0)

    assert isinstance(exc.value.__cause__, PTPFramingError)
    assert fake.get_calls == 2
    assert fake.closed is True
    assert cam.ptp is None
    assert cam.liveview is False


def test_settings_does_not_swallow_ptp_framing_error():
    class SettingsPTP:
        def __init__(self):
            self.calls = 0
            self.closed = False

        def prop_desc(self, code):
            self.calls += 1
            if self.calls == 1:
                raise PTPError(OP_GetDevicePropDesc, 0x200A)  # skipped by settings()
            raise PTPFramingError("invalid PTP container length (4)")

        def close(self):
            self.closed = True

    cam, fake = FujiCamera(), SettingsPTP()
    cam.ptp = fake

    with pytest.raises(CameraError, match="USB error: invalid PTP container length") as exc:
        cam.settings()

    assert isinstance(exc.value.__cause__, PTPFramingError)
    assert fake.calls == 2
    assert fake.closed is True
    assert cam.ptp is None


@pytest.mark.parametrize("name,value,label", [
    ("aperture", True, "Aperture"),
    ("aperture", 1.5, "Aperture"),
    ("aperture", -1, "Aperture"),
    ("aperture", 0x10000, "Aperture"),
    ("exposure_comp", 0x8000, "Exp. comp."),
    ("shutter", -1, "Shutter"),
    ("iso", 0x80000000, "ISO"),
    ("image_size", 123, "Image size"),
    ("image_size", "x" * 65, "Image size"),
])
def test_set_rejects_invalid_value_before_calling_camera(monkeypatch, name, value, label):
    cam = FujiCamera()
    monkeypatch.setattr(cam, "_call", lambda fn: pytest.fail("_call should not be invoked"))

    with pytest.raises(SettingValueError, match=label):
        cam.set(name, value)


def test_set_passes_valid_int_to_call(monkeypatch):
    cam = FujiCamera()
    seen = []

    class FakeSetPTP:
        def set_prop(self, code, dtype, value):
            seen.append((code, dtype, value))

        def get_prop(self, code, dtype):
            return seen[-1][2]

    monkeypatch.setattr(cam, "_call", lambda fn: fn(FakeSetPTP()))
    assert cam.set("aperture", 280) == 280
    assert seen == [(0x5007, fuji.U16, 280)]


def test_shutter_handles_zero_and_negative():
    assert _shutter(0) == "0"
    assert _shutter(-100) == "-100"
    assert _shutter(8000) == "1/125"
    assert _shutter(1_000_000) == "1s"
    assert _shutter(fuji.SHUTTER_BULB) == "Bulb"
