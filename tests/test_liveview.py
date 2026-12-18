"""Tests for LiveView frame streaming, keepalives, stall stop, and idle stop."""
import queue
import threading
import time

from server import LiveView


class FakeCam:
    def __init__(self, frames=()):
        self.queue = queue.Queue()
        for f in frames:
            self.queue.put(f)
        self.stopped = threading.Event()
        self.stop_count = 0

    def liveview_frame(self):
        try:
            return self.queue.get(timeout=0.05)
        except queue.Empty:
            return None

    def stop_liveview(self):
        self.stop_count += 1
        self.stopped.set()


def test_yields_new_frame():
    cam = FakeCam([b"frame-1"])
    lv = LiveView(cam)
    lv.IDLE_STOP = 0.2
    gen = lv.frames()
    try:
        assert next(gen) == b"frame-1"
        cam.queue.put(b"frame-2")
        assert next(gen) == b"frame-2"
    finally:
        gen.close()
        assert cam.stopped.wait(timeout=1.0)


def test_keepalive_reyields_last_frame():
    cam = FakeCam([b"frame-1"])
    lv = LiveView(cam)
    lv.IDLE_STOP = 2.5
    lv.STALL_STOP = 3.0
    gen = lv.frames()
    try:
        assert next(gen) == b"frame-1"
        t0 = time.monotonic()
        keepalive = next(gen)
        elapsed = time.monotonic() - t0
        assert keepalive == b"frame-1"
        assert 0.8 <= elapsed <= 1.5
    finally:
        gen.close()
        lv.IDLE_STOP = 0.1
        assert cam.stopped.wait(timeout=1.0)


def test_stall_stop_with_no_frames():
    cam = FakeCam()
    lv = LiveView(cam)
    lv.STALL_STOP = 0.4
    lv.IDLE_STOP = 0.2
    t0 = time.monotonic()
    frames = list(lv.frames())
    elapsed = time.monotonic() - t0
    assert frames == []
    assert 0.35 <= elapsed <= 1.0
    assert cam.stopped.wait(timeout=1.0)


def test_stream_continues_past_stall_stop_after_first_frame():
    cam = FakeCam([b"frame-1"])
    lv = LiveView(cam)
    lv.STALL_STOP = 0.3
    lv.IDLE_STOP = 2.5
    gen = lv.frames()
    try:
        t0 = time.monotonic()
        assert next(gen) == b"frame-1"
        assert next(gen) == b"frame-1"
        assert next(gen) == b"frame-1"
        assert time.monotonic() - t0 > lv.STALL_STOP * 3
    finally:
        gen.close()
        lv.IDLE_STOP = 0.1
        assert cam.stopped.wait(timeout=1.0)


def test_new_frames_delivered_after_stall_stop():
    cam = FakeCam([b"frame-1"])
    lv = LiveView(cam)
    lv.STALL_STOP = 0.3
    lv.IDLE_STOP = 2.5
    gen = lv.frames()
    try:
        t0 = time.monotonic()
        assert next(gen) == b"frame-1"
        assert next(gen) == b"frame-1"  # keepalive after ~1.0 s, past STALL_STOP
        assert time.monotonic() - t0 > lv.STALL_STOP
        t1 = time.monotonic()
        cam.queue.put(b"frame-2")
        assert next(gen) == b"frame-2"
        cam.queue.put(b"frame-3")
        assert next(gen) == b"frame-3"
        assert time.monotonic() - t1 < 0.5
    finally:
        gen.close()
        lv.IDLE_STOP = 0.1
        assert cam.stopped.wait(timeout=1.0)


def test_idle_stop_after_viewer_closes():
    cam = FakeCam([b"frame-1"])
    lv = LiveView(cam)
    lv.IDLE_STOP = 0.3
    gen = lv.frames()
    assert next(gen) == b"frame-1"
    thread = lv.thread
    assert thread is not None and thread.is_alive()

    gen.close()
    t0 = time.monotonic()
    thread.join(timeout=1.0)
    elapsed = time.monotonic() - t0

    assert not thread.is_alive()
    assert lv.thread is None
    assert cam.stop_count == 1
    assert elapsed <= lv.IDLE_STOP + 0.5
