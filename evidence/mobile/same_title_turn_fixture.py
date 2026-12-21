"""Witness a late phone reply and a newer desktop message by exact thread ID.

Both entry points use one ordinary disposable owner's store, real loopback
HTTP(S) and a synthetic provider. The browser and wire arms share this oracle.
A denied stale operation is not a claim that its device was revoked. This is
not Safari, an installed desktop authorization, a real handset or inference.
"""
from contextlib import closing
from queue import Queue
from threading import Event
import sqlite3
from uuid import UUID

from test_mobile_local_provider_composed import _synthetic_provider


TITLE = "同名周末计划"
PHONE = "周日去哪儿？手机上的合成问题。"
LOCAL = "改成周六。电脑上的合成问题。"
PHONE_REPLY = "手机这条的答复：星期日去湖边。"
LOCAL_REPLY = "电脑这条的答复：改在星期六。"


def exercise(test, desktop, base, *, same_thread, interact):
    entered, release = Event(), Event()

    def respond(body):
        prompt = body["messages"][-1]["content"]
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
                    test.assertTrue(entered.wait(5), "original phone question did not reach the provider")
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
