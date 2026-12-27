"""The separate owner-local history head must never alter the legacy receipt."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_desktop import AssistantAPI, BASE
from test_task_alerts import running_httpd


class HistoryHeadHTTP(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory(prefix="history-head-")))
        self.service = self.enterContext(running_httpd(tmp / "assistant.sqlite"))
        self.port = self.service.server_port
        self.api = AssistantAPI(self.port)
        self.a, self.b = [self.api.request(BASE + "/threads", {"title": "Same title"}) for _ in range(2)]
        self.path = BASE + "/threads/" + self.a["id"]
        self.other = BASE + "/threads/" + self.b["id"]
        self.epoch = self.api.request(BASE)["memory_create_epoch"]

    def call(self, path, *, method="GET", headers=None):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, path, body="{}" if method == "POST" else None, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.getheader("Cache-Control"), json.loads(response.read())

    def test_exact_legacy_rows_and_empty_or_changed_scoped_head(self):
        self.assertEqual(self.api.request(BASE)["threads"], [self.b, self.a])
        expected = {"thread_id": self.a["id"], "epoch": self.epoch, "last_message_id": None}
        self.assertEqual(self.call(self.path + "/history-head"), (200, "no-store", expected))
        a = self.api.request(self.path, {"text": "Synthetic A only"})["messages"][-1]["id"]
        b = self.api.request(self.other, {"text": "Synthetic B only"})["messages"][-1]["id"]
        before = self.service.assistant.store._db.total_changes
        self.assertEqual(self.call(self.path + "/history-head", headers={"Sec-Fetch-Site": "same-origin"}),
                         (200, "no-store", {**expected, "last_message_id": a}))
        self.assertEqual(self.call(self.other + "/history-head"),
                         (200, "no-store", {**expected, "thread_id": self.b["id"], "last_message_id": b}))
        self.assertEqual(self.service.assistant.store._db.total_changes, before)
        self.assertEqual(self.api.request(BASE)["threads"], [self.b, self.a])

    def test_unsupported_identity_cross_site_and_write_refused(self):
        endpoint = self.path + "/history-head"
        for headers in ({"Origin": "http://127.0.0.1:42"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "none"},
                        {"Host": "example.invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.call(endpoint, headers=headers)[0], 403)
        self.assertEqual(self.call(BASE + "/threads/" + "0" * 32 + "/history-head")[0], 400)
        self.assertEqual(self.call(endpoint + "?unrecognized=1")[0], 400)
        self.assertEqual(self.call(endpoint, method="POST", headers={"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.api.request(BASE)["threads"], [self.b, self.a])
        self.assertEqual(self.api.request(self.path), {"messages": []})


if __name__ == "__main__":
    unittest.main()
