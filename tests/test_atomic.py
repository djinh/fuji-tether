"""Tests for fujiptp.atomic.atomic_write."""
import os

import pytest

from fujiptp.atomic import atomic_write


def test_atomic_write_writes_full_content_and_leaves_no_dotfile(tmp_path):
    target = tmp_path / "photo.jpg"
    seen = []

    def writer(f):
        f.write(b"hello ")
        f.write(b"world")
        seen.extend(os.listdir(tmp_path))

    atomic_write(target, writer)

    assert len(seen) == 1 and seen[0].startswith(".")
    assert target.read_bytes() == b"hello world"
    assert os.listdir(tmp_path) == ["photo.jpg"]


def test_atomic_write_error_leaves_absent_target_and_no_temp_file(tmp_path):
    target = tmp_path / "photo.jpg"

    def fail(f):
        f.write(b"partial")
        raise RuntimeError("disk error")

    with pytest.raises(RuntimeError, match="disk error"):
        atomic_write(target, fail)

    assert not target.exists()
    assert os.listdir(tmp_path) == []


def test_atomic_write_error_preserves_existing_target_and_cleans_temp_file(tmp_path):
    target = tmp_path / "photo.jpg"
    target.write_bytes(b"original")

    def fail(f):
        f.write(b"partial")
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError, match="write failed"):
        atomic_write(target, fail)

    assert target.read_bytes() == b"original"
    assert os.listdir(tmp_path) == ["photo.jpg"]


def test_atomic_write_closes_fd_when_fdopen_fails(tmp_path, monkeypatch):
    closed = []
    real_close = os.close
    monkeypatch.setattr(os, "fdopen", lambda fd, mode: (_ for _ in ()).throw(OSError("fdopen")))
    monkeypatch.setattr(os, "close", lambda fd: (closed.append(fd), real_close(fd)))
    with pytest.raises(OSError, match="fdopen"):
        atomic_write(tmp_path / "out.jpg", lambda f: f.write(b"x"))
    assert closed
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_cleans_up_when_replace_fails(tmp_path):
    (tmp_path / "out.jpg").mkdir()  # os.replace of a file onto a directory fails
    with pytest.raises(OSError):
        atomic_write(tmp_path / "out.jpg", lambda f: f.write(b"x"))
    assert [p.name for p in tmp_path.iterdir()] == ["out.jpg"]


def test_atomic_write_bare_relative_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    atomic_write("out.jpg", lambda f: f.write(b"data"))
    assert (tmp_path / "out.jpg").read_bytes() == b"data"
    assert [p.name for p in tmp_path.iterdir()] == ["out.jpg"]
