"""Controlled browser-observer event shapes (no Playwright dependency)."""
from contextlib import contextmanager
import json
from types import SimpleNamespace
from unittest import TestCase

from evidence.browser.word_upload_observation import WordUploadObservation


class Page:
    def __init__(self):
        self.handlers = {}
    def on(self, name, handler):
        self.handlers[name] = handler
    def remove_listener(self, name, handler):
        assert self.handlers.pop(name) is handler
    def emit(self, name, obj):
        self.handlers[name](obj)
    def evaluate(self, script, task):
        # DOM values are exercised separately in the actual WebKit control.
        return {"snapshot": "unavailable"}


class WordUploadObservationTest(TestCase):
    def test_request_receipt_pending_and_unrelated_controls(self):
        page = Page()
        origin, key = "http://127.0.0.1:12345", "synthetic-private-task"
        p = origin + "/api/tasks/" + key
        request = lambda method, url, receipt=None: SimpleNamespace(
            method=method, url=url, response=lambda: SimpleNamespace(json=lambda: receipt))
        received = request("POST", p + "/files",
                           {"batch_id": key, "state": "collecting", "ready": 1,
                            "files": [{"filename": "private.docx", "sha256": "private hash"}],
                            "text": "private content"})
        pending = request("POST", p + "/files")
        unrelated = request("POST", origin + "/api/tasks/unrelated/files")
        failed_read = request("GET", p)
        unrelated_read = request("GET", origin + "/private")
        with WordUploadObservation(page, origin, key).watch() as observation:
            page.emit("request", received)
            page.emit("response", SimpleNamespace(request=received, status=200))
            page.emit("requestfinished", received)
            page.emit("request", failed_read)
            page.emit("requestfailed", failed_read)
            page.emit("request", pending)
            page.emit("request", unrelated)
            page.emit("response", SimpleNamespace(request=unrelated, status=200))
            page.emit("requestfinished", unrelated)
            page.emit("request", unrelated_read)
            result = observation.report()
        self.assertEqual(page.handlers, {})
        self.assertNotIn(origin,result)
        self.assertNotIn(key,result)
        self.assertNotIn("private",result)
        self.assertNotIn("unrelated",result)
        evidence = json.loads(result)
        self.assertEqual([(r["route"],r["phase"]) for r in evidence["events"]],
                         [("upload","request"),("upload","headers"),("upload","finished"),
                          ("exact","request"),("exact","failed"),("upload","request")])
        self.assertEqual(evidence["finished_receipts"], [{"same_task":True,"state":"collecting","ready":1,"files":1}])

    def test_no_observed_request_on_gate_and_non_json_finished_receipt(self):
        page=Page()
        with WordUploadObservation(page,"http://127.0.0.1:12345","synthetic").watch() as observation:
            self.assertEqual(json.loads(observation.report())["events"],[])
            request=SimpleNamespace(method="POST",url=observation.upload,
                                    response=lambda: SimpleNamespace(json=lambda: None))
            page.emit("request",request)
            page.emit("response", SimpleNamespace(request=request,status=503))
            page.emit("requestfinished",request)
            self.assertEqual(json.loads(observation.report())["finished_receipts"], [{"snapshot":"unavailable"}])
