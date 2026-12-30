"""Controlled browser-event witness for the second synthetic Word preview."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from evidence.browser.word_preview_observation import observe_preview
from test_word_upload_observation import Page


class WordPreviewObservationTest(TestCase):
    def test_stages_filtering_bounds_and_failure_identity(self):
        target = "http://127.0.0.1:49123/api/tasks/private-task/sources/1"
        def req(method, url):
            return SimpleNamespace(method=method, url=url)
        for case in ("no-press-return", "no-request", "pending", "failed", "returned"):
            with self.subTest(case=case):
                page, error = Page(), RuntimeError("synthetic failure")
                seen = []
                with patch("evidence.browser.word_preview_observation.monotonic",
                           side_effect=range(110)), self.assertRaises(RuntimeError) as caught:
                    with observe_preview(page, target) as press_returned:
                        for decoy in (req("GET", target), req("POST", target + "0")):
                            page.emit("request", decoy)
                            page.emit("response", SimpleNamespace(request=decoy))
                            page.emit("requestfinished", decoy)
                        if case not in ("no-press-return", "no-request"):
                            first = req("POST", target)
                            page.emit("request", first)
                            seen.append("request")
                        if case != "no-press-return":
                            press_returned()
                            seen.append("press-returned")
                        if case == "failed":
                            page.emit("requestfailed", first)
                            seen.append("failed")
                        if case == "returned":
                            # Other requests cannot supply phases for the first one.
                            for _ in range(20):
                                another = req("POST", target)
                                page.emit("request", another)
                                page.emit("requestfailed", another)
                            page.emit("response", SimpleNamespace(request=first))
                            page.emit("requestfinished", first)
                            seen.extend(("headers", "finished"))
                        raise error
                self.assertIs(caught.exception, error)
                self.assertEqual(page.handlers, {})
                seen.append("failure-observed")
                marks = ", ".join(f"{s}={1000*i}ms" for i, s in enumerate(seen, 1))
                self.assertEqual(caught.exception.__notes__, [
                    f"Second Word preview (browser events only): {marks}; "
                    f"request-seen={'request' in seen}; duplicate-seen={case == 'returned'}"])

    def test_pass_leaves_no_listeners_and_no_diagnostic_reads(self):
        # No page API other than listener registration/removal is required.
        page = Page()
        page.evaluate = lambda *_: self.fail("observer must not query the page")
        with observe_preview(page, "private") as press_returned:
            press_returned()
        self.assertEqual(page.handlers, {})
