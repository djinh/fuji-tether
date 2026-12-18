"""Tests for PTPDevice container framing and USB read edge cases."""
import struct
import threading

import pytest
import usb.core

from fujiptp.ptp import (CMD, DATA, OP_GetObject, PTPDevice, PTPError,
                         PTPFramingError, RC_OK, RESP)


class FakeEndpoint:
    def __init__(self, reads=()):
        self._reads = list(reads)
        self.read_calls = 0
        self.writes = []

    def read(self, size, timeout):
        self.read_calls += 1
        if not self._reads:
            raise AssertionError("unexpected extra USB read")
        return self._reads.pop(0)

    def write(self, data, timeout):
        self.writes.append(data)
        return len(data)


def _make_ptp(reads):
    ptp = object.__new__(PTPDevice)
    ptp.dev, ptp.intf, ptp.timeout = None, 0, 1000
    ptp.ep_in, ptp.ep_out, ptp.ep_int = FakeEndpoint(reads), FakeEndpoint(), None
    ptp.tid, ptp.lock, ptp.session = 0, threading.RLock(), True
    return ptp


def _container(ctype, code, tid, payload=b"", length=None):
    total = 12 + len(payload) if length is None else length
    return struct.pack("<IHHI", total, ctype, code, tid) + payload


def test_transaction_skips_zlp_after_exact_transfer_size_data():
    payload = b"\xab" * ((1 << 20) - 12)
    data_pkt = _container(DATA, OP_GetObject, 1, payload)
    assert len(data_pkt) == (1 << 20)
    ptp = _make_ptp([data_pkt, b"", _container(RESP, RC_OK, 1), _container(RESP, RC_OK, 2)])

    params, data = ptp.transaction(OP_GetObject, (1,))
    assert (params, data) == ([], payload)
    assert ptp.ep_in.read_calls == 3

    # Session remains synchronized for subsequent transactions
    assert ptp.transaction(OP_GetObject, (2,)) == ([], b"")
    assert ptp.ep_out.writes[0][:8] == struct.pack("<IHH", 16, CMD, OP_GetObject)


def test_read_container_bounded_empty_reads_raises_framing_error():
    ptp = _make_ptp([b""] * 10)
    with pytest.raises(PTPFramingError, match="short PTP container header") as exc:
        ptp._read_container()
    assert isinstance(exc.value, usb.core.USBError)
    assert not isinstance(exc.value, PTPError)
    assert ptp.ep_in.read_calls == 4


def test_read_container_short_header_raises_framing_error():
    ptp = _make_ptp([b"\x01\x02\x03\x04"])
    with pytest.raises(PTPFramingError, match="short PTP container header") as exc:
        ptp._read_container()
    assert isinstance(exc.value, usb.core.USBError)
    assert not isinstance(exc.value, PTPError)


def test_read_container_invalid_length_raises_framing_error():
    ptp = _make_ptp([_container(RESP, RC_OK, 1, length=4)])
    with pytest.raises(PTPFramingError, match="invalid PTP container length") as exc:
        ptp._read_container()
    assert isinstance(exc.value, usb.core.USBError)
    assert not isinstance(exc.value, PTPError)


def test_read_container_truncated_empty_intermediate_read_raises_framing_error():
    first_chunk = _container(DATA, OP_GetObject, 1, b"x" * 88, length=1000)
    ptp = _make_ptp([first_chunk, b""])
    with pytest.raises(PTPFramingError, match="truncated PTP container") as exc:
        ptp._read_container()
    assert isinstance(exc.value, usb.core.USBError)
    assert not isinstance(exc.value, PTPError)


@pytest.mark.skipif(hasattr(usb.core, "__file__"), reason="tests stubbed usb.core.USBError")
def test_stub_usb_error_matches_pyusb():
    err = usb.core.USBError("boom", errno=5)
    assert isinstance(err, OSError)
    assert err.strerror == "boom"
    assert err.errno == 5
    assert str(err) == "[Errno 5] boom"
