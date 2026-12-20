"""Tests for server endpoints using Flask's test client and a fake camera."""
import io
import os

import pytest

flask = pytest.importorskip("flask")
pytest.importorskip("PIL")
if not hasattr(flask.Flask, "test_client"):
    pytest.skip("real Flask is not installed", allow_module_level=True)

from PIL import Image

import server


@pytest.fixture(autouse=True)
def _clear_liveview_tokens():
    server._lv_tokens.clear()
    yield
    server._lv_tokens.clear()


def _make_jpeg(size=(800, 600), color=(12, 34, 56)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def test_capture_writes_complete_files_without_dotfiles(tmp_path, monkeypatch):
    captures = tmp_path / "captures"
    captures.mkdir()
    jpg_data = _make_jpeg((100, 80))
    raf_data = b"FUJIFILMCCD-RAW" + b"\x00" * 128

    class FakeCamera:
        def capture(self, bulb_seconds=None):
            return [("DSCF0001.JPG", jpg_data), ("DSCF0001.RAF", raf_data)]

    monkeypatch.setattr(server, "CAPTURES", str(captures))
    monkeypatch.setattr(server, "camera", FakeCamera())

    resp = server.app.test_client().post("/api/capture", json={})
    assert resp.status_code == 200
    photos = resp.get_json()["photos"]
    assert len(photos) == 2

    by_orig = {p["name"].split("_", 1)[1]: p for p in photos}
    assert (captures / by_orig["DSCF0001.JPG"]["name"]).read_bytes() == jpg_data
    assert (captures / by_orig["DSCF0001.RAF"]["name"]).read_bytes() == raf_data

    entries = os.listdir(captures)
    assert sorted(entries) == sorted(p["name"] for p in photos)
    assert not any(name.startswith(".") for name in entries)


def test_thumb_caches_jpeg_without_dotfiles(tmp_path, monkeypatch):
    captures = tmp_path / "captures"
    thumbs = tmp_path / "thumbs"
    captures.mkdir()
    thumbs.mkdir()
    photo_name = "20260101-120000_DSCF0001.JPG"
    (captures / photo_name).write_bytes(_make_jpeg((800, 600)))

    monkeypatch.setattr(server, "CAPTURES", str(captures))
    monkeypatch.setattr(server, "THUMBS", str(thumbs))

    resp = server.app.test_client().get(f"/thumbs/{photo_name}")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    assert resp.cache_control.max_age == 86400

    cached = thumbs / f"{photo_name}.jpg"
    assert cached.is_file()
    assert resp.data == cached.read_bytes()
    with Image.open(cached) as img:
        assert img.format == "JPEG"
        assert max(img.size) <= 480

    entries = os.listdir(thumbs)
    assert entries == [f"{photo_name}.jpg"]
    assert not any(name.startswith(".") for name in entries)


def test_capture_rejects_non_json_body(monkeypatch):
    class FakeCamera:
        def capture(self, bulb_seconds=None):
            pytest.fail("camera should not be called")

    monkeypatch.setattr(server, "camera", FakeCamera())
    resp = server.app.test_client().post("/api/capture", data="{}", content_type="text/plain")
    assert resp.status_code == 415
    assert resp.get_json() == {"error": "send JSON (Content-Type: application/json)"}


def test_capture_rejects_json_list_body(monkeypatch):
    class FakeCamera:
        def capture(self, bulb_seconds=None):
            pytest.fail("camera should not be called")

    monkeypatch.setattr(server, "camera", FakeCamera())
    resp = server.app.test_client().post("/api/capture", json=[1, 2])
    assert resp.status_code == 400
    assert resp.get_json() == {"error": "the body must be a JSON object"}


@pytest.mark.parametrize("bulb", ["5", True, 0, -1])
def test_capture_rejects_invalid_bulb_seconds(monkeypatch, bulb):
    class FakeCamera:
        def capture(self, bulb_seconds=None):
            pytest.fail("camera should not be called")

    monkeypatch.setattr(server, "camera", FakeCamera())
    resp = server.app.test_client().post("/api/capture", json={"bulb_seconds": bulb})
    assert resp.status_code == 400
    assert resp.get_json() == {"error": "bulb exposure must be between 0 and 3600 s"}


class FakeLiveView:
    def __init__(self):
        self.called = False

    def frames(self):
        self.called = True
        yield b"x"


def get_token(client):
    resp = client.post("/api/liveview", json={})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["expires_in"] == 60
    assert isinstance(data["token"], str) and data["token"]
    return data["token"]


@pytest.mark.parametrize("sec_fetch_site", ["same-origin", "same-site", "none", None])
def test_liveview_allows_same_or_missing_site(monkeypatch, sec_fetch_site):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    client = server.app.test_client()
    token = get_token(client)
    headers = {} if sec_fetch_site is None else {"Sec-Fetch-Site": sec_fetch_site}
    resp = client.get(f"/api/liveview.mjpg?token={token}", headers=headers)
    assert resp.status_code == 200
    resp.get_data()
    assert fake.called


def test_liveview_rejects_cross_site(monkeypatch):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    client = server.app.test_client()
    token = get_token(client)
    resp = client.get(
        f"/api/liveview.mjpg?token={token}", headers={"Sec-Fetch-Site": "cross-site"})
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "live view can't be started from another site"}
    resp.get_data()
    assert not fake.called

    resp = client.get(f"/api/liveview.mjpg?token={token}")
    assert resp.status_code == 200
    resp.get_data()
    assert fake.called


