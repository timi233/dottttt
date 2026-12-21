# Standalone local chat-backup view

No app entry point creates this view. A trusted local owner can give
`BackupChatFlow` one approved candidate leaf with `offer(leaf)`. This
only changes the label. The catalog button confirms reading this backup's
bounded title/count list; no messages load before an exact row is confirmed.
Same-title rows carry separate ordinals and the exact original IDs. An empty
catalog and a bounded recent page are distinct states. The existing Tk
`BackupChatDialog` opens only the selected conversation as disabled text with
“只读，未恢复”; its close/back actions never perform a recovery.

The caller injects `read_catalog(leaf, *, confirmed, done)` and
`read_chat(catalog, thread_id, *, confirmed, done)`. These callbacks initiate
a bounded trusted local request and deliver the corresponding result once on
the Tk owner thread with `done(result)`, or `done(None)` on failure. The Tk
scheduler starts the request on idle; it does **not** make blocking I/O safe.
A production adapter must keep native reads off the UI thread, bound and
cancel its work, and route results to the original completion. A source-only bridge now exists (see below); the view alone
creates no adapter or worker. There is still no launcher wiring, filesystem
picker, or native end-to-end backup reading proof. Never relabel callbacks with another source or accept
external receipts. The view reuses the exact catalog object for the exact
selected ID; the future production adapter must retain the native
snapshot binding verification at reveal.

A new offer, close, or failed verification clears the open preview, drops
the catalog and revokes outstanding receipts. Late or repeated receipts
cannot open a dialog even if the replacement catalog contains the same IDs.
A failed reveal clears the catalog and requires fresh explicit consent.
No disk writes, export, recovery, network, service, or model call is added.

With a disposable Tk display run
`python -B -m unittest evidence.desktop.test_ordinary_backup_chat_flow`.
Tests use only injected synthetic rows and callback delivery.

## Optional standalone provider bridge (not the installed application)

`create_standalone_preview(parent, executor)` borrows a trusted, dedicated
local thread executor. Construct and retire the view on its Tk owner thread.
The adapter does not create threads, run the executor's shutdown, or start a
read merely because the view opens or is offered a leaf. Pass injected readers
for tests; the default operations are the same checked catalog and
single-selection projection and are only invoked with explicit consent.
Only the last catalog actually presented through this adapter is eligible for
a chat read. A Tk-owner timer polls a Future; the worker sees only validated
arguments, a reader and an inert result slot, never a Tk widget or callback.
Use a concurrently executing non-blocking executor, not inline/GUI dispatch.

At most one future is submitted. Replacing the selection cancels queued work,
invalidates the previous result slot immediately, and allows only one *new*
explicit request to wait outside the executor while a retired read drains.
An active native call cannot be safely killed. It may finish in the caller's
pool after the window closes; the result is discarded and no UI timer remains.
For each consent, delayed submission/delivery is refused at the next Tk tick
after two read budgets plus one second; expiry does not extend a native deadline
or prove any OS resource has already closed. No retries, fallback, restore,
new permission, or disk writes. The application owner must define executor
lifetime/clean shutdown separately before any real installer integration.
