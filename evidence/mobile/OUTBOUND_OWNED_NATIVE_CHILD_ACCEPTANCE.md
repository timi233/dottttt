# Linux native child: trusted BOOT capsule and exact owned process cleanup

Run the following from the candidate repository with a preinstalled Linux
system Python, OpenSSL, pidfd support, procfs, and user-namespace support.
Nothing is downloaded. Do not point the driver at existing workspaces or
change networking outside the new private namespace.

```sh
export PYTHONPATH="$PWD"
export DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)"
export DOT_TEST_PARENT_PIDNS="$(readlink /proc/self/ns/pid)"
timeout -k 5s 65s unshare -Urnp --fork --mount-proc sh -ec '
  python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
  /usr/bin/python3 -B evidence/mobile/run_owned_native_child_acceptance.py
  exit $?
'
```

This is not a product launcher: a fixed test-only subprocess explicitly calls
the real BOOT codec against a separate private synthetic profile constructed
before BOOT. It holds the two inherited control roles before adoption. The
actual product supervisor must take the exact, directly waitable process and
its two exact descriptor identities. No product argv/env startup switch or
arbitrary executable registration is asserted.

- Seven independent invalid subprocess cases: disabled, separately pinned
  wrong thread, swapped roles, aliased roles, ordinary wrong file, unsealed
  recognized BOOT, and a different child replaying the same consumed open file
  description. Their refusals add no worker, listening socket, retained FD or
  workspace file. A recognized invalid BOOT closes only its child copy;
  disabled and unrecognized FD paths leave their descriptors alone.
- A valid BOOT is consumed before custody; the independent child still holds
  its original GEN and OP handles. Disabled, invalid, and repeated registration
  do not affect the process or unrelated sockets. Valid transfer confirms the
  exact pidfd, closes both parent role copies but not caller-owned BOOT, then
  terminates and reaps only that child. A repeated close reports the same
  receipt. A real unrelated test process and occupied loopback listener stay
  unchanged, and a deliberately inheritable unrelated file does not leak.
- A same-UID direct child with two otherwise valid but **different** role
  inodes cannot take the actual typed reviewer. With the correct child and
  exact inherited role inodes, an independent real process exit remains an
  **unconfirmed operation drain**, even though process exit/reap is certain.

The successful codec path proves protected metadata and observed role
identities, not application launch, enrolled native identity, a live phone,
model execution, actual Windows/macOS support, or any release. Genuine browser
turns and exact positive operation receive/drain are independent evidence in
`OUTBOUND_NATIVE_OPERATION_PROCESS_ACCEPTANCE.md`.
