"""botd: local bot daemon.

  python -m botd --home ~/.botd                 # run daemon + dashboard
  python -m botd --home ~/.botd --check         # validate config and exit
  python -m botd --home ~/.botd --once 服务巡检  # run one job now, print result, exit
  python -m botd --home ~/.botd --runner fake   # never call omp (dry run)
"""
import sys

if sys.version_info < (3, 11):  # tomllib + zoneinfo; macOS 自带的 python3 是 3.9
    sys.exit("botd 需要 Python 3.11 或以上（brew install python@3.12）")

import argparse
import json
import logging
import signal
import threading

from .config import ConfigError, load_registry
from .engine import Engine
from .notifier import LogNotifier, make_notifier
from .runner import make_runner
from .scheduler import Scheduler
from .store import Store
from .web import App

log = logging.getLogger("botd")


def build(home, runner_kind=None, notify_kind=None):
    registry = load_registry(home)
    settings = registry.settings
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    runner_spec = dict(settings.runner)
    if runner_kind:
        runner_spec["kind"] = runner_kind
    notify_spec = dict(settings.notify)
    if notify_kind:
        notify_spec["kind"] = notify_kind
    store = Store(settings.state_dir / "botd.sqlite")
    engine = Engine(registry, store, make_runner(runner_spec), make_notifier(notify_spec))
    return engine


def main(argv=None):
    p = argparse.ArgumentParser(prog="botd", description="本地 bot 守护进程")
    p.add_argument("--home", default="~/.botd", help="配置与数据目录（默认 ~/.botd）")
    p.add_argument("--port", type=int, help="覆盖 botd.toml 里的面板端口")
    p.add_argument("--runner", choices=["omp-rpc", "omp-print", "fake"], help="覆盖运行器")
    p.add_argument("--notify", choices=["macos", "log", "phone"], help="覆盖通知方式")
    p.add_argument("--check", action="store_true", help="只检查配置")
    p.add_argument("--once", metavar="JOB", help="立刻跑一次某个任务，打印结果后退出")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        engine = build(args.home, args.runner, args.notify)
    except ConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    reg = engine.registry
    for err in reg.errors:
        log.error("配置问题：%s", err)

    if args.check:
        print(json.dumps({"bots": sorted(reg.bots), "jobs": {n: j.cron.text for n, j in reg.jobs.items()},
                          "models": sorted(reg.settings.models.allowed), "errors": reg.errors},
                         ensure_ascii=False, indent=2))
        return 1 if reg.errors else 0

    if args.once:
        if args.once not in reg.jobs:
            print(f"没有任务 {args.once}；现有：{', '.join(reg.jobs)}", file=sys.stderr)
            return 2
        run_id = engine.run_job(args.once, trigger="cli")
        print(json.dumps(engine.store.run(run_id), ensure_ascii=False, indent=2, default=str))
        return 0

    scheduler = Scheduler(engine)
    reload_lock = threading.Lock()

    def reload():
        with reload_lock:
            try:
                new = load_registry(reg.settings.home)
            except ConfigError as exc:
                log.error("重载失败：%s", exc)
                return [str(exc)]
            engine.registry = new
            scheduler.plan()
            log.info("已重载：%d 个 bot，%d 个任务", len(new.bots), len(new.jobs))
            return new.errors

    app = App(engine, scheduler, reload)
    port = args.port or reg.settings.web_port
    server = app.serve(reg.settings.web_host, port)
    scheduler.start()
    log.info("botd 已启动：面板 http://%s:%d/  运行器 %s  通知 %s", reg.settings.web_host, port,
             engine.runner.name, engine.notifier.channel)
    if isinstance(engine.notifier, LogNotifier):
        log.warning("通知方式是 log：只写日志，不弹通知")

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: threading.Thread(target=reload, daemon=True).start())
    try:
        server.serve_forever()
    finally:
        scheduler.stop(wait=False)
        engine.store.close()
        log.info("botd 已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
