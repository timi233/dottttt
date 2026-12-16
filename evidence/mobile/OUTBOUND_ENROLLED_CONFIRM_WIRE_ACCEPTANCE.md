# Independent wire acceptance: enrolled pairing CONFIRM

Run from an approved exact source checkout on Linux. The fixture generates its
own short-lived synthetic certificate chains, private SQLite files and TCP
listener. It requires an isolated network namespace with only software
loopback, and does not use a browser/profile, physical phone, external service,
model or download.

```sh
PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)" \
  timeout -k 5s 65s unshare -Urn sh -ec '
  python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
  exec /usr/bin/python3 -B evidence/mobile/run_enrolled_pairing_confirm_wire.py'
```

The script uses the real product listener, HTTP parsing, fresh mutual TLS,
native comparison approval, transaction, and enrollment revocation:

- **Lost CONFIRM result after commit:** A separate read-only SQLite connection
  verifies that the active row and exact binding are already committed at first
  output. The test then shuts down that real TLS socket before sending the
  response. The listener records an unconfirmed handoff, not an uncommitted
  pairing. A new exact enrolled request recovers the same receipt. The device
  row and its expiry remain unchanged, with one observed INSERT total. This is
  an intentional loss *before the kernel accepts the response*, not a claim
  about packet loss after successful send.
- **Overlapping exact clients:** Two real TCP connections are both established
  before their independent TLS handshakes. The serial product listener returns
  the same exact receipt twice without a second INSERT or renewal. An incorrect
  attempt, cookie or different same-issuer handset leaf cannot activate the
  pending candidate. The wrong leaf and attempt also cannot recover a lost
  confirmation.
- **Revocation races:** The observer pauses an actual parsed, authenticated
  request immediately before its native phase; it does not substitute for the
  durable take. Committing handset revocation before MUTATION prevents any
  active INSERT. Committing desktop revocation after MUTATION's real commit
  but before FINALIZATION prevents every response byte. The native receipt
  distinguishes historical commit from current delivery. In both cases a fresh
  same-leaf replay within the old authority fails, and exact close clears the
  candidate/device. This does not claim a byte can be retracted after a
  successful socket handoff.

No stock or enrolled chat route is enabled by this listener. Its SQLite store
is dedicated and must not be passed to a separate chat adapter. Successful
CONFIRM is a local enrolled pairing milestone only, not an app send/reply grant,
a test of a physical device, an end-to-end network trial or release approval.
