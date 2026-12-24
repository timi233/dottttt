# Coherent ordinary reminder/follow-up notifications

Reproduced on exact `aad7e85d863582bdc567c179a08de38774b40c0e`
with a real ordinary loopback service, private SQLite and a controlled
synthetic clock. The overview previously read unread notices before reading
reminders and follow-ups in separate transactions. Hold the first genuine
GET at its existing thread-list read, after its notice read. A second real
GET drives the now-due reminder (or a second genuine POST completes a timed
follow-up). The first GET previously returned a fired plan with no unread
notification, or a completed follow-up with its old unread alert. Both
regressions failed against the original route. This is mixed storage state,
not a missing or duplicated backend timer.

The ordinary overview keeps the existing due `tick()` and every current
query, field, ordering and permission. It now reads local alerts, reminder
plans and follow-ups in **one read-only SQLite transaction**. The individual
list methods continue returning their original projections. File-watch
notices still come from their independent owner; no new write, notification
channel, retry, replay, schedule or acknowledgement is introduced. An older
snapshot can still be delivered later, but its three linked collections are
coherent at a single read instant. This does not make every unrelated
workspace panel one transaction or replace frontend receipt guards.

The actual tests stop the service before a synthetic due time, restart
past that time, observe one unread notice per plan (including same-caption
siblings), complete the exact follow-up, dismiss only the other selected
alert, and restart again to verify durable dismissal and no duplicate or
lost sibling. A separate WAL-mode fixture uses an independent real
AssistantStore connection with zero busy timeout to commit an actual
completion during the first snapshot's held read. The writer succeeds and
the original reader retains the earlier coherent pair, proving this is a
real read snapshot rather than merely reordering calls or acquiring a
writer reservation. All files, clocks and IDs are synthetic; no actual
provider or external communication is used.
