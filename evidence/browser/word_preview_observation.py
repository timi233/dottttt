"""Bounded, test-only browser observations for one synthetic Word preview."""
from contextlib import contextmanager
from time import monotonic


@contextmanager
def observe_preview(page, url):
    # First matching request only. No DOM, bodies, header values, error text,
    # network calls or new waits. Times are callback observations, not server times.
    start = monotonic()
    tracked = None
    duplicate = False
    times = {}
    def mark(label):
        times.setdefault(label, round(1000 * (monotonic() - start)))
    def requested(req):
        nonlocal tracked, duplicate
        if req.method == "POST" and req.url == url:
            if tracked is None:
                tracked = req
                mark("request")
            else:
                duplicate = True
    def phase(req, label):
        if req is tracked and tracked is not None:
            mark(label)
    events = (("request", requested),
              ("response", lambda res: phase(res.request, "headers")),
              ("requestfinished", lambda req: phase(req, "finished")),
              ("requestfailed", lambda req: phase(req, "failed")))
    for name, cb in events:
        page.on(name, cb)
    try:
        yield lambda: mark("press-returned")
    except Exception as err:
        mark("failure-observed")
        times_text = ", ".join(f"{k}={v}ms" for k, v in times.items())
        err.add_note(f"Second Word preview (browser events only): {times_text}; "
                     f"request-seen={tracked is not None}; duplicate-seen={duplicate}")
        raise
    finally:
        for name, cb in events:
            page.remove_listener(name, cb)
