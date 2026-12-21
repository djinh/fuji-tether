"""FujiCamera.settings()/set()/liveview_frame() branches without tests before (#25)."""
import pytest

from fujiptp import fuji
from fujiptp.fuji import CameraError, FujiCamera, SHUTTER_BULB
from fujiptp.ptp import OP_SetDevicePropValue, PTPError


class DescPTP:
    def __init__(self, descs):
        self.descs = descs

    def prop_desc(self, code):
        if code not in self.descs:
            raise PTPError(0x1014, 0x200A)
        return self.descs[code]


def _desc(current, writable=True, **form):
    return {"type": 4, "writable": writable, "default": current, "current": current, **form}


def _settings(descs):
    cam = FujiCamera()
    cam.ptp = DescPTP(descs)
    return {s["name"]: s for s in cam.settings()}


def test_range_form_is_expanded():
    s = _settings({0xD017: _desc(5000, range=(2500, 3000, 250))})
    assert [o["value"] for o in s["color_temp"]["options"]] == [2500, 2750, 3000]
    assert s["color_temp"]["display"] == "5000 K"


def test_range_with_zero_step_counts_by_one():
    s = _settings({0xD017: _desc(1, range=(1, 3, 0))})
    assert [o["value"] for o in s["color_temp"]["options"]] == [1, 2, 3]


def test_shutter_drops_odd_long_exposure_codes():
    opts = [4000, 64_000_000, 64_000_123, 120_000_000, 900_000_001, SHUTTER_BULB]
    s = _settings({0x500D: _desc(4000, enum=opts)})
    assert [o["value"] for o in s["shutter"]["options"]] == [
        4000, 64_000_000, 120_000_000, SHUTTER_BULB]


def test_read_only_overrides_writable_and_missing_props_are_skipped():
    s = _settings({0x500A: _desc(0x8001, writable=True, enum=[1, 0x8001]),
                   0x5007: _desc(560, writable=True, enum=[560])})
    assert s["focus_mode"]["writable"] is False
    assert s["aperture"]["writable"] is True
    assert set(s) == {"focus_mode", "aperture"}


@pytest.mark.parametrize("name", ["nope", "focus_mode", "exposure_program"])
def test_set_refuses_unknown_and_read_only(monkeypatch, name):
    cam = FujiCamera()
    monkeypatch.setattr(cam, "_call", lambda fn: pytest.fail("camera touched"))
    with pytest.raises(CameraError, match="unknown or read-only"):
        cam.set(name, 1)


def test_set_wraps_refusal_with_dial_hint():
    class RefusingPTP:
        def transaction(self, op, params=()):
            return [], b""

        def set_prop(self, code, dtype, value):
            raise PTPError(OP_SetDevicePropValue, 0x201D)

    cam = FujiCamera()
    cam.ptp = RefusingPTP()
    with pytest.raises(CameraError, match=r"camera refused Aperture = f/5\.6 .*physical dial"):
        cam.set("aperture", 560)


def test_liveview_frame_returns_none_on_timeout(monkeypatch):
    class EmptyLive:
        def __init__(self):
            self.ops = []

        def transaction(self, op, params=()):
            self.ops.append(op)
            return [], b""

        def object_handles(self, sid=0xFFFFFFFF, fmt=0, parent=0):
            return []

    cam, ptp = FujiCamera(), EmptyLive()
    cam.ptp = ptp
    assert cam.liveview_frame(timeout=0.05) is None
    assert cam.liveview is True and ptp.ops  # live view was started
