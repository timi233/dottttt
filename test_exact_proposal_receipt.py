"""Read an original approval or rejection after the recent-proposal window moves."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_proposal_http import BASE, local_app, request


class ExactDecisionReceipt(unittest.TestCase):
    def test_approved_and_rejected_same_caption_survive_restart_and_overflow(self):
        def call(port, path, body=None, status=200):
            code, record = request(port, path, body)
            self.assertEqual(code, status, record)
            return record

        with TemporaryDirectory() as folder:
            db = Path(folder) / "app.sqlite"
            with local_app(db) as port:
                def new_thread():
                    owner = call(port, BASE + "/threads", {"title":"合成同名"})["id"]
                    return BASE + "/threads/" + owner + "/proposals"
                first, second = new_thread(), new_thread()
                draft = {"text":"记个跟进：合成核对；下一步整理样本", "timezone":"+08:00"}
                confirmed, rejected = [call(port, first, draft)["proposal"] for _ in range(2)]
                decoy = call(port, second, draft)["proposal"]
                decided = []
                for record, choice in zip((confirmed, rejected), ("approve", "reject")):
                    decided.append(call(port, first, {"id":record["id"], "decision":choice})["proposal"])
                for _ in range(50):
                    call(port, first, draft)
                recent = call(port, first)["proposals"]
                self.assertEqual(len(recent), 50)
                self.assertTrue({confirmed["id"], rejected["id"]}.isdisjoint(r["id"] for r in recent))

            with local_app(db) as port:
                for record in decided:
                    exact = first + "/" + record["id"]
                    self.assertEqual(call(port, exact), {"proposal":record})
                    self.assertEqual(call(port, exact), {"proposal":record})
                    call(port, second + "/" + record["id"], status=400)
                    call(port, exact[:-1], status=400)
                    call(port, exact, {"id":record["id"],"decision":"approve"}, status=400)
                self.assertEqual(call(port, second + "/" + decoy["id"]), {"proposal":decoy})
                self.assertEqual([r["state"] for r in decided], ["approved", "rejected"])
                [item] = call(port, BASE)["followups"]
                self.assertEqual(item["id"], decided[0]["receipt"]["target_id"])
                self.assertIsNone(decided[1]["receipt"]["target_id"])
                self.assertEqual(call(port, BASE)["reminders"], [])
