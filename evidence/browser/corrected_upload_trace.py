"""Passive, bounded browser-side timing for one corrected three-file fixture."""
from time import monotonic


def check_corrected_upload(page, url, click, assert_notice, *, clock=monotonic, host_trace=None):
    # No routes, payloads, response/body reads, new requests or waits. Times
    # are Python callback observations, not wire, server or commit timings.
    start = clock()
    rows = {}
    def ms():
        return round(1000 * (clock() - start))

    def requested(req):
        if len(rows) < 3 and req.method == "POST" and req.url == url:
            rows.setdefault(req, {"requested": ms()})

    def headers(response):
        row = rows.get(response.request)
        if row is not None:
            row.setdefault("headers", ms())

    def terminal(req, label):
        row = rows.get(req)
        if row is not None:
            row.setdefault(label, ms())

    events = (("request", requested), ("response", headers),
              ("requestfinished", lambda req: terminal(req, "finished")),
              ("requestfailed", lambda req: terminal(req, "failed")))
    for event, fn in events:
        page.on(event, fn)
    try:
        click()
        gate = ms()
        try:
            assert_notice()  # exactly once, original Playwright assertion/deadline
        except AssertionError as error:
            parts = [f"assertion-start={gate}ms", f"failure-observed={ms()}ms"]
            for i, row in enumerate(rows.values(), 1):
                parts.append(f"upload-{i}[" + ",".join(f"{k}={v}ms" for k, v in row.items()) + "]")
            error.add_note("Corrected upload (browser events only; no server/commit conclusion): "
                           + "; ".join(parts))
            if host_trace is not None:
                error.add_note("Corrected first upload (server): " + host_trace.snapshot(failed=True))
            raise
    finally:
        for event, fn in events:
            page.remove_listener(event, fn)
