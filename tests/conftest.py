"""Test configuration: put repo root on sys.path and stub missing optional deps."""
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    import usb.core  # noqa: F401
    import usb.util  # noqa: F401
except ImportError:
    usb_mod = types.ModuleType("usb")
    core_mod = types.ModuleType("usb.core")
    util_mod = types.ModuleType("usb.util")

    class USBError(OSError):
        def __init__(self, strerror, error_code=None, errno=None):
            OSError.__init__(self, errno, strerror)
            self.backend_error_code = error_code

    class USBTimeoutError(USBError):
        pass

    core_mod.USBError = USBError
    core_mod.USBTimeoutError = USBTimeoutError
    core_mod.find = lambda *args, **kwargs: []

    util_mod.ENDPOINT_TYPE_BULK = 2
    util_mod.ENDPOINT_TYPE_INTR = 3
    util_mod.claim_interface = lambda *args, **kwargs: None
    util_mod.release_interface = lambda *args, **kwargs: None
    util_mod.dispose_resources = lambda *args, **kwargs: None
    util_mod.endpoint_type = lambda bm: bm & 0x03

    usb_mod.core = core_mod
    usb_mod.util = util_mod
    sys.modules["usb"] = usb_mod
    sys.modules["usb.core"] = core_mod
    sys.modules["usb.util"] = util_mod

try:
    import flask  # noqa: F401
except ImportError:
    flask_mod = types.ModuleType("flask")

    class _Flask:
        def __init__(self, *args, **kwargs):
            pass

        def _decorator(self, *args, **kwargs):
            return lambda fn: fn

        route = get = post = delete = errorhandler = _decorator

    class _Response:
        def __init__(self, *args, **kwargs):
            pass

    flask_mod.Flask = _Flask
    flask_mod.Response = _Response
    flask_mod.abort = lambda *args, **kwargs: None
    flask_mod.jsonify = lambda *args, **kwargs: None
    flask_mod.request = types.SimpleNamespace()
    flask_mod.send_file = lambda *args, **kwargs: None
    sys.modules["flask"] = flask_mod
