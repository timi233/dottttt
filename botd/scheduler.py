"""One in-process scheduler for every job (launchd only keeps botd alive).

- Missed fires while the Mac slept are coalesced into one run.
- On startup a job with catch_up_hours > 0 runs once if its last scheduled
  fire inside that window never ran (e.g. 09:00 update while the Mac was off).
- Overlap is handled by Engine: a job still running records a skipped run.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import logging
import threading

log = logging.getLogger("botd.scheduler")


class Scheduler:
    def __init__(self, engine, workers=4, tick_seconds=20):
        self.engine = engine
        self.tick_seconds = tick_seconds
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="botd-job")
        self._next = {}
        self._cron_text = {}
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    # ---- planning -------------------------------------------------------
    def plan(self, startup=False):
        now = self.engine.now()
        jobs = self.engine.registry.jobs
        with self._lock:
            for name in list(self._next):
                if name not in jobs:
                    self._next.pop(name)
                    self._cron_text.pop(name, None)
            for name, job in jobs.items():
                if self._cron_text.get(name) == job.cron.text and name in self._next:
                    continue
                self._cron_text[name] = job.cron.text
                self._next[name] = job.cron.next_after(now)
                if startup and job.enabled and job.catch_up_hours > 0:
                    self._maybe_catch_up(job, now)

    def _maybe_catch_up(self, job, now):
        prev = job.cron.prev_at_or_before(now)
        if prev is None or now - prev > timedelta(hours=job.catch_up_hours):
            return
        last = self.engine.store.last_scheduled(job.name)
        if last is not None and last >= prev:
            return
        log.info("补跑 %s（错过 %s）", job.name, prev.isoformat())
        self._submit(job.name, "catch-up", prev)

    def next_runs(self):
        with self._lock:
            return dict(self._next)

    # ---- running --------------------------------------------------------
    def tick(self):
        now = self.engine.now()
        due = []
        with self._lock:
            for name, nxt in list(self._next.items()):
                job = self.engine.registry.jobs.get(name)
                if job is None or now < nxt:
                    continue
                latest = nxt
                while True:
                    following = job.cron.next_after(latest)
                    if following > now:
                        break
                    latest = following
                self._next[name] = job.cron.next_after(latest)
                if job.enabled:
                    due.append((name, latest))
        for name, when in due:
            self._submit(name, "schedule", when)
        return due

    def _submit(self, name, trigger, when):
        def work():
            try:
                self.engine.run_job(name, trigger=trigger, scheduled_for=when)
            except Exception:
                log.exception("任务 %s 运行异常", name)
        return self._pool.submit(work)

    def run_now(self, name):
        if name not in self.engine.registry.jobs:
            raise KeyError(name)
        return self._submit(name, "manual", None)

    def start(self):
        self.plan(startup=True)

        def loop():
            while not self._stop.wait(self.tick_seconds):
                try:
                    self.tick()
                except Exception:
                    log.exception("调度循环异常")
        self._thread = threading.Thread(target=loop, name="botd-scheduler", daemon=True)
        self._thread.start()

    def stop(self, wait=True):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._pool.shutdown(wait=wait)
