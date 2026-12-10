"""Local synthetic-pilot SQLite verifier; does not authenticate live transport."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys


COMMAND_TEXT = "核对三份合成附件，不外发"
FIXTURES = ("dispatch.txt", "stock.csv", "approval.md")


class Mismatch(ValueError):
    pass


def require(condition, check):
    if not condition:
        raise Mismatch(check)


def verify(path, stage, expected_notice=None):
    """Read one stopped, fresh, dedicated pilot DB. Never output content or IDs."""
    path = Path(path).resolve(strict=True)
    require(path.is_file(), "not_file")
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        require(not sidecar.exists() or sidecar.stat().st_size == 0, "active_or_unrecovered_journal")
    fixtures = Path(__file__).with_name("fixtures")
    inputs = [(name, (fixtures / name).read_bytes()) for name in FIXTURES]
    count = 2 if stage == "partial" else 3
    expected = [(name, len(body), hashlib.sha256(body).hexdigest())
                for name, body in inputs[:count]]
    complete = stage != "partial"
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.2) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")

        def get(query):
            return conn.execute(query).fetchall()

        require(get("SELECT expected,instruction FROM feishu_intake_batches")
                == [(3, COMMAND_TEXT)], "isolated_collection")
        require(get("SELECT kind,status,COUNT(*) FROM feishu_intake_messages "
                    "GROUP BY kind,status ORDER BY kind,status")
                == [("begin", "accepted", 1), ("file", "accepted", count)], "unexpected_message_receipt")
        deliveries = get("SELECT COUNT(*),COUNT(DISTINCT message_id) FROM feishu_intake_deliveries")[0]
        require(deliveries[1] == count + 1 and deliveries[0] >= deliveries[1], "event_delivery_count")
        batches = get("SELECT id,expected,state FROM batches")
        require(len(batches) == 1 and batches[0][1:] == (3, "queued" if complete else "collecting"),
                "batch_state_or_count")
        batch_id = batches[0][0]
        require(get("SELECT batch_id, filename,length(content),digest FROM files ORDER BY seq")
                == [(batch_id, *m) for m in expected], "attachment_manifest")
        received = get("SELECT CASE WHEN typeof(content)='blob' AND length(content)<=64 "
                       "THEN content ELSE NULL END FROM files ORDER BY seq")
        require(received == [(body,) for _, body in inputs[:count]], "original_bytes")
        require(get("SELECT batch_id FROM outbox") == ([(batch_id,)] if complete else []), "outbox_count")
        require(get("SELECT id FROM workbench_feishu_jobs") == ([(batch_id,)] if complete else []),
                "workbench_connector_mapping")
        tasks = get("SELECT id,outcome,error,result FROM workbench_tasks")
        alerts = get("SELECT task_id,outcome,state FROM assistant_task_alerts")
        if not complete:
            require(not tasks and not alerts, "early_workbench_result")
        else:
            require(len(tasks) == 1 and tasks[0][:3] == (batch_id, "complete", None),
                    "terminal_result_count")
            result = json.loads(tasks[0][3])
            require(result.get("mode") == "offline" and
                    result.get("files") == [{"filename": name, "sha256": digest}
                                            for name, _, digest in expected], "result_manifest")
            require(alerts == [(batch_id, "complete", expected_notice)], "notification_count_or_state")
        return {"local_checks": "pass", "stage": stage, "ready_files": count,
                "alerts": len(alerts), "live_transport_verified": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path, help="Stopped dedicated synthetic pilot SQLite file")
    p.add_argument("stage", choices=("partial", "complete", "after-read"))
    args = p.parse_args()
    try:
        notice = {"partial": None, "complete": "unread", "after-read": "dismissed"}[args.stage]
        print(json.dumps(verify(args.database, args.stage, notice), sort_keys=True))
    except Mismatch as e:
        print("NO-GO: " + str(e), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, TypeError, ValueError):
        print("NO-GO: invalid_or_unavailable_stopped_pilot_database", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
