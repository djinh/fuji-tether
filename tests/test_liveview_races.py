"""Live view races: pauses by capture()/set() (#20) and LiveView shutdown (#21)."""
import queue
import threading
import time

import server
from fujiptp.fuji import (FujiCamera, OP_InitiateOpenCapture, OP_TerminateOpenCapture)
from server import LiveView


class LivePTP:
    """Fake camera whose live view storage has a frame only while open."""

    def __init__(self):
        self.open = False
        self.ops = []
        self.on_handles = None

    def transaction(self, op, params=()):
        self.ops.append(op)
        if op == OP_InitiateOpenCapture:
            self.open = True
        elif op == OP_TerminateOpenCapture:
            self.open = False
        return [], b""

    def object_handles(self, sid=0xFFFFFFFF, fmt=0, parent=0):
        if self.on_handles:
            hook, self.on_handles = self.on_handles, None
            hook()
            return []
        return [1] if self.open else []

    def get_object(self, handle):
        return b"jpeg"

    def delete_object(self, handle):
        pass


def test_liveview_frame_reopens_live_view_paused_between_grabs():
    cam, ptp = FujiCamera(), LivePTP()
    cam.ptp, cam.liveview, ptp.open = ptp, True, True
    # set() or capture() runs between two grabs and closes live view
    ptp.on_handles = lambda: cam._pause_liveview(ptp)

    t0 = time.monotonic()
    assert cam.liveview_frame(timeout=1.0) == b"jpeg"
    assert time.monotonic() - t0 < 0.5  # no stall until the deadline
    assert ptp.ops == [OP_TerminateOpenCapture, OP_InitiateOpenCapture]
    assert cam.liveview is True


def test_liveview_frame_starts_live_view_when_closed():
    cam, ptp = FujiCamera(), LivePTP()
    cam.ptp = ptp
    assert cam.liveview_frame(timeout=0.5) == b"jpeg"
    assert ptp.ops == [OP_InitiateOpenCapture]


def test_stop_liveview_does_not_reconnect_a_dropped_camera(monkeypatch):
    cam = FujiCamera()
    cam.liveview = False
    monkeypatch.setattr(cam, "connect", lambda: (_ for _ in ()).throw(AssertionError("connect")))
    cam.stop_liveview()  # ptp is None: nothing to stop


def test_stop_liveview_only_when_open():
    cam, ptp = FujiCamera(), LivePTP()
    cam.ptp, cam.liveview = ptp, False
    cam.stop_liveview()
    assert ptp.ops == []
    cam.liveview = True
    cam.stop_liveview()
    assert ptp.ops == [OP_TerminateOpenCapture]
    assert cam.liveview is False


class QueueCam:
    def __init__(self, frames=()):
        self.queue = queue.Queue()
        for f in frames:
            self.queue.put(f)
        self.stop_entered = threading.Event()
        self.release_stop = threading.Event()
        self.release_stop.set()

    def liveview_frame(self):
        try:
            return self.queue.get(timeout=0.05)
        except queue.Empty:
            return None

    def stop_liveview(self):
        self.stop_entered.set()
        self.release_stop.wait(5)


def test_idle_stop_ignores_wall_clock_steps(monkeypatch):
    # A wall clock stuck in the past (an NTP step back) must not keep live view open
    monkeypatch.setattr(server.time, "time", lambda: 0.0)
    cam = QueueCam([b"frame-1"])
    lv = LiveView(cam)
    lv.IDLE_STOP = 0.2
    gen = lv.frames()
    assert next(gen) == b"frame-1"
    thread = lv.thread
    gen.close()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    assert cam.stop_entered.is_set()


def test_viewer_arriving_during_shutdown_gets_no_stale_frame():
    cam = QueueCam([b"frame-1"])
    cam.release_stop.clear()  # hold the grabber inside stop_liveview()
    lv = LiveView(cam)
    lv.IDLE_STOP = 0.2
    first = lv.frames()
    assert next(first) == b"frame-1"
    first.close()
    assert cam.stop_entered.wait(2.0)

    got = {}
    second = lv.frames()
    t = threading.Thread(target=lambda: got.setdefault("frame", next(second)), daemon=True)
    t.start()
    time.sleep(0.2)
    assert "frame" not in got  # the old session's frame was not replayed
    cam.queue.put(b"frame-2")
    cam.release_stop.set()
    t.join(timeout=5.0)
    assert got.get("frame") == b"frame-2"
    second.close()