@pytest.mark.parametrize(
    "query", ["", "?token=", "?token=not-a-valid-token", "?token=%C3%A9t%C3%A9"])
def test_liveview_rejects_missing_empty_or_wrong_token(monkeypatch, query):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    client = server.app.test_client()
    get_token(client)
    resp = client.get(f"/api/liveview.mjpg{query}")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "live view needs a fresh token from POST /api/liveview"}
    resp.get_data()
    assert not fake.called


def test_liveview_rejects_reused_token(monkeypatch):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    client = server.app.test_client()
    token = get_token(client)

    resp = client.get(f"/api/liveview.mjpg?token={token}")
    assert resp.status_code == 200
    resp.get_data()
    assert fake.called

    fake.called = False
    resp = client.get(f"/api/liveview.mjpg?token={token}")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "live view needs a fresh token from POST /api/liveview"}
    resp.get_data()
    assert not fake.called


def test_liveview_rejects_expired_token(monkeypatch):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    client = server.app.test_client()
    monkeypatch.setattr(server, "_clock", lambda: 1000.0)
    token = get_token(client)

    monkeypatch.setattr(server, "_clock", lambda: 1061.0)
    resp = client.get(f"/api/liveview.mjpg?token={token}")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "live view needs a fresh token from POST /api/liveview"}
    resp.get_data()
    assert not fake.called


def test_liveview_post_requires_json_object():
    client = server.app.test_client()
    resp = client.post("/api/liveview", data="x")
    assert resp.status_code == 415
    assert resp.get_json() == {"error": "send JSON (Content-Type: application/json)"}

    resp = client.post("/api/liveview", json=[1, 2])
    assert resp.status_code == 400
    assert resp.get_json() == {"error": "the body must be a JSON object"}


def test_liveview_tokens_are_unique():
    client = server.app.test_client()
    assert get_token(client) != get_token(client)


def test_liveview_token_store_is_capped():
    client = server.app.test_client()
    for _ in range(server.LIVEVIEW_TOKEN_MAX + 1):
        get_token(client)
    assert len(server._lv_tokens) <= server.LIVEVIEW_TOKEN_MAX


def test_liveview_token_compared_with_compare_digest(monkeypatch):
    fake = FakeLiveView()
    monkeypatch.setattr(server, "liveview", fake)
    real_compare_digest = server.secrets.compare_digest
    calls = []

    def spy_compare_digest(a, b):
        calls.append((a, b))
        return real_compare_digest(a, b)

    monkeypatch.setattr(server.secrets, "compare_digest", spy_compare_digest)
    client = server.app.test_client()
    token = get_token(client)
    resp = client.get(f"/api/liveview.mjpg?token={token}")
    assert resp.status_code == 200
    resp.get_data()
    assert fake.called
    assert calls
    assert all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in calls)


def test_ui_liveview_fetches_token():
    with open(os.path.join(server.ROOT, "static", "index.html"), encoding="utf-8") as f:
        source = f.read()
    section = source[source.index("// --- live view"):source.index("// --- gallery")]
    assert '"/api/liveview"' in section
    assert 'method: "POST"' in section
    assert "liveview.mjpg?token=" in section
    assert "liveview.mjpg?t=" not in source


def test_ui_shutter_validates_bulb_value():
    with open(os.path.join(server.ROOT, "static", "index.html"), encoding="utf-8") as f:
        source = f.read()
    handler = source[source.index('$("shutter").onclick'):source.index("// --- live view")]
    assert "Number.isFinite" in handler
    assert "Enter the bulb time in seconds (a number above 0)" in handler


def test_settings_rejects_form_body(monkeypatch):
    class FakeCamera:
        def set(self, name, value):
            pytest.fail("camera should not be called")

    monkeypatch.setattr(server, "camera", FakeCamera())
    resp = server.app.test_client().post(
        "/api/settings/iso",
        data="value=800",
        content_type="application/x-www-form-urlencoded",
    )
    assert resp.status_code == 415
    assert resp.get_json() == {"error": "send JSON (Content-Type: application/json)"}


def test_settings_rejects_invalid_value(monkeypatch):
    class FakeCamera(server.FujiCamera):
        def _call(self, fn):
            pytest.fail("camera should not be called")

    monkeypatch.setattr(server, "camera", FakeCamera())
    resp = server.app.test_client().post("/api/settings/aperture", json={"value": 1.5})
    assert resp.status_code == 400
    assert "Aperture" in resp.get_json()["error"]
