"""Explicit, non-inference local metadata check. No runtime or storage changes."""
from contextlib import closing
from enum import Enum
import http.client
import io
import json
import re
import socket
from threading import Event, Lock
from time import monotonic

from desktop_local_model_settings import ModelSetting, preview_model_setting


class ModelAvailability(Enum):
    NOT_CHECKED = "not_checked"
    CHECKING = "checking"
    BUSY = "busy"
    LISTED = "listed"
    NOT_LISTED = "not_listed"
    UNKNOWN = "unknown"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    CANCELED = "canceled"


_DEADLINE = 2.0
_MAX_BODY = 64 * 1024
_MAX_WIRE = _MAX_BODY + 8 * 1024
_MAX_MODELS = 256
_SLICE = .1
_GATE = Lock()
_MIME = re.compile(r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', re.I)


class _Canceled(Exception):
    pass


def _remaining(deadline, canceled):
    if canceled.is_set():
        raise _Canceled()
    budget = deadline - monotonic()
    if budget <= 0:
        raise TimeoutError
    return budget


class _BoundedReader(io.RawIOBase):
    """Absolute deadline on every kernel read, including status/chunk headers."""
    def __init__(self, sock, deadline, canceled):
        super().__init__()
        self._sock, self._deadline, self._canceled = sock, deadline, canceled
        self._budget = _MAX_WIRE

    def readable(self):
        return True

    def readinto(self, target):
        if len(target) == 0:
            return 0
        while True:
            self._sock.settimeout(min(_SLICE, _remaining(self._deadline, self._canceled)))
            if self._budget <= 0:
                raise ValueError("metadata wire budget")
            try:
                size = self._sock.recv_into(memoryview(target)[:self._budget])
            except socket.timeout:
                continue  # Next slice re-checks cancel and the absolute deadline.
            self._budget -= size
            return size


class _ResponseSource:
    def __init__(self, sock, deadline, canceled):
        self.reader = _BoundedReader(sock, deadline, canceled)

    def makefile(self, mode):
        assert mode == "rb"
        return io.BufferedReader(self.reader, buffer_size=4096)


def _header(response, name):
    values = response.headers.get_all(name, [])
    if len(values) > 1:
        raise ValueError("duplicate metadata header")
    return values[0].strip() if values else None


def _project(pairs):
    # Decode bounded JSON syntax; only shape and id are retained or used.
    projected = {}
    for key, value in pairs:
        if key not in ("object", "data", "id"):
            continue
        if key in projected:
            raise ValueError("duplicate model catalog field")
        projected[key] = value
    return projected


def _invalid_constant(_):
    raise ValueError("nonstandard JSON")


def _availability(body, selected):
    obj = json.loads(body.decode("utf-8"), object_pairs_hook=_project, parse_constant=_invalid_constant)
    if type(obj) is not dict or obj.get("object") != "list":
        return ModelAvailability.UNKNOWN
    rows = obj.get("data")
    if type(rows) is not list or len(rows) > _MAX_MODELS:
        return ModelAvailability.UNKNOWN
    seen = set()
    for row in rows:
        if type(row) is not dict or ("object" in row and row["object"] != "model"):
            return ModelAvailability.UNKNOWN
        identifier = row.get("id")
        if type(identifier) is not str or not 1 <= len(identifier) <= 256 or not identifier.isprintable() or identifier in seen:
            return ModelAvailability.UNKNOWN
        seen.add(identifier)
    return ModelAvailability.LISTED if selected in seen else ModelAvailability.NOT_LISTED


def read_model_availability(setting, *, assistant_port, canceled):
    """One GET to the approved numeric endpoint. A listed ID is not proof of inference."""
    if type(canceled) is not Event or type(setting) is not ModelSetting or type(setting.port) is not int:
        return ModelAvailability.UNKNOWN
    try:
        checked = preview_model_setting(enabled=True, name=setting.name, port=str(setting.port),
                                        assistant_port=assistant_port, attachment_review_mode=setting.attachment_review_mode)
    except (ValueError, OverflowError):
        return ModelAvailability.UNKNOWN
    if checked != setting:
        return ModelAvailability.UNKNOWN
    if canceled.is_set():
        return ModelAvailability.CANCELED
    if not _GATE.acquire(blocking=False):
        return ModelAvailability.BUSY
    deadline, connected = monotonic() + _DEADLINE, False
    try:
        request = (f"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1:{setting.port}\r\n"
                   "Accept: application/json\r\nAccept-Encoding: identity\r\n"
                   "Connection: close\r\nCache-Control: no-store\r\n\r\n").encode("ascii")
        with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
            sock.settimeout(_remaining(deadline, canceled))
            sock.connect(("127.0.0.1", setting.port))
            connected = True
            sock.settimeout(_remaining(deadline, canceled))
            sock.sendall(request)
            source = _ResponseSource(sock, deadline, canceled)
            with closing(http.client.HTTPResponse(source, method="GET")) as response:
                response.begin()
                if response.status != 200:
                    return ModelAvailability.UNKNOWN
                mime = _header(response, "Content-Type")
                encoding = _header(response, "Content-Encoding")
                transfer = _header(response, "Transfer-Encoding")
                length = _header(response, "Content-Length")
                if mime is None or not _MIME.fullmatch(mime) or encoding not in (None, "identity"):
                    return ModelAvailability.UNKNOWN
                if transfer is not None and (transfer.lower() != "chunked" or length is not None):
                    return ModelAvailability.UNKNOWN
                if length is not None and (not re.fullmatch(r"[0-9]{1,7}", length) or not 1 <= int(length) <= _MAX_BODY):
                    return ModelAvailability.UNKNOWN
                body = response.read(_MAX_BODY + 1)
                if not 1 <= len(body) <= _MAX_BODY or (length is not None and len(body) != int(length)):
                    return ModelAvailability.UNKNOWN
        outcome = _availability(body, setting.name)
        _remaining(deadline, canceled)
        return outcome
    except _Canceled:
        return ModelAvailability.CANCELED
    except TimeoutError:
        return ModelAvailability.TIMEOUT
    except (ValueError, OverflowError, RecursionError, http.client.HTTPException):
        return ModelAvailability.UNKNOWN
    except OSError:
        return ModelAvailability.UNKNOWN if connected else ModelAvailability.UNREACHABLE
    finally:
        _GATE.release()
