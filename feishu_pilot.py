"""Dedicated, explicitly enabled Feishu owner-DM -> local Workbench pilot.

No model or outward message action is enabled here. The official SDK is
loaded only after opt-in and a successful private loopback Workbench start.
"""
import argparse
from contextlib import contextmanager
from importlib import import_module
import os
from pathlib import Path
import sys
import threading

from feishu_live import (
    ConfigurationError, ENABLE, ResourceFetcher, _require_safe_environment,
    read_settings, run_transport,
)
from feishu_route_plan import check_route_plan, report as report_route_plan
from server import LoopbackPortUnavailable, serve


STARTUP_TIMEOUT = 30
SHUTDOWN_TIMEOUT = 12


class PilotError(RuntimeError):
    """Local lifecycle failure with a safe operator-facing explanation."""


def _private_db(value):
    if not value or value == ":memory:":
        raise ConfigurationError("--run requires an explicit private --db file")
    path = Path(value).expanduser().resolve()
    if not path.parent.is_dir() or (path.exists() and not path.is_file()):
        raise ConfigurationError("Use a database file in an existing private directory")
    if os.name == "posix":
        meta = path.parent.stat()
        if meta.st_uid != os.geteuid() or meta.st_mode & 0o077:
            raise ConfigurationError("The database directory must be owned by you with permissions 0700")
    return path


@contextmanager
def _local_workbench(db, port):
    """Preserve the SDK's main-thread loop and await loopback startup before SDK loading."""
    ready = threading.Event()
    lock = threading.Lock()
    state = {"cancelled": False}

    def published(httpd):
        with lock:
            if state["cancelled"]:
                raise PilotError("Workbench startup was cancelled")
            state["httpd"] = httpd
            ready.set()

    def work():
        try:
            serve(db, port, on_ready=published)
        except Exception as exc:
            with lock:
                state["error"] = exc
                ready.set()

    worker = threading.Thread(target=work, name="feishu-local-workbench", daemon=True)
    worker.start()
    try:
        if not ready.wait(STARTUP_TIMEOUT):
            raise PilotError("Local Workbench startup timed out; Feishu was not opened")
        with lock:
            failure = state.get("error")
            httpd = state.get("httpd")
        if failure is not None or httpd is None:
            if isinstance(failure, LoopbackPortUnavailable):
                raise PilotError("Loopback port already in use or reserved; choose another --port") from None
            raise PilotError("Local Workbench could not start; check the private database and loopback port") from None
        yield httpd
    finally:
        with lock:
            state["cancelled"] = True
            httpd = state.get("httpd")
        if httpd is not None and worker.is_alive():
            # BaseServer.shutdown() waits on serve_forever(). Never do that on
            # the caller/main thread if server startup or cleanup has failed.
            threading.Thread(target=httpd.shutdown, name="feishu-local-http-stop", daemon=True).start()
            worker.join(SHUTDOWN_TIMEOUT)
            if worker.is_alive():
                raise PilotError("Local Workbench shutdown timed out; restart to inspect durable tasks")
        else:
            # If startup is still in SQLite after timeout/interruption, the
            # callback will reject publication and close it without a listener.
            worker.join(.2)


def main(argv=None, *, env=None, sdk_loader=None, http_loader=None, out=None, err=None, plan_input=None):
    env = os.environ if env is None else env
    out, err = (sys.stdout if out is None else out), (sys.stderr if err is None else err)
    parser = argparse.ArgumentParser(description="Opt-in receive-only Feishu pilot with local task results")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-config", action="store_true", help="no network, SDK import or database I/O")
    modes.add_argument("--preflight", action="store_true", help="check independently reviewed plan on stdin; offline")
    parser.add_argument("--require-route-plan", action="store_true",
                        help="with --run, reject any drift from the reviewed plan on stdin before opening anything")
    modes.add_argument("--run", action="store_true", help=f"requires {ENABLE}=1 and an explicitly authorized DM")
    parser.add_argument("--db", help="explicit SQLite path in a private directory")
    parser.add_argument("--port", type=int, default=8766, help="local Workbench loopback port; 0 selects a free port")
    parser.add_argument("--retry-one-file", action="store_true",
                        help="try at most one previously unsuccessful file on startup")
    args = parser.parse_args(argv)
    try:
        if args.run and env.get(ENABLE) != "1":
            raise ConfigurationError(f"Pilot disabled; set {ENABLE}=1 only for an authorized run")
        if args.retry_one_file and not args.run:
            raise ConfigurationError("--retry-one-file requires --run")
        if not 0 <= args.port <= 65535:
            raise ConfigurationError("--port must be between 0 and 65535")
        if args.require_route_plan and not args.run:
            raise ConfigurationError("--require-route-plan requires --run; use --preflight to check without starting")
        if args.preflight:
            # The offline readiness path requires no secret and does not inspect one.
            selectors = {key: env[key] for key in ("DOT_FEISHU_PLATFORM", "DOT_FEISHU_APP_ID",
                         "DOT_FEISHU_TENANT_KEY", "DOT_FEISHU_CHAT_ID", "DOT_FEISHU_OWNER_OPEN_ID") if key in env}
            settings = read_settings(selectors)
        else:
            settings = read_settings(env, require_secret=args.run)
        if args.preflight or args.require_route_plan:
            stream = plan_input if plan_input is not None else getattr(sys.stdin, "buffer", None)
            check_route_plan(settings, stream)
            if args.preflight:
                report_route_plan(out)
                return 0
        if args.check_config:
            print("Feishu pilot route syntax OK; no network, SDK import or database opened.", file=out)
            return 0
        _require_safe_environment(env)
        db = _private_db(args.db)
        previous_umask = os.umask(0o077)
        try:
            with _local_workbench(db, args.port) as httpd:
                print(f"Feishu pilot results: http://127.0.0.1:{httpd.server_port}/assistant", file=out, flush=True)
                sdk = (sdk_loader or (lambda: import_module("lark_oapi")))()
                httpx = (http_loader or (lambda: import_module("httpx")))()
                fetch_file = ResourceFetcher(settings, httpx)
                try:
                    run_transport(settings, db, sdk, fetch_file,
                                  retry_existing=args.retry_one_file,
                                  on_queue_ready=httpd.workbench.register_feishu_jobs, err=err)
                finally:
                    fetch_file.close()
        finally:
            os.umask(previous_umask)
        return 0
    except ConfigurationError as exc:
        print(str(exc), file=err)
        return 2
    except ImportError:
        print("Install the official lark-oapi SDK and HTTPX in the dedicated pilot environment.", file=err)
        return 2
    except KeyboardInterrupt:
        return 130
    except PilotError as exc:
        print(str(exc), file=err)
        return 1
    except Exception:
        print("Feishu pilot stopped; check local configuration and approved service access.", file=err)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
