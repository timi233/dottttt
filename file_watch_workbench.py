"""Optional Workbench glue for one explicit, local-only file change rule."""
from datetime import datetime, timezone
import os
import sqlite3
import threading

from file_watch import FileWatch, WATCH_FOLDER, WatchUnavailable


# Two stable observations, separated by this interval, are required for a receipt.
POLL_INTERVAL = 2.0
RECEIPT_PREFIX = "watch:"


class WorkbenchFileWatch:
    def __init__(self, db):
        # Do not resolve symlinks here: the watcher checks the actual workspace
        # path and forbids links, unsafe modes and unsupported filesystems.
        self._watch = FileWatch(os.path.abspath(db))
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._worker = None

    def start(self):
        self._worker = threading.Thread(target=self._run, name="local-file-watch", daemon=True)
        self._worker.start()

    def close(self):
        self._stop.set()
        self._changed.set()
        if self._worker is not None:
            self._worker.join()
        self._watch.close()

    def _run(self):
        while not self._stop.is_set():
            self._changed.clear()
            try:
                active = self._watch.active_rule()
            except (WatchUnavailable, OSError, sqlite3.Error):
                self._changed.wait(POLL_INTERVAL)
                continue
            if self._stop.is_set():
                break
            # With no explicit active rule, do not sample or periodically wake.
            # A UI arm/stop, or shutdown, is the only way to wake this branch.
            if self._changed.wait(POLL_INTERVAL if active else None):
                continue
            if self._stop.is_set():
                break
            try:
                self._watch.poll()
            except (WatchUnavailable, OSError, sqlite3.Error):
                # Leave the durable baseline/receipts intact. Never synthesize
                # a receipt from a missing, unreadable or transiently busy file.
                pass

    def settings(self):
        active = self._watch.active_rule()
        return {"enabled": True, "folder": WATCH_FOLDER,
                "active": {"rule_id": active["rule_id"], "filename": active["filename"]} if active else None}

    def change(self, p):
        try:
            if set(p) == {"action", "receipt_id", "rule_id"} and p["action"] == "inspect":
                return {"receipt": self._watch.unread_source(p["receipt_id"], p["rule_id"])}
            if p == {"action": "prepare"}:
                self._watch.prepare_folder()
                return {"ok": True}
            if (set(p) == {"action", "filename", "confirm"} and
                    p["action"] == "arm" and p["confirm"] is True):
                active = self._watch.arm(p["filename"])
                self._changed.set()
                return {"active": {"rule_id": active["rule_id"], "filename": active["filename"]}}
            if set(p) == {"action", "rule_id"} and p["action"] == "stop":
                if not self._watch.stop(p["rule_id"]):
                    raise ValueError("该监视已停止或不存在，请刷新。")
                self._changed.set()
                return {"ok": True}
        except WatchUnavailable:
            raise ValueError("无法启用文件跟进。请检查私有目录和文件，或先停止现有监视。") from None
        raise ValueError("文件跟进参数无效；启用时须明确确认一个文件名。")

    def alerts(self):
        # Reuse the existing receipt rows rather than copying them into a
        # notification table. A receipt is itself the durable unread event.
        return [{"id": RECEIPT_PREFIX + r["receipt_id"], "kind": "file-watch", "state": "unread",
                 "rule_id": r["rule_id"], "text": f"监视的本机文件已更新（第 {r['revision']} 次）。",
                 "created_at": datetime.fromtimestamp(r["observed_ns"] / 1e9, timezone.utc)
                                 .isoformat(timespec="microseconds")}
                for r in self._watch.list_receipts(limit=100)]

    def dismiss(self, alert_id):
        return self._watch.ack(alert_id.removeprefix(RECEIPT_PREFIX))
