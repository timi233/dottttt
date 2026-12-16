# POSIX operator stage: separate desktop and coordinator processes

`run_native_stage_process_acceptance.py` exercises a **locally supervised,
Linux-only** path in a sealed, disposable loopback-only network namespace. The
ordinary application and desktop port defaults are not changed. The test needs
an already installed Chromium with Playwright, OpenSSL, the system Python with
Tk, and a disposable X11 display in the *same* sealed network namespace, with
`DISPLAY=127.0.0.1:<number>` and its private authentication file. No fetching,
external/LAN bind, user machine, account, real model, or signing is needed.

Use the same repository-root `CHROME`, `PYTHONPATH`, `DOT_TEST_PARENT_NETNS`,
`unshare -Urn`, and `qwen_pinned_compare.py --prepare-loopback` invocation as
`run_standalone_coordinator_acceptance.py`. With the private display running,
replace its final command with:

```
python3 -B evidence/mobile/run_native_stage_process_acceptance.py
```

## What the observed result proves

- The coordinator child supervises a separate native desktop child. It passes
  the one product-owned `AF_UNIX` `SOCK_SEQPACKET` endpoint through `pass_fds`
  and closes its duplicate. It does not pass an approved generation to the
  desktop or infer approval from HTTPS. The independent QA controller can
  invoke only the native dialog choice; it cannot fabricate the stage packet.
- Genuine Tk application window activates the existing `手机续聊（受控）` menu.
  The real `不允许` and `允许本次续聊` buttons are exercised in independent
  process lifetimes. Before that choice and after decline, genuine paired
  mobile Chromium bootstrap is 403; enrolled mTLS with missing or unrelated
  generation does not create a mailbox or activate a browser scope.
- After explicit native approval the actual inherited channel and correct
  mTLS poll activate the exact existing conversation once. An unrelated
  generation still gets 403 and does not disturb the legitimate browser scope.
- With no separately authorized operation, the genuine paired session plus
  browser CSRF cannot SEND. Killing the test-owned desktop child (not a close
  callback) produces real EOF; the browser subsequently gets 403 and an mTLS
  poll with the previously valid exact generation cannot resurrect the scope.
  SQLite is unchanged after both lifetimes, and the synthetic model saw no call.

This only tests process-local supervisor trust, native desktop scope approval
and stock browser pairing/bootstrap. It neither approves a per-operation
request nor executes the stock browser's full SEND/approval flow. Independent
per-operation human review and idempotent turn persistence are covered by
`run_staged_operator_acceptance.py` under that file's separate constraints.
This does not verify production installation, Windows/macOS IPC, durable
physical handheld pairing, network deployment, or release clearance.
