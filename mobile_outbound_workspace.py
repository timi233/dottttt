"""Private local workspace selection for the trusted desktop outbound launch.

This selects a local file and one thread; it does not enroll a device, check
reachability, read SQLite, create credentials, or authorize sending.
"""
from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path

from mobile_desktop_phone_setup import _LocalPaths, _identity


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _LocalOutboundWorkspace:
    db: Path
    file_id: tuple
    directory_id: tuple
    thread_id: str
    workspace: str
    peer: object
    endpoint: str

    def matches_launch(self, launch):
        return (self.workspace == launch.workspace and self.peer is launch.peer
                and self.endpoint == launch.coordinator)

    def matches_file(self, db, *, verify_private):
        try:
            if os.path.normcase(os.fspath(db)) != os.path.normcase(str(self.db)):
                return False
            if verify_private:
                path, file_id, directory_id = _private_file(db)
                return (path == self.db and file_id == self.file_id and directory_id == self.directory_id)
            # Cheap per-renewal/runtime check. The desktop only uses its
            # already-open stores; never follow a new path on file replacement.
            return (_identity(self.db.lstat()) == self.file_id
                    and _identity(self.db.parent.lstat()) == self.directory_id)
        except (OSError, RuntimeError, TypeError, ValueError):
            return False


def _private_file(db):
    with ExitStack() as held:
        paths = _LocalPaths(held)
        path, info = paths.check(db, private=True)
        _, directory = paths.check(path.parent, directory=True, private=True)
        return path, _identity(info), _identity(directory)
