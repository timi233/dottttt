"""Exact-resource grants for the optional mobile reader, never a network route."""
import os
import re
import stat

from mobile_gateway_core import MobileGrants
from mobile_projection import MAX_SCAN
from mobile_sessions import MobileSessionStore

_ID = re.compile(r"[0-9a-f]{32}")
_PROPOSAL = re.compile(r"[A-Za-z0-9_-]{43}")
_KINDS = {"thread": _ID, "task": _ID, "proposal": _PROPOSAL}


def _match(pattern, value):
    return type(value) is str and len(value) in (32, 43) and pattern.fullmatch(value) is not None


class MobileGrantStore:
    """Mutations require a trusted local owner; never expose them to the phone."""

    def __init__(self, sessions):
        if type(sessions) is not MobileSessionStore:
            raise ValueError("expected trusted session store")
        f, parent = sessions._path.lstat(), sessions._path.parent.lstat()
        if not stat.S_ISREG(f.st_mode) or not stat.S_ISDIR(parent.st_mode):
            raise ValueError("private regular database required")
        if os.name == "posix" and any(s.st_uid != os.geteuid() or s.st_mode & 0o077 for s in (f, parent)):
            raise ValueError("private regular database required")
        self._sessions, self._workspace = sessions, sessions._scope
        with sessions._tx() as db:
            if not self._bound(db):
                raise ValueError("wrong fixed workspace")
            db.execute("""CREATE TABLE IF NOT EXISTS mobile_object_grant(
                device_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('thread','task','proposal')),
                object_id TEXT NOT NULL CHECK(
                    (kind IN ('thread','task') AND length(object_id)=32)
                    OR (kind='proposal' AND length(object_id)=43)),
                PRIMARY KEY(device_id,kind,object_id)
            ) WITHOUT ROWID""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS mobile_object_grant_cleanup
                AFTER DELETE ON mobile_device BEGIN
                    DELETE FROM mobile_object_grant WHERE device_id=OLD.device_id;
                END""")
            db.execute("""DELETE FROM mobile_object_grant
                          WHERE device_id NOT IN (SELECT device_id FROM mobile_device)""")

    def _bound(self, db):
        row = db.execute("SELECT workspace FROM mobile_meta WHERE one=1").fetchone()
        return row is not None and row[0] == self._workspace

    def _live(self, db, device_id):
        if not self._bound(db):
            return False
        now = self._sessions._checked_time(db)
        return now is not None and db.execute(
            "SELECT 1 FROM mobile_device WHERE device_id=? AND absolute_expires_at>? AND idle_expires_at>?",
            (device_id, now, now)).fetchone() is not None

    def replace(self, device_id, *, thread_ids=frozenset(), task_ids=frozenset(), proposal_ids=frozenset()):
        """Atomically replace a device's grants, only from a local owner action."""
        groups = {"thread": thread_ids, "task": task_ids, "proposal": proposal_ids}
        if not _match(_ID, device_id) or not all(type(ids) is frozenset and len(ids) <= MAX_SCAN
                 and all(_match(_KINDS[k], v) for v in ids) for k, ids in groups.items()):
            return False
        with self._sessions._tx() as db:
            if not self._live(db, device_id):
                return False
            db.execute("DELETE FROM mobile_object_grant WHERE device_id=?", (device_id,))
            db.executemany("INSERT INTO mobile_object_grant VALUES (?,?,?)",
                           ((device_id, k, v) for k, ids in groups.items() for v in ids))
            return True

    def revoke(self, device_id):
        """Clear grants without unpairing the device."""
        if not _match(_ID, device_id):
            return False
        with self._sessions._tx() as db:
            return self._bound(db) and db.execute("DELETE FROM mobile_object_grant WHERE device_id=?",
                                                  (device_id,)).rowcount > 0

    def resolve(self, workspace_scope, device_id):
        """Trusted resolver for an authenticated session, not an authentication API."""
        if type(workspace_scope) is not str or workspace_scope != self._workspace or not _match(_ID, device_id):
            return None
        with self._sessions._tx() as db:
            if not self._live(db, device_id):
                return None
            rows = db.execute("SELECT kind,object_id FROM mobile_object_grant WHERE device_id=? LIMIT ?",
                              (device_id, 3 * MAX_SCAN + 1)).fetchall()
            if len(rows) > 3 * MAX_SCAN:
                return None
            groups = {k: set() for k in _KINDS}
            for k, v in rows:
                if k not in groups or not _match(_KINDS[k], v):
                    return None
                groups[k].add(v)
            if any(len(ids) > MAX_SCAN for ids in groups.values()):
                return None
            return MobileGrants(self._workspace, device_id, *(frozenset(ids) for ids in groups.values()))
