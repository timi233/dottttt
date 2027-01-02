"""The installed smoke observer only. No browser, network, worker or installer."""
from contextlib import contextmanager
from itertools import count
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import Mock, patch

from windows import windows_smoke as smoke


class BrowserError(Exception):
    pass


class BrowserTimeout(BrowserError):
    pass


class FinalAttachmentObserverTests(unittest.TestCase):
    def exercise(self, stop):
        page = Mock()
        listeners = {}
        page.on.side_effect = listeners.__setitem__
        page.remove_listener.side_effect = lambda event, callback: self.assertIs(listeners.pop(event), callback)
        route = "http://127.0.0.1:1/api/tasks/private-task/files"
        selected = NS(method="POST", url=route)
        response = NS(request=selected, url=route, status=422 if stop == "status" else 200)
        other = NS(method="POST", url=route + "?not-the-selected-task")
        poll = NS(method="GET", url="http://127.0.0.1:1/api/tasks")

        @contextmanager
        def receipt(predicate, *, timeout):
            self.assertEqual(timeout, 5000)
            self.assertTrue(predicate(response))
            self.assertFalse(predicate(NS(request=other, url=other.url)))
            yield NS(value=response)
            if stop in ("wait", "failed"):
                raise BrowserTimeout("private timeout detail")

        page.expect_response.side_effect = receipt

        def click():
            listeners["request"](other)
            listeners["requestfinished"](other)
            listeners["request"](selected)
            if stop == "click":
                raise BrowserError("private click detail")
            if stop == "failed":
                listeners["requestfailed"](selected)
            if stop not in ("wait", "failed"):
                listeners["response"](response)
                listeners["requestfinished"](selected)
            if stop == "duplicate":
                duplicate = NS(method="POST", url=route)
                listeners["request"](duplicate)
                listeners["requestfailed"](duplicate)

        click = Mock(side_effect=click)
        pick = Mock(side_effect=BrowserTimeout("private picker detail") if stop == "picker" else None)
        render = Mock()
        if stop == "render":
            render.to_have_text.side_effect = AssertionError("private display detail")

        def after_failure(*args, **kwargs):
            # Post-failure samples can pump callbacks for the exact request or a list poll.
            listeners["response"](response)
            listeners["requestfinished"](selected)
            listeners["request"](poll)
            listeners["response"](NS(request=poll, url=poll.url, status=200))
            return {"batch_id": "private-task", "expected": 3, "ready": 3, "state": "queued"}

        store = Mock(side_effect=after_failure)
        page.locator.return_value.text_content.return_value = "已排队"
        ticks = count(0, 1_000_000)
        shim = NS(Error=BrowserError, TimeoutError=BrowserTimeout, expect=lambda locator: render)
        with patch.dict(sys.modules, {"playwright.sync_api": shim}), patch.object(smoke, "api", store), \
                patch.object(smoke.time, "monotonic_ns", side_effect=lambda: next(ticks)):
            if stop == "success":
                smoke.complete_last_attachment(page, 1, "private-task", pick, click)
                msg = ""
                store.assert_not_called()
                page.locator.return_value.text_content.assert_not_called()
            else:
                with self.assertRaises(AssertionError) as failure:
                    smoke.complete_last_attachment(page, 1, "private-task", pick, click)
                msg = str(failure.exception)
                store.assert_called_once_with(1, "/api/tasks/private-task")
                page.locator.return_value.text_content.assert_called_once_with(timeout=300)
                self.assertIn("polls=0/None;", msg)
                self.assertIn("after_deadline_store=queued/3; after_deadline_display=queued", msg)
                self.assertNotIn("private", msg)
        self.assertFalse(listeners)
        pick.assert_called_once_with()
        self.assertEqual(click.call_count, int(stop != "picker"))
        self.assertEqual(render.to_have_text.call_count, int(stop in ("success", "render", "duplicate")))
        if render.to_have_text.called:
            render.to_have_text.assert_called_once_with("已完成")
        return msg

    def test_picker_timeout(self):
        self.assertIn("stage=picker; error=timeout; posts=0/None", self.exercise("picker"))

    def test_click_error(self):
        self.assertIn("stage=click; error=playwright_error; posts=1/None", self.exercise("click"))

    def test_late_callbacks_do_not_rewrite_receipt_timeout(self):
        msg = self.exercise("wait")
        self.assertIn("stage=receipt_wait; error=timeout; posts=1/None", msg)
        self.assertIn("post:1,headers:None,finished:None,failed:None; gate_exit_ms=2", msg)

    def test_failed_request_is_not_headers_or_completion(self):
        msg = self.exercise("failed")
        self.assertIn("stage=receipt_wait; error=timeout; posts=1/None", msg)
        self.assertIn("post:1,headers:None,finished:None,failed:2; gate_exit_ms=3", msg)

    def test_received_error_status_is_not_render(self):
        self.assertIn("stage=receipt_status; error=assertion; posts=1/422", self.exercise("status"))

    def test_completed_request_but_display_held(self):
        msg = self.exercise("render")
        self.assertIn("stage=render; error=assertion; posts=1/200", msg)
        self.assertIn("post:1,headers:2,finished:3,failed:None; gate_exit_ms=4", msg)

    def test_second_post_not_attributed_to_first(self):
        msg = self.exercise("duplicate")
        self.assertIn("stage=post_count; error=assertion; posts=2/200", msg)
        self.assertIn("post:1,headers:2,finished:3,failed:None; gate_exit_ms=4", msg)

    def test_success_does_not_probe_or_replay(self):
        self.exercise("success")
