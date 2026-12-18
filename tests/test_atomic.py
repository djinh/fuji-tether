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
