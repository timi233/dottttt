"""Controls for the inline Word failure note, not Windows acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from evidence.browser.inline_word_upload_phases import InlineWordUploadPhases
from server import Problem, Workbench
from test_docx_evidence import item


class InlineWordUploadControls(TestCase):
    def test_same_two_browser_headers_can_hide_four_different_third_upload_states(self):
        # Actual private SQLite writes; simulated browser callbacks, no socket.
        with TemporaryDirectory() as d:
            wb = Workbench(Path(d) / "synthetic.db", _defer_worker=True)
            try:
                key = wb.new({"instruction": "synthetic", "expected": 3})["batch_id"]
                origin = "http://127.0.0.1:8765"
                seen = InlineWordUploadPhases(origin)
                req = SimpleNamespace(method="POST", url=origin + "/api/tasks/" + key + "/files")
                original = wb.upload
                captured = []
                def wrapped(batch, payload):
                    if len(captured) == 2:
                        captured.append(seen.counts(key))
                    result = original(batch, payload)
                    if len(captured) < 2:
                        captured.append(None)
                    return result
                with patch.object(wb, "upload", wrapped), seen.observe_upload(wb):
                    for index in (1, 2):
                        seen.request(req)
                        self.assertEqual(wb.upload(key, item("original.txt", b"synthetic", index))["ready"], index)
                        seen.finished(req)
                    # No third browser request; requested but no Workbench call;
                    # Workbench call outstanding; Workbench returned without browser finish.
                    self.assertEqual(seen.counts(key), (2, 2, 0, 2, 2, 0))
                    seen.request(req)
                    self.assertEqual(seen.counts(key), (3, 2, 0, 2, 2, 0))
                    receipt = wb.upload(key, item("original.txt", b"synthetic", 3))
                    self.assertEqual(captured[-1], (3, 2, 0, 3, 2, 0))
                    self.assertEqual(seen.counts(key), (3, 2, 0, 3, 3, 0))
                    self.assertEqual(receipt["ready"], 3)
                self.assertEqual(wb.upload, original)
            finally:
                wb.close()

    def test_scope_errors_and_payloads_are_not_reported(self):
        seen = InlineWordUploadPhases("http://127.0.0.1:8765")
        key = "a" * 32
        url = "http://127.0.0.1:8765/api/tasks/" + key + "/files"
        for method, addr in (("GET", url), ("POST", url + "?secret"), ("POST", url.replace("8765", "8766"))):
            seen.request(SimpleNamespace(method=method, url=addr))
        error = Problem(400, "secret")
        def reject(*args):
            raise error
        wb = SimpleNamespace(upload=reject)
        with seen.observe_upload(wb), self.assertRaises(Problem) as caught:
            wb.upload(key, {"secret": "private"})
        self.assertIs(caught.exception, error)
        seen.failed(SimpleNamespace(method="POST", url=url))
        self.assertEqual(seen.counts(key), (0, 0, 1, 1, 0, 1))
        self.assertEqual(seen.counts("b" * 32), (0,) * 6)
        self.assertNotIn("secret", seen.report(key))
        self.assertNotIn(key, seen.report(key))
