"""Witness a late phone reply and a newer desktop message by exact thread ID.

Both entry points use one ordinary disposable owner's store, real loopback
HTTP(S) and a synthetic provider. The browser and wire arms share this oracle.
A denied stale operation is not a claim that its device was revoked. This is
not Safari, an installed desktop authorization, a real handset or inference.
"""
from contextlib import closing, contextmanager
from queue import Queue
from threading import Event, Lock
import sqlite3
from unittest.mock import patch
from uuid import UUID

from mobile_first_party_chat import SEND_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE

from test_mobile_local_provider_composed import _synthetic_provider


TITLE = "同名周末计划"
PHONE = "周日去哪儿？手机上的合成问题。"
LOCAL = "改成周六。电脑上的合成问题。"
PHONE_REPLY = "手机这条的答复：星期日去湖边。"
LOCAL_REPLY = "电脑这条的答复：改在星期六。"


class PhoneSubmitObservations:
    """First submit after pairing; a missing sync-browser event proves no absence.
    Only fixed labels and saturated counts are retained; no request is issued.
    """
    def __init__(self):
        self._lock = Lock()
        self._counts = {}

    def _record(self, key):
        with self._lock:
            self._counts[key] = min(2, self._counts.get(key, 0) + 1)

    def browser_send(self):
        self._record("browser-send-observed")

    def provider(self, expected):
        self._record("provider-expected" if expected else "provider-other")

    @contextmanager
    def observe(self, adapter):
        original = adapter.reply

        def observed(**kw):
            phase = {BOOTSTRAP_ROUTE: "host-bootstrap", SEND_ROUTE: "host-send"}.get(kw.get("raw_target"))
            if phase is None:
                return original(**kw)
            self._record(phase + "-entered")
            try:
                result = original(**kw)
            except Exception:
                self._record(phase + "-raised")
                raise
            status = "200" if result.status == 200 else "403" if result.status == 403 else "other"
            self._record(phase + "-" + status)
            return result

        with patch.object(adapter, "reply", new=observed):
            yield

    def snapshot(self):
        with self._lock:
            return ",".join(f"{key}:{'2+' if total == 2 else '1'}"
                            for key, total in sorted(self._counts.items())) or "none"


def exercise(test, desktop, base, *, same_thread, interact, stages=None):
    entered, release = Event(), Event()

    def respond(body):
        prompt = body["messages"][-1]["content"]
        if stages is not None:
            stages.provider(prompt == PHONE)
        if prompt == PHONE:
            entered.set()
            return 200 if release.wait(7) else 503
        return 200 if prompt == LOCAL else 400

    def answer(body):
        return {PHONE: PHONE_REPLY, LOCAL: LOCAL_REPLY}[body["messages"][-1]["content"]]

    # Two fresh same-title threads created through the ordinary desktop API.
    with test.running() as setup:
        def create():
            code, body = desktop(setup.server_port, base, {"title": TITLE})
            test.assertEqual((code, body["title"]), (200, TITLE))
            return body["id"]
        chosen, decoy = create(), create()
    test.assertNotEqual(chosen, decoy)
    test.shared = chosen
    target = chosen if same_thread else decoy
    expected_a = [("user", PHONE)] + ([("user", LOCAL), ("assistant", LOCAL_REPLY)]
                                      if same_thread else [("assistant", PHONE_REPLY)])
    expected_b = [] if same_thread else [("user", LOCAL), ("assistant", LOCAL_REPLY)]

    with _synthetic_provider(respond, answer=answer) as (port, calls):
        ready = Queue(1)
        with test.running(port, test.config(ready)) as service:
            host = ready.get(timeout=5)

            def speak_from_desktop():
                try:
                    if not entered.wait(5):
                        sample = "; observed=" + stages.snapshot() if stages is not None else ""
                        test.fail("original phone question did not reach the provider; desktop-post=not-started" + sample)
                    code, body = desktop(service.server_port, base + "/" + target, {"text": LOCAL})
                    test.assertEqual(code, 200)
                    test.assertEqual([(r["role"], r["text"]) for r in body["messages"]],
                                     [("user", LOCAL), ("assistant", LOCAL_REPLY)])
                finally:
                    release.set()

            try:
                operation = interact(host, speak_from_desktop, same_thread)
            finally:
                release.set()
            test.assertEqual(str(UUID(operation)), operation)
            for key, expected in ((chosen, expected_a), (decoy, expected_b)):
                code, data = desktop(service.server_port, base + "/" + key)
                test.assertEqual(code, 200)
                test.assertEqual([(r["role"], r["text"]) for r in data["messages"]], expected)
        test.assertEqual([(path, body["messages"][1:]) for path, body in calls()], [
            ("/v1/chat/completions", [{"role": "user", "content": PHONE}]),
            ("/v1/chat/completions", [{"role": "user", "content": LOCAL}])])

    # New read-only SQLite connection after the listener and store are closed.
    with closing(sqlite3.connect(test.db.as_uri() + "?mode=ro", uri=True)) as db:
        for key, expected in ((chosen, expected_a), (decoy, expected_b)):
            test.assertEqual(db.execute("SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid",
                                        (key,)).fetchall(), expected)
        test.assertEqual(db.execute("""SELECT t.id,t.thread_id,t.state,t.attempts,m.text
            FROM assistant_mobile_turn_origins o JOIN assistant_turn_operations t ON t.id=o.operation_id
            LEFT JOIN assistant_messages m ON t.assistant_message_id=m.id""").fetchall(), [
                (operation, chosen, "superseded" if same_thread else "complete",
                 1, None if same_thread else PHONE_REPLY)])
