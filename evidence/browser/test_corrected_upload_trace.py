from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase

from evidence.browser.corrected_upload_trace import check_corrected_upload


class Events(dict):
    def on(self, name, callback):
        self[name] = callback

    def remove_listener(self, name, callback):
        assert self.pop(name) is callback


class Request:
    def __init__(self, method, url):
        self.method, self.url = method, url


class CorrectedUploadTraceTests(TestCase):
    def test_failed_assertion_is_same_object_and_only_bounded_redacted_events_are_added(self):
        page, url = Events(), "/private/task-key/files"
        failure, calls, now = AssertionError("original 5000ms gate"), [], [20.]
        def click():
            calls.append("click")
            for wrong in (Request("GET", url), Request("POST", "/private/other")):
                page["request"](wrong)
                page["response"](SimpleNamespace(request=wrong))
            reqs = [Request("POST", url) for _ in range(4)]
            for i, req in enumerate(reqs):
                now[0] = 20.1 + i
                page["request"](req)
                if i < 2:
                    page["response"](SimpleNamespace(request=req))
                    page["requestfinished"](req)
            # Even duplicate delivery cannot grow a row.
            for _ in range(20):
                page["requestfinished"](reqs[1])
        def assert_notice():
            calls.append("assert")
            now[0] += 5
            raise failure
        with self.assertRaises(AssertionError) as caught:
            check_corrected_upload(page, url, click, assert_notice, clock=lambda: now[0])
        self.assertIs(caught.exception, failure)
        self.assertEqual(calls, ["click", "assert"])
        self.assertEqual(page, {})
        self.assertEqual(failure.__notes__, [
            "Corrected upload (browser events only; no server/commit conclusion): "
            "assertion-start=3100ms; failure-observed=8100ms; "
            "upload-1[requested=100ms,headers=100ms,finished=100ms]; "
            "upload-2[requested=1100ms,headers=1100ms,finished=1100ms]; "
            "upload-3[requested=2100ms]"])

    def test_browser_failure_during_assertion_is_not_treated_as_a_durable_result(self):
        page, url, now = Events(), "/private/path", [5.]
        req = Request("POST", url)
        failure = AssertionError("gate")
        def assertion():
            now[0] += .1
            page["request"](req)
            now[0] += .4
            page["requestfailed"](req)
            now[0] += 4.5
            raise failure
        with self.assertRaises(AssertionError):
            check_corrected_upload(page, url, lambda: None, assertion, clock=lambda: now[0])
        self.assertEqual(failure.__notes__, [
            "Corrected upload (browser events only; no server/commit conclusion): "
            "assertion-start=0ms; failure-observed=5000ms; upload-1[requested=100ms,failed=500ms]"])

    def test_green_is_silent_and_click_error_is_not_a_receipt_failure(self):
        page, calls = Events(), []
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            check_corrected_upload(page, "/hidden", lambda: calls.append("click"), lambda: calls.append("assert"))
        self.assertEqual((calls, out.getvalue(), err.getvalue(), page), (["click", "assert"], "", "", {}))
        problem = AssertionError("click itself failed")
        def bad_click():
            raise problem
        with self.assertRaises(AssertionError) as caught:
            check_corrected_upload(page, "/hidden", bad_click, lambda: self.fail("must not start assertion"))
        self.assertIs(caught.exception, problem)
        self.assertFalse(hasattr(problem, "__notes__"))
        self.assertEqual(page, {})
