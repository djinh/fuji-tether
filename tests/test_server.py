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
