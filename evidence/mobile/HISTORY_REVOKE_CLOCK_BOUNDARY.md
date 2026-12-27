# Exact live history revoke across a wall-clock second

R74 Arch source job 161049019627 reported failure in the two-client
acceptance at the explicit history revoke (returned False). The hosted
failure supplies no timing or app-lock diagnostic; its precise cause
remains unknown. Do not reinterpret that failed runner as a pass.

One real defect producing this symptom was isolated on the exact R75
base `24204809e418bd5c2e7abfe4a9d827068ef59f3f`. In the existing
`HistoryViewControls._change`, both share and revoke required the
clock to stay in exactly the same Unix second between credential
admission and the final decision. A forward second crossing can leave
a still-live, confirmed, exact reviewed grant unexpectedly unchanged.

In a disposable isolated Linux loopback network namespace, the test
used the ordinary desktop HTTP service, actual first-party TLS listener,
SQLite pairing/session/profile and one verified synthetic ordinary
chat entry. It scripted only the session clock source for the two reads
inside the exact revoke: N and N+1, with the first grant still live
and otherwise current. The baseline returned False and the actual
handset read of the old proof still returned HTTP 200 with synthetic text
(1.224 seconds). This is deterministic evidence of an ineffective
owner withdrawal in that condition, not evidence that the same condition
occurred on the hosted Arch job.

The narrow change keeps the existing same-second condition for new
grants. Under the original workspace lock and SQLite transaction, a
confirmed withdrawal of the exact displayed, currently shared grant
rechecks the durable clock floor, exact session digest and revision,
actual current grant expiry and monotonic deadline, and live owner. It
then uses the existing revision rotation and removes only that grant.
No grant is extended or created on revoke; no timeout/retry, trust or
transport admission rule is changed. Backwards clock, elapsed grant or
stale native view remains refused.

The positive candidate suite comprised the deterministic boundary,
the original reported two-client acceptance, and four directly related
regression tests for cross-device/generation revoke, expiry, changed
source and revoke before actual TLS egress (6/6 in 3.626 seconds).
The new regression also verifies rollback, refusal to open a fresh
grant across a clock second, stale first-generation revoke, and expiry
during a revoke. It checks the committed clock floor before a phone
read can advance it, and verifies no synthetic provider request; the
final strengthened boundary test alone passed in 1.224 seconds.

```sh
python -B -m unittest -v test_mobile_history_revoke_clock
```

These are local synthetic transports, not real phone or hosted Arch
retest evidence. The first-party history route remains explicit opt-in,
and no user device, model, deployment or external network is involved.
