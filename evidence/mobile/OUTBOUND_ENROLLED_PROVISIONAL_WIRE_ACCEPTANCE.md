# Enrolled phone: provisional-only pairing over actual local TLS

Run using the independent phone pairing listener and provisional transaction
modules. From the candidate repository use the system Python, preinstalled
OpenSSL and a sealed Linux network namespace. No phone, account, DNS,
external connection, real model, downloads, or trust-store changes.

```sh
export PYTHONPATH="$PWD"
export DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
timeout -k 5s 65s unshare -Urn sh -ec '
  python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
  exec /usr/bin/python3 -B evidence/mobile/run_enrolled_pairing_provisional_wire.py'
```

The test uses the actual product's fixed local TCP listener, exact SNI and
client certificate, trusted owner comparison, paired SQLite transactions,
and one nonblocking TLS reply. It does not implement a second pairing stack.
A successful wire result is **provisional** and never gives an application
session or joined grant. The production fresh `CONFIRM` route is not present
and is not verified here; the positive case is a separate genuine matching
mTLS connection for `REDEEM`, not `CONFIRM` or app activation.

1. An alternate leaf issued by the same synthetic handset CA cannot redeem.
   A fresh connection from the exact enrolled leaf does receive one complete
   provisional cookie. Only its bounded pending candidate digest commits;
   there is no active device, ordinary session credential, joined grant or
   working chat bootstrap. Replaying the original redeem issues nothing.
2. After the client-visible frame is fully handed to TLS, a separate
   rollback-journal SQLite connection takes a real `SHARED` read lock. The
   original application COMMIT is then tried once and raises actual
   `SQLITE_BUSY`. The client still receives the complete provisional cookie;
   durable candidate and active device rows remain absent, and no retry or
   use of the cookie succeeds. The test observes rather than replaces COMMIT.
3. A fault observer sends an actual **19-byte** prefix through the accepted TLS
   socket. The product sees a short result and closes without a second send,
   complete response, candidate or session.
4. A fault observer shuts the one accepted test output socket just before the
   real attempted send. EOF carries no response bytes. It is reported as an
   unconfirmed handoff; no retry, candidate or session follows.

No cookie, identity, certificate or message content is printed in the result.
This is evidence for an enrolled local provisional handoff, not a complete
production pairing flow, real phone/device verification, or release clearance.
