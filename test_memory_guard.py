"""First-party memory writes compare what the owner actually reviewed."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from assistant_api import AssistantAPI, ROOT
from assistant_desktop import AssistantAPI as Client
from assistant_store import AssistantStore, MEMORY_CHANGED, memory_match
from desktop import ClientError
from test_task_alerts import running_service


NOTES = ROOT + "/memory"
OLD = "记忆[饮品偏好]：柠檬🍋"
NEW = "记忆[饮品偏好]：茶"
DRAFT = "记忆[饮品偏好]：咖啡"


def guard(row):
    digest = sha256((row["id"] + "\0" + row["text"]).encode("utf-8")).hexdigest()
    return {"id": row["id"], "if_match": digest}


class GuardedMemory(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "notes.sqlite"

    def test_malformed_and_cross_record_guards_never_downgrade(self):
        store = self.enterContext(closing(AssistantStore(self.db)))
        api = AssistantAPI(store)
        item = store.save_memory(OLD)
        other = store.save_memory(OLD)
        original = store.memory()
        for bad in (None, True, 12, [], {}, "", " " * 64, "x" * 64, "0" * 63,
                    guard(other)["if_match"], guard(item)["if_match"] + "\n",
                    memory_match(item["id"], OLD + " ")):
            for change in ({"text": NEW}, {"delete": True}):
                with self.subTest(bad=bad, change=change), self.assertRaises(ValueError):
                    api.handle("POST", NOTES, {"id": item["id"], "if_match": bad, **change})
        for extra in ({"text": NEW, "delete": True}, {"delete": 1}, {"lookup": "饮品偏好"}):
            with self.assertRaises(ValueError):
                api.handle("POST", NOTES, {**guard(item), **extra})
        self.assertEqual(store.memory(), original)

    def test_two_writers_one_snapshot_only_one_commit(self):
        a, b = [self.enterContext(closing(AssistantStore(self.db))) for _ in range(2)]
        for change in ({"text": DRAFT}, {"delete": True}):
            original = a.save_memory(OLD)
            sync = Barrier(2, timeout=5)

            def submit(store, change):
                payload = {**guard(store.memory()[0]), **change}
                sync.wait()
                try:
                    return AssistantAPI(store).handle("POST", NOTES, payload)
                except ValueError as exc:
                    self.assertEqual(str(exc), MEMORY_CHANGED)
                    return None

            with ThreadPoolExecutor(2) as pool:
                requests = [pool.submit(submit, a, {"text": NEW}), pool.submit(submit, b, change)]
                committed, = [r for f in requests if (r := f.result(timeout=10)) is not None]
            rows = [r for r in b.memory() if r["id"] == original["id"]]
            self.assertEqual(rows, [] if committed == {"ok": True} else [committed])

    def test_stale_edit_delete_refresh_and_reopen(self):
        with running_service(self.db) as port:
            first, second = Client(port), Client(port)
            keep = first.request(NOTES, {"text": "Keep"})
            old = first.request(NOTES, {"text": OLD})
            self.assertEqual(second.request(ROOT)["memory"], [old, keep])
            new = first.request(NOTES, {**guard(old), "text": NEW})
            for change in ({"text": DRAFT}, {"delete": True}):
                with self.assertRaises(ClientError) as caught:
                    second.request(NOTES, {**guard(old), **change})
                self.assertEqual(str(caught.exception), MEMORY_CHANGED)
            self.assertEqual(first.request(ROOT)["memory"], [new, keep])

        with running_service(self.db) as port:
            owner = Client(port)
            fresh, other = owner.request(ROOT)["memory"]
            self.assertEqual((fresh, other), (new, keep))
            self.assertEqual(owner.request(NOTES, {"lookup": "饮品偏好"})["value"], "茶")
            edited = owner.request(NOTES, {**guard(fresh), "text": DRAFT})
            self.assertEqual(owner.request(NOTES, {**guard(edited), "delete": True}), {"ok": True})
            with self.assertRaisesRegex(ClientError, "已变更或删除"):
                owner.request(NOTES, {**guard(edited), "text": OLD})
            self.assertEqual(owner.request(NOTES, {"lookup": "饮品偏好"})["state"], "absent")

        with running_service(self.db) as port:
            self.assertEqual(Client(port).request(ROOT)["memory"], [keep])


if __name__ == "__main__":
    unittest.main()
