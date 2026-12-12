"""Test helpers: a throwaway botd home built from examples/home."""
from datetime import datetime
from pathlib import Path
import shutil
import tempfile
from zoneinfo import ZoneInfo

from botd.config import load_registry
from botd.engine import Engine
from botd.notifier import LogNotifier
from botd.runner import FakeRunner
from botd.store import Store

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "home"
TZ = ZoneInfo("Asia/Shanghai")


def make_home():
    tmp = Path(tempfile.mkdtemp(prefix="botd-test-"))
    home = tmp / "home"
    shutil.copytree(EXAMPLE, home)
    return home


def set_precheck(home, job, script):
    path = home / "jobs" / job / "precheck.sh"
    path.write_text("#!/bin/sh\n" + script + "\n", encoding="utf-8")
    path.chmod(0o755)


class Clock:
    def __init__(self, when):
        self.when = when

    def __call__(self):
        return self.when


_STORES = []


def close_stores():
    while _STORES:
        _STORES.pop().close()


def make_engine(home, answers=None, clock=None):
    registry = load_registry(home)
    (home / "state").mkdir(exist_ok=True)
    store = Store(home / "state" / "botd.sqlite")
    _STORES.append(store)
    runner = FakeRunner(answers)
    notifier = LogNotifier()
    engine = Engine(registry, store, runner, notifier,
                    clock=clock or Clock(datetime(2026, 12, 12, 10, 17, tzinfo=TZ)))
    return engine, runner, notifier

