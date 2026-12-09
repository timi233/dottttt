"""Offline acceptance demo: three deliveries, one replay, one restart, one manifest."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from inbox import Inbox


SCOPE = ("demo-channel", "demo-account", "demo-chat", "", "demo-sender")
FIXTURES = (
    ("evt-1", "north.json", b'{"region":"North","units":12}'),
    ("evt-2", "south.json", b'{"region":"South","units":5}'),
    ("evt-3", "west.json", b'{"region":"West","units":7}'),
)


def run_demo():
    with TemporaryDirectory(prefix="attachment-batch-") as directory:
        path = Path(directory) / "demo.sqlite"
        box = Inbox(path)
        try:
            batch_id = box.begin(SCOPE, "Combine the three regional unit counts.", expected=3)
            box.receive(SCOPE, *FIXTURES[0])
            box.receive(SCOPE, *FIXTURES[0])  # Simulate at-least-once delivery.
            box.receive(SCOPE, *FIXTURES[1])
            before_restart = box.status(SCOPE, batch_id)["ready"]
            assert before_restart == 2 and not box.jobs()
        finally:
            box.close()

        box = Inbox(path)
        try:
            box.receive(SCOPE, *FIXTURES[2])
            box.start(SCOPE, batch_id)  # Retry after automatic queueing.
            jobs = box.jobs()
            assert len(jobs) == 1
            job = jobs[0]
            evidence = []
            for item in job["files"]:
                raw = box.read_bytes(SCOPE, job["batch_id"], item["event_id"])
                assert sha256(raw).hexdigest() == item["sha256"]
                record = json.loads(raw)
                evidence.append({**item, "region": record["region"], "units": record["units"]})
            total = sum(item["units"] for item in evidence)
            assert total == 24 and [r["filename"] for r in evidence] == [r[1] for r in FIXTURES]
            return {"demo": "synthetic/offline", "ready_before_restart": before_restart,
                    "event_deliveries": 4, "unique_files": len(evidence), "jobs": len(jobs),
                    "batch_id": batch_id, "instruction": job["instruction"],
                    "evidence": evidence, "total_units": total}
        finally:
            box.close()


if __name__ == "__main__":
    print(json.dumps(run_demo(), ensure_ascii=False, indent=2))
