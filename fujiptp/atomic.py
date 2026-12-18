"""Atomic file writes via a same-directory hidden temp file and os.replace."""
import os
import tempfile


def atomic_write(path, write_fn):
    """Write path atomically via a dot-prefixed temp file in the same directory."""
    target = os.fspath(path)
    directory = os.path.dirname(target) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".")
    try:
        try:
            f = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with f:
            write_fn(f)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
