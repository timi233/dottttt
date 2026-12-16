# Enrolled handset joined final take: real-wire synthetic race

Run only with the new typed enrolled request and joined registry modules, in a
fresh sealed Linux network namespace. The test uses the system Python with
clean dedicated certificate stores and preinstalled OpenSSL. It creates only
synthetic, short-lived certificate and pairing state.

```sh
export PYTHONPATH="$PWD"
export DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
timeout -k 5s 70s unshare -Urn sh -ec '
  python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
  exec /usr/bin/python3 -B evidence/mobile/run_enrolled_joined_egress_race.py'
```

The original HTTP parser, browser-shaped request headers and body, Cookie and
CSRF checks, mailbox, separately pinned desktop mTLS poll and publication all
run over actual localhost sockets. The test-only handset listener additionally
uses a distinct reviewed handset issuer and the actual same-socket enrolled
proof. Only the enrolled **REPLY finalization** is composed here. The old
route's body materialization runs outside this joined transaction; this is not
proof of atomic newly enrolled mutations or product route wiring.

The test-only final take uses service state → same-request gate and joined
registry reservation → pure mailbox state → one nonblocking TLS send. It
**replaces**, rather than reenters/nests, the old desktop-only durable take.
There is no product transport or test-network implication outside the fixture.

- The complete authorized reply has already been built when the observer
  parks it **outside** all authority locks. A different local process then
  durably revokes handset enrollment, desktop enrollment, both, or the exact
  pairing row. Retrying final take inside the proven request lifetime writes
  no response bytes; the client sees no HTTP header. A later attempt is 403.
- On an independent positive connection, exactly one complete nonblocking TLS
  send succeeds first. Both enrollment revocations commit before the client
  begins reading the original response. The already handed-off bytes remain
  readable; the next distinct request is refused. Revocation is not recall.

No raw message, key, cookie or ID appears in the output. This strengthens the
case for a viable final lock order under the synthetic scenario, not for product
handset routing, production socket lifecycle, true phone use, or release.
