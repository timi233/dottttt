# Actual workspace pin, synthetic owner lease (not installed)

The Linux witness in `test_macos_archive_pin_owner_candidate.py` uses a real
`NativeWorkspacePin` over a disposable fixture. It is not a Mac archive
export, an importer, a general worker runner, an authorization or a launcher.
No model, user data, archive bytes, external service or candidate Mac executable
is used. The known metadata-only fixture receives exactly one directory
capability under the existing control's isolated child protocol.

A worker acquires and **exits the real existing lease on the same worker**,
not by transferring a locked context across threads. UI-facing status and
shutdown operate on a small independent state lock. Busy/closing requests
return refusal or quarantine without waiting for the Pin's held lock.
The fixture does not expose the acquired descriptor or child object to the UI.
The witness checks actual child termination via owned Popen.wait(), not a
status byte, a timeout, stdin EOF or liveness guess. Its deadline is an
observer deadline: once unknown, later successful child exit cannot become a
success receipt. Abnormal exit is unknown. A close request quarantines the
current operation and prevents another start; it never silently closes the
original Pin, releases an outstanding lease, or signals a guessed PID.
A path/identity change detected at lease exit retires the real Pin even if
the path is restored afterward.

The fixture also verifies the ordinary SQLite writer stays locked against an
independent process across the caller deadline and actual child exit, and the
Pin remains owned until the caller closes ordinary SQLite. That matters because
closing a descriptor for a live SQLite inode can discard POSIX record locks.
The worker borrows only the existing directory lease; never a SQLite fd.

## Remaining integration requirements

Today's live Pin has blocking `current()` and `close()` methods.
This witness only uses a test-private nonblocking adapter around its exact
existing guard. A real ownership transfer would need a reviewed API and all
foreground/store/model/shutdown paths to honor it. A raw Pin reference can
still bypass the adapter and block or close incorrectly. The witness returns
“ordinary owner must close after SQLite,” not permission to close the
existing Pin. A real coordinator must stay alive until verified exit;
there is no guarantee of a bounded wait for a blocked kernel operation,
nor crash recovery here.

The proposed native fixture v2 has an opaque, single-owner ticket.
A pending wait must preserve the ticket; only a verified normal or abnormal
exit consumes it. An invalid/busy/error return is not termination. A future
reviewed coordinator must continue holding the directory lease across pending
waits and cannot infer exit from arrival of a transport result. This Linux
witness is a shape/control for that contract, not a call into native Swift or a
proof of Darwin process/code/peer identity. A proper native acceptance must
also cover transfer authorization, helper pre-execution identity, APFS,
sidecars, exact output and post-publication uncertainty; no existing check is
weakened. The product archive route remains hard disabled.
