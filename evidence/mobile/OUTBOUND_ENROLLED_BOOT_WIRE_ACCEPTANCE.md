# Independent localhost wire evidence: enrolled conversation readiness

This Linux-only fixture uses actual TCP/TLS 1.3, ephemeral synthetic handset
and desktop identities, exact product pairing and bootstrap listener, and a
dedicated synthetic `AssistantStore` + `Workbench`. It starts neither an
application server nor a model, and uses no external network, browser user
profile, physical phone, or persisted test credentials.

```sh
PYTHONPATH="$PWD" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)" \
  timeout -k 5s 50s unshare -Urn sh -ec '
    python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
    exec /usr/bin/python3 -B evidence/mobile/run_enrolled_boot_wire.py'
```

The exact synthetic handset claims, its native owner explicitly approves the
comparison, and the handset redeems then makes a distinct CONFIRM request.
The owner can then review the real local title of one existing conversation
and specifically grant readiness for that thread. Two requests from the same
enrolled handset certificate and cookie receive the same exact bound thread
ID and expiry, with the first actual TLS connection closed before the second
fresh handshake. The dedicated readiness response provides no history, title,
cookie renewal, or send/reply token. The latest native receipt records a TLS
handoff, not another pair.

An independent SQLite authorizer observes only allowed thread identity columns
and no nonmetadata reads or mutations to the app. The desktop's original
threads, history, turns and Workbench snapshots remain unchanged. A passive
socket on the configured, inert model port sees zero connections. No
stock/browser page is mounted by the fixture; the HTTPS requests reproduce
the browser-origin wire shape but do not claim a rendered Chromium/Safari UI,
phone app, production deployment, or release.
