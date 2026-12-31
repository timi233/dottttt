"""Passive, bounded counts for the synthetic inline Word fixture only."""
from contextlib import contextmanager
import re
from threading import Lock
from unittest.mock import patch


class InlineWordUploadPhases:
    def __init__(self, origin):
        self.route = re.compile(re.escape(origin) + r"/api/tasks/([a-f0-9]{32})/files\Z")
        self._lock = Lock()
        self._events = []
        self._full = False

    def _mark(self, key, column):
        with self._lock:
            if len(self._events) < 64:
                self._events.append((key, column))
            else:
                self._full = True

    def _browser(self, req, column):
        match = self.route.fullmatch(req.url) if req.method == "POST" else None
        if match:
            self._mark(match[1], column)

    def request(self, req):
        self._browser(req, 0)

    def finished(self, req):
        self._browser(req, 1)

    def failed(self, req):
        self._browser(req, 2)

    @contextmanager
    def observe_upload(self, wb):
        actual = wb.upload
        def observe(key, payload):
            self._mark(key, 3)
            try:
                receipt = actual(key, payload)
            except Exception:
                self._mark(key, 5)
                raise
            self._mark(key, 4)
            return receipt
        with patch.object(wb, "upload", observe):
            yield

    def counts(self, key):
        with self._lock:
            return tuple(self._events.count((key, i)) for i in range(6))

    def report(self, key):
        return ("Uploads: browser requested/finished/failed, Workbench entered/returned/raised: "
                f"{self.counts(key)}; trace capped={self._full}. Callback counts only, not commit evidence.")
