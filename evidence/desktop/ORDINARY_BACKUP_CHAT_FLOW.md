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
cancel its work, and route results to the original completion. No such
adapter, I/O worker, launcher wiring, filesystem picker, or real backup
read is included. Never relabel callbacks with another source or accept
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
