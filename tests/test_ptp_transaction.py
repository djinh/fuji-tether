"""PTPDevice.transaction() branches without tests before (#25)."""
import struct
import threading

import pytest

from fujiptp.ptp import (CMD, DATA, OP_GetObject, OP_SetDevicePropValue, PTPDevice,
                         PTPError, RC_OK, RESP)


class Endpoint:
    def __init__(self, reads=()):
        self.reads = list(reads)
        self.writes = []

    def read(self, size, timeout):
        return self.reads.pop(0)

    def write(self, data, timeout):
        self.writes.append(bytes(data))
        return len(data)


def _ptp(reads):
    ptp = object.__new__(PTPDevice)
    ptp.timeout, ptp.tid, ptp.lock, ptp.session = 1000, 0, threading.RLock(), True
    ptp.ep_in, ptp.ep_out, ptp.ep_int = Endpoint(reads), Endpoint(), None
    return ptp


def _c(ctype, code, tid, payload=b""):
    return struct.pack("<IHHI", 12 + len(payload), ctype, code, tid) + payload


def test_header_only_container():
    ptp = _ptp([_c(RESP, RC_OK, 1)])
    assert ptp._read_container() == (RESP, RC_OK, 1, b"")


def test_data_out_sends_cmd_then_data():
    ptp = _ptp([_c(RESP, RC_OK, 1)])
    value = struct.pack("<I", 800)
    assert ptp.transaction(OP_SetDevicePropValue, (0x500F,), value) == ([], b"")
    cmd, data = ptp.ep_out.writes
    assert cmd == struct.pack("<IHHII", 16, CMD, OP_SetDevicePropValue, 1, 0x500F)
    assert data == struct.pack("<IHHI", 16, DATA, OP_SetDevicePropValue, 1) + value


def test_non_ok_response_raises_ptp_error():
    ptp = _ptp([_c(RESP, 0x2019, 1)])
    with pytest.raises(PTPError) as exc:
        ptp.transaction(OP_GetObject, (5,))
    assert (exc.value.op, exc.value.code) == (OP_GetObject, 0x2019)
    assert "DeviceBusy" in str(exc.value)


def test_response_parameters_are_returned():
    ptp = _ptp([_c(RESP, RC_OK, 1, struct.pack("<II", 3, 0x10000001))])
    assert ptp.transaction(0x1001) == ([3, 0x10000001], b"")


def test_transaction_ids_increase():
    ptp = _ptp([_c(RESP, RC_OK, 1), _c(RESP, RC_OK, 2)])
    ptp.transaction(0x1001)
    ptp.transaction(0x1001)
    assert [struct.unpack_from("<I", w, 8)[0] for w in ptp.ep_out.writes] == [1, 2]
