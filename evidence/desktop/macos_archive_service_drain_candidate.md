# One-way service drain and retained child custody (Linux source-only)

This witness extends the earlier isolated Pin/NativeTextOwner experiment to a
separate disposable **real Workbench, Inbox, AssistantStore and MarkdownActions**
with an actual Workbench worker and real reminder tick transactions. It reuses
only the R37 known synthetic socket child protocol. There is no server
listener, HTTP transport, real model, ordinary GUI, user data, archive writer,
Mac helper or publication. The reminder worker reproduces the nested server
scheduler loop and invokes real `AssistantStore.tick`; it is not an execution
of the ordinary server's inaccessible nested callback.

## Observed dependency ordering

* The actual service owner creates Workbench (including its independently
  locked `.service-lock` SQLite connection), Pin, Store and Markdown in the
  same order as ordinary startup. Workbench's service-lock SQLite connection
  is thread-affine (default `check_same_thread=True`), so it cannot simply be
  closed by the arbitrary asynchronous closer used in the narrower fixture.
  This one service-coordinator thread owns construction, archive lease and
  final ordered closure. No raw owning object is returned to a caller.
* An admission gate prevents new fixture calls, but does not assume existing
  calls are finished. Real held `MarkdownActions.propose` returns its actual
  pending preview before admission drains. Only then are the Workbench and
  reminder stop events set; the service **joins both actual threads**, rather
  than treating stop requests as completion. The test releases the actual
  pending reminder tick and Workbench process separately and observes that no
  child starts while either remains active.
* Only after that quiescence does the same coordinator acquire the real Pin
  directory lease, maintain an empty actual write transaction on Store and
  transfer one directory FD plus exact constant synthetic packet to the known
  child. The real B marker leaves the child holding its descriptor. Ordinary
  calls remain fenced, including read/profile, preview, reminder scheduling,
  new task and receipt read. Close returns pending; observer timeout is sticky
  unknown. Both main SQLite writer and separate service-lock stay BUSY to
  independent processes. No inferred exit from marker/EOF; wait on the actual
  exclusive cooperative child, exiting the same Pin context afterward. A
  shutdown request before archive admission cancels the unstarted child; a
  close that wins the frame gate prevents any later rights/body transmission.
  This does not revoke earlier frames or promise an already-admitted empty
  child's launch is atomic with a close request.
* After verified child exit and lease release, roll back the empty test
  transaction and perform the actual Workbench runtime (worker/db/Inbox),
  Markdown, Store, Pin, and separate service-lock closures in that order, on
  the creator thread. The independent service-lock probe remains BUSY before
  each actual close, including Pin, then becomes available after final close.
  A failed close is not a success or a reason to release the remaining owners.

The real Workbench stop flag can leave an in-progress task in `running` even
after its worker returns. This is thread quiescence, **not** a guarantee that
all queued/in-progress work receives a successful terminal result. The test
verifies that no result or success alert was invented and that a genuine
Workbench constructor on the same private DB later marks that task interrupted
(`failed`), without starting a worker or replaying the task. A separately
completed ordinary task and fired reminder preserve their original actual
result/alert; the Markdown preview remains pending (no artifact). A reminder
tick already in flight can commit before the drain. Tests check exact durable
rows, no duplicate reminder/task alert, no model/HTTP request, and no archive
file.

## Explicit limits

This is intentionally a **one-way** stop-and-close protocol for a new
fixture-owned workspace. It does not restart the ordinary service after the
archive operation or claim safe online export. The actual product retains raw
HTTP/GUI/NativeTextOwner, attachment and other owners, and its own service
lifetime; those are not migrated by this test. NativeTextOwner gates were
separately tested in R37, not as an integrated GUI in this fixture. Creating an
actual service coordinator must also account for handler/request lifetimes,
all optional transports, model workers, thread-affine objects and failure
recovery. No general Python reference isolation, kernel wait bound, foreign
child reaping or process-crash recovery is proved. The ordinary macOS archive
reader and writer remain disabled; no Linux result is Mac native evidence.
