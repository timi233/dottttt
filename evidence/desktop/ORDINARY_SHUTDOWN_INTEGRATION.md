# Ordinary shutdown end-to-end candidate

The default Windows launcher remains unchanged. There is no CLI, environment,
HTTP or installation switch for this candidate. In synthetic tests only,
create `Backend(..., _ordinary_shutdown=True)`, start it normally, and pass
its owner-created `ordinary_shutdown_signal` to `run_gui(..., _ordinary_shutdown=...)`.
The candidate requires ordinary offline mode, with no native direct preview,
pairing, outbound path, file watching, or model settings.

The existing foreground/main-close distinction remains: closing the assistant
hides it and leaves the service running. Explicit Exit signals once. The same
loopback accept loop stops on its owner, waits for admitted handlers under
bounded observations, and uses the existing worker/scheduler/store teardown.
An outer close only asks that same owner to stop; it never forces release.
Only verified SQLite, worker and listener closure produces the terminal UI
receipt. No operation is sent again, and the receipt does not mark queued
work as completed.

This is not safe to turn on for the shipping window yet. The existing handler
can wait a long time on a body or a response socket while it holds its borrow;
the candidate deliberately retains custody instead of closing underneath it.
Before defaulting to this path, bound that boundary or move acquisition to
the actual store-use span without changing request/receipt semantics, and
cover unexpected GUI loss and the existing ordinary direct-preview path.
Native first-open DACL, actual user-profile Windows evidence, and release
acceptance remain separate.
