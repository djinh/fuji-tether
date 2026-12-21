"""Server branches without tests before (#25): bulb values, settings API,
live view token store, LiveView recovery and shared grabber."""
import queue
import threading

import pytest

flask = pytest.importorskip("flask")
pytest.importorskip("PIL")
if not hasattr(flask.Flask, "test_client"):
    pytest.skip("real Flask is not installed", allow_module_level=True)

import server
from fujiptp.fuji import CameraError
from server import LiveView


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    server._lv_tokens.clear()
    monkeypatch.setattr(server, "CAPTURES", str(tmp_path))
    yield
    server._lv_tokens.clear()


class RecordingCamera:
    def __init__(self):
        self.bulb = "unset"
        self.set_calls = []

    def capture(self, bulb_seconds=None):
        self.bulb = bulb_seconds
        return []

    def set(self, name, value):
        self.set_calls.append((name, value))

    def settings(self):
        return [{"name": "iso", "value": 800}]


@pytest.mark.parametrize("raw", ["3600.5", "3601", "false", "NaN", "Infinity", "-Infinity", "null"])
def test_capture_bulb_values(monkeypatch, raw):
    cam = RecordingCamera()
    monkeypatch.setattr(server, "camera", cam)
    resp = server.app.test_client().post(
        "/api/capture", data='{"bulb_seconds": %s}' % raw, content_type="application/json")
    if raw == "null":  # no bulb time: a normal shot
        assert resp.status_code == 200 and cam.bulb is None
    else:
        assert resp.status_code == 400
        assert cam.bulb == "unset"


@pytest.mark.parametrize("value", [2, 3600, 0.5])
def test_capture_forwards_valid_bulb_as_float(monkeypatch, value):
    cam = RecordingCamera()
    monkeypatch.setattr(server, "camera", cam)
    resp = server.app.test_client().post("/api/capture", json={"bulb_seconds": value})
    assert resp.status_code == 200
    assert cam.bulb == float(value) and isinstance(cam.bulb, float)


def test_set_setting_missing_value(monkeypatch):
    cam = RecordingCamera()
    monkeypatch.setattr(server, "camera", cam)
    resp = server.app.test_client().post("/api/settings/iso", json={})
    assert resp.status_code == 400 and not cam.set_calls


def test_set_setting_camera_error_is_503(monkeypatch):
    cam = RecordingCamera()

    def refuse(name, value):
        raise CameraError("camera refused ISO")
    cam.set = refuse
    monkeypatch.setattr(server, "camera", cam)
    resp = server.app.test_client().post("/api/settings/iso", json={"value": 800})
    assert resp.status_code == 503
    assert resp.get_json() == {"error": "camera refused ISO"}


def test_set_setting_returns_fresh_settings(monkeypatch):
    cam = RecordingCamera()
    monkeypatch.setattr(server, "camera", cam)
    resp = server.app.test_client().post("/api/settings/iso", json={"value": 800})
    assert resp.status_code == 200
    assert cam.set_calls == [("iso", 800)]
    assert resp.get_json() == {"settings": [{"name": "iso", "value": 800}]}


def test_token_store_prunes_expired_before_evicting(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(server, "_clock", lambda: now[0])
    old = server.issue_liveview_token()  # expires at 60
    now[0] = 30.0
    live = [server.issue_liveview_token() for _ in range(server.LIVEVIEW_TOKEN_MAX - 1)]
    now[0] = 61.0  # `old` has expired, the others haven't
    newest = server.issue_liveview_token()
    assert old not in server._lv_tokens
    assert all(t in server._lv_tokens for t in live)  # nothing live was evicted
    assert server.take_liveview_token(newest)


def test_token_store_evicts_soonest_expiry_first(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(server, "_clock", lambda: now[0])
    tokens = []
    for i in range(server.LIVEVIEW_TOKEN_MAX):
        now[0] = float(i)
        tokens.append(server.issue_liveview_token())
    now[0] = 40.0
    extra = server.issue_liveview_token()
    assert tokens[0] not in server._lv_tokens
    assert all(t in server._lv_tokens for t in tokens[1:])
    assert server.take_liveview_token(extra)


def test_token_expires_exactly_at_ttl(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(server, "_clock", lambda: now[0])
    token = server.issue_liveview_token()
    now[0] = 100.0 + server.LIVEVIEW_TOKEN_TTL
    assert not server.take_liveview_token(token)


class FlakyCam:
    def __init__(self):
        self.calls = 0
        self.queue = queue.Queue()

    def liveview_frame(self):
        self.calls += 1
        if self.calls == 1:
            raise CameraError("camera busy")
        try:
            return self.queue.get(timeout=0.05)
        except queue.Empty:
            return None

    def stop_liveview(self):
        pass


def test_liveview_recovers_after_grabber_error_and_shares_one_thread():
    cam = FlakyCam()
    lv = LiveView(cam)
    lv.IDLE_STOP = 0.3
    got = {}

    def watch(key):
        gen = lv.frames()
        got[key] = next(gen)
        gen.close()

    viewers = [threading.Thread(target=watch, args=(k,), daemon=True) for k in ("a", "b")]
    for v in viewers:
        v.start()
    cam.queue.put(b"ok")
    for v in viewers:
        v.join(timeout=5.0)
    assert got == {"a": b"ok", "b": b"ok"}
    assert cam.calls >= 2  # the error did not kill the grabber
