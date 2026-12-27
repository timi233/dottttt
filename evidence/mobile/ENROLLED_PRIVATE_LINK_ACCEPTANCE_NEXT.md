# Explicit enrolled private virtual-link acceptance gate

**Not yet passed.** The managed test computer can create a fresh nested
Linux network namespace with only loopback and no IPv4 routes, but its
netlink facility refused creation of the disposable veth pair:

`Cannot open netlink socket: Operation not permitted`

No private listener was opened, no virtual link was created or moved, and
no host or user's networking was changed. The R71 direct same-host TLS
success is not proof that R72 works between independent network namespaces.

The conditional test in [test_enrolled_private_history_link.py](../../test_enrolled_private_history_link.py)
requires a **separately provisioned disposable test topology**. It refuses
normal host networking, does not discover networks, and does not create,
move or configure interfaces. Do not set its explicit opt-in on an
ordinary machine or substitute a live/personal network for this topology.

A future isolated test runner must arrange all of the following before the
positive test can run:

- Record its outer network and user namespace identities as
  `DOT_TEST_PARENT_NETNS` and `DOT_TEST_PARENT_USERNS` (the values returned by
  `readlink /proc/self/ns/net` and `readlink /proc/self/ns/user` **before**
  creating disposable namespaces). Start the test in a different nested
  single-user Linux user namespace and a fresh owned network namespace.
- Within that same disposable user namespace, maintain a separate handset
  network namespace under a holder process. Supply only its disposable PID
  as `DOT_TEST_PRIVATE_PHONE_PID`. The test pins its actual namespace FD and
  checks Linux nsfs ownership against its own user namespace before
  entering it with `nsenter`; same, outer, and foreign-owned namespaces
  are refused.
- The two network namespaces must have only loopback and their respective
  reciprocal virtual Ethernet peer: desktop `dot-e2e-d` at
  `192.168.231.1/30`, handset `dot-e2e-p` at `192.168.231.2/30`. Both
  must be up, and have only their exact connected IPv4 route and local
  routes, no non-loopback IPv6 routes, other interfaces, gateways or
  default routes. The fixture validates both kernel inventories and
  matches the desktop veth's existing NSID to the pinned handset namespace
  as well as reciprocal peer indices. It refuses if required readback
  cannot be performed.
- Use a capable disposable Linux runner with iproute2, nsenter, OpenSSL
  and the exact native device-pinning proof required by the new listener.
  Only after the preceding checks pass create the synthetic fixture and
  opt in with `DOT_TEST_PRIVATE_LINK=1`.

Keep this test separate from normal installed app execution. In that
preconfigured desktop namespace, run:

```sh
PYTHONPATH="$PWD:$PWD/evidence/mobile" /usr/bin/python3 -BS -m unittest -v \
  test_enrolled_private_history_link.EnrolledPrivateLinkEndToEnd
```

The intended positive witness uses the real owner-held existing ordinary
desktop HTTP/SQLite service, an exact device-bound private listening
socket, explicit private profile and history confirmations, locally issued
synthetic DNS SAN/leaf and issuer pins, and an independently enrolled
handset leaf. The separately spawned handset uses locally fixed code,
independently pinned TLSv1.3, an exact source IP, and one direct destination.
No relay or model is launched. It attempts pairing, native exact
six-row preview/approval, explicit read, unchanged old snapshot after a
new ordinary desktop message, old-proof denial after history withdrawal,
fresh grant, and independent send-status denial.

Its final fault parks a real accepted history response immediately before
the original release function, rechecks the disposable topology and only
then brings **that verified fixture veth** down. The original final release
must return false with no send attempt, and the child must not receive a
history response. The chart of expected assertions is not an executed
result until an eligible runner completes the test. The test deliberately
does not restore or touch any outer interface; the surrounding disposable
runner must tear down its namespaces.

The independently runnable prerequisite class verifies the same-namespace
and outer/host refusal plus rejection of foreign IPv4/IPv6 routes and
non-veth inventories, without creating sockets on a private LAN. It was
executed successfully in both the ordinary managed process and a genuinely
new nested network namespace. The real virtual-link test remains skipped;
physical iPhone/Safari, deployed trust provisioning, real LAN reachability,
Windows/macOS private binding and formal installation are also unverified.
