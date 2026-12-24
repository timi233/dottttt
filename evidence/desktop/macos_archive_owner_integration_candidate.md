# Exclusive owner gate witness (Linux source-only, unshipped)

`test_macos_archive_owner_integration_candidate.py` advances the earlier
metadata-only Pin witness: the isolated fixture owns a real `NativeWorkspacePin`,
`AssistantStore` and `NativeTextOwner` from construction. It never returns those
objects, a descriptor, a process handle or a callable archive operation to the
caller. This is cooperative, private test code, not Python process isolation.
It has no import path into an ordinary product UI, service or release bundle.

A short admission state gate covers the actual native text owner's current
profile, prepare/approve/run/invalidate, and shutdown, as well as the one
fixture operation. Exclusive ordinary admission excludes starting archive
custody; custody and shutdown reject all subsequent ordinary calls without
waiting on the real Pin or store locks. Prior native approval is invalidated
before lease acquisition, so it cannot reappear after the fixture operation.
The `run` controls invoke only a denied/revoked offer; every test forbids any
HTTP connection and checks that no native operation or message was inserted.

Unlike the earlier passed-FD metadata-only control, the real unprivileged Linux
child starts with only a Unix socket, receives exactly one CLOEXEC directory
capability via SCM_RIGHTS, checks actual inode/dev/UID/mode, enumerates native
open FDs (including absence of an intentionally inheritable unrelated FD), and
receives one fixed synthetic packet. It does not open directory entries,
read/write any file, transfer workspace content or create an archive. The
receipt byte from the child is distinct from actual child exit: it stays alive
with the directory until the independent fixture rendezvous. Close before
actual marker M/A release is tested by the child returning dedicated status
36 (no rights) or 37 (rights validated, no body). A single nonblocking send is
serialized with the shutdown fence for each rights/body transmission; no
blocking read/wait under that state lock, no retry, no real model or network.

An observer deadline or close during custody makes the receipt and subsequent
status sticky unknown. Child exit (actual exclusive Popen.wait of the known
cooperative subprocess) is required before leaving the real same-worker lease.
Neither socket EOF nor a body receipt proves exit. The Linux fixture never
uses signals or a guessed PID. After terminal lease release, a requested close
executes actual NativeTextOwner.close -> AssistantStore.close ->
NativeWorkspacePin.close in that order. Independent SQLite transactions prove
writer exclusion throughout pending custody, at SQLite close, and release
before Pin close. A close failure is not permission to close remaining owners
or restart. Replacing the workspace path during custody can still yield child
exit 0 but the real Pin is retired and the operation unknown after restoration.

## Limits and product blockers

This is not a general launcher, native helper, export, importer, signer or
authorization. The fixture holds only one actual Store and Pin; today's live
server also has Workbench/Markdown/scheduler, service/background and GUI/model
owners with raw pointer access. The fixture does not retrofit those paths,
prove native owner reference custody in product, or protect against malicious
in-process code, foreign child reaping, process crash/restart, or indefinitely
stalled kernel I/O. A real ordinary admission/close controller must cover all
actual owners, maintain shutdown custody through verified exit, and establish
native pre-execution/peer identity and APFS safety separately. Blocking native
operations do not become bounded merely by the UI state lock. No real archive
writer/reader is enabled; no new Darwin assertion follows from the Linux test.
