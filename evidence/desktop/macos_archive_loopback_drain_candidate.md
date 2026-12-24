# Actual ordinary loopback request drain and child custody (source-only)

This test uses the original ordinary Unix offline `server.serve` with its
private in-process NativeWorkspacePin opt-in and the original ephemeral
`127.0.0.1:0` listener, Workbench/Inbox worker, actual nested reminder
scheduler, AssistantAPI/Store/MarkdownActions and real reverse-order teardown.
There is no public endpoint, provider, user workspace, app route change,
production archive implementation or real user data. It advances the earlier
standalone service-drain witness by using the actual service lifecycle and
native request handler over live loopback HTTP.

At the existing `on_ready` callback the source-only test composes per-instance
methods, like the existing ordinary shutdown review: a Handler subclass
rebinds both `do_GET` and `do_POST`, and holds the real `OrdinaryRequestDrain`
borrow for the entire original serve/reply. `OrdinaryShutdownSignal` is the
one service-owner-thread signal; a request does not join or directly close any
store. The original serve loop returns on the test's service-owner exception;
the same owner seals and waits on the actual drain until all admitted handler
borrows leave. A deliberately delayed actual POST demand creates one durable
reminder through ordinary AssistantAPI, then pauses the real HTTP response.
Shutdown observes CUSTODY_RETAINED, not success. The original response is
released once, never retried, and the real drain observes completion.

The independent real scheduler tick is still in flight after HTTP drain.
The test observes that the actual ordinary `server.serve` teardown clears its
native text lifetime, sets scheduler stop and joins that exact captured
scheduler before invoking its Workbench runtime close. A per-instance test
prelude to the latter stops/joins the actual worker and verifies the real
thread-affine Workbench's separate service-lock remains owned. Only an
explicit synthetic archive request may then enter the original Pin's lease
on that same service-owner thread. Plain ordinary shutdown uses no child.
The prelude maintains an empty actual SQLite write transaction and transfers
one disposable directory capability and fixed synthetic packet via the known
Linux SCM_RIGHTS marker child. B is not exit. Observer deadline remains
sticky unknown; only the actual exclusive child's wait allows lease exit.
Nested socket cleanup cannot skip the actual wait. The prelude returns to
the original Workbench runtime close, and the real remaining ExitStack
closes Markdown, Store, Pin, separate service-lock, and listener. Independent
process probes verify the main database's writer lock while the child holds
the lease and the separate service-lock throughout shutdown until the
original listening socket closes. The actual service owner returns and is
joined; a verified ordinary CLOSED status does not reclassify an unknown
archive receipt as a success.

Two additional actual TCP requests send only their request line before
shutdown. One completes its valid POST headers and body during the held
child after actual request-drain seal; the other does so only after the real
ordinary service and listening socket have closed. Both hit the same sealed
storage admission and close without parsing their application POST data.
The test checks the corresponding database tables remain empty, no duplicate
reminder/alert/operation, and no Markdown artifact or archive file. This is
important because daemon parse-only accepted sockets are **not** counted as
admitted storage borrows; closing the listener does not prove every accepted
connection is already gone. A retained sealed gate prevents their later
storage access. It is storage custody, not a proof of total TCP quiescence.

## Not a product activation

All hooks are confined to this disposable test instance. A temporary method
observer captures the actual scheduler thread and pauses its real tick; the
real server, not the test prelude, owns its stop/join. Closing the Workbench
runtime is split by the test prelude only. Product `server.serve` remains
unchanged and does not install these request gates or child hooks. Its actual
GUI/NativeTextOwner and optional transports/raw references are not migrated;
no all-owner product acceptance follows. This is one-way shutdown, not a
live or resumable online export. A blocked kernel operation, uncaught process
crash, foreign child reaping, partial startup or exceptional product
ExitStack cleanup are not proven safe. The known cooperative process is not a
Darwin signing/peer proof or archive writer. Both ordinary macOS archive read
and write remain disabled.
