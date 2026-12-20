# Ordinary desktop exit: source-only integration review

Standard startup is unchanged. The reviewed GUI seam is in-process only and
requires the signal bound by its owner to the exact ordinary local port. It
does not compose with mobile, outbound, browser, or model controls. Closing
the main window still hides the assistant without requesting service exit.
Explicit service exit opens one status view, and only owner-confirmed release
can dismiss it and end Tk.

The disposable review driver binds via the existing ordinary `server.serve`
readiness callback. It attaches only to that synthetic listener instance,
stops admission, and waits for accepted handlers before allowing the original
worker, scheduler, SQLite, service-lease and socket teardown to run. It never
patches or edits `server.py` or the frozen first-write candidate/Unix runtime
allowlists. A final socket-close error does not yield a clean receipt.

Run the evidence against empty synthetic local storage with:

```
python -B -m unittest -v test_ordinary_shutdown_review
```

The Tk case needs a real display. This cannot certify an installed application,
new workspace custody, phone, or production rollout. The source review still
covers the full ordinary request handler, including potentially unbounded
client I/O; a stopped wait retains storage ownership, it does not cancel a
request. Resolve that boundary before wiring ordinary startup by default.
