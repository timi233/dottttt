"""Optional receive-only Feishu/Lark transport for an explicitly configured owner DM.

The CLI never starts unless the operator supplies both --run and an opt-in
environment flag. Importing this module does not load the SDK or open a socket.
"""
import argparse
import asyncio
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, field
from importlib import import_module
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from typing import Mapping
from urllib.request import getproxies

from feishu_intake import (
    FeishuIntake, IntakeRejected, MAX_FILE_BYTES, OwnerRoute, Resource, ResourceUnavailable,
)

PLATFORMS = {
    "feishu": "https://open.feishu.cn",
    "lark": "https://open.larksuite.com",
}
ENV_PREFIX = "DOT_FEISHU_"
ENABLE = ENV_PREFIX + "ENABLE"
TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"
TOKEN_LIMIT = 4096
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,180}\Z")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/=-]{1,2048}\Z")
RESOURCE_DEADLINE_SECONDS = 8.0


class ConfigurationError(ValueError):
    """Operator error whose message never contains configured values."""


@dataclass(frozen=True)
class LiveSettings:
    platform: str
    route: OwnerRoute = field(repr=False)
    app_secret: str | None = field(repr=False)

    @property
    def origin(self):
        return PLATFORMS[self.platform]


def read_settings(env: Mapping[str, str], *, require_secret=False) -> LiveSettings:
    platform = env.get(ENV_PREFIX + "PLATFORM", "feishu")
    if platform not in PLATFORMS:
        raise ConfigurationError("DOT_FEISHU_PLATFORM must be feishu or lark")

    def selector(name, prefix=""):
        key = ENV_PREFIX + name
        value = env.get(key, "")
        if not ID_PATTERN.fullmatch(value) or not value.startswith(prefix) or value == prefix:
            raise ConfigurationError(f"Missing or invalid {key}")
        return value

    route = OwnerRoute(selector("APP_ID", "cli_"), selector("TENANT_KEY"),
                       selector("CHAT_ID", "oc_"), selector("OWNER_OPEN_ID", "ou_"))
    secret = env.get(ENV_PREFIX + "APP_SECRET")
    if secret is not None and (
            not 1 <= len(secret) <= 1024 or not secret.isascii() or
            any(not 33 <= ord(ch) <= 126 for ch in secret)):
        raise ConfigurationError("Invalid DOT_FEISHU_APP_SECRET")
    if require_secret and not secret:
        raise ConfigurationError("DOT_FEISHU_APP_SECRET must be set in the process environment")
    return LiveSettings(platform, route, secret)


def _require_safe_environment(env):
    # SDK's documented WebSocket bootstrap uses system/Requests settings.
    # This dedicated receiver does not support transparent proxy or TLS debug.
    disallowed = {"http_proxy", "https_proxy", "all_proxy", "sslkeylogfile",
                  "requests_ca_bundle", "curl_ca_bundle", "ssl_cert_file", "ssl_cert_dir"}
    if any(k.lower() in disallowed and v for k, v in env.items()):
        raise ConfigurationError("Use a private direct-egress environment without proxy or TLS overrides")
    if env is os.environ:
        proxies = getproxies()
        if any(proxies.get(k) for k in ("http", "https", "all")):
            raise ConfigurationError("System proxy present; use a private direct-egress environment")


def _sdk_envelope(event):
    """Project the official typed event into only the adapter's required fields."""
    try:
        header, payload = event.header, event.event
        sender, message = payload.sender, payload.message
        return {
            "schema": event.schema,
            "header": {k: getattr(header, k)
                       for k in ("event_id", "event_type", "app_id", "tenant_key")},
            "event": {
                "sender": {"sender_id": {"open_id": sender.sender_id.open_id},
                           "tenant_key": sender.tenant_key, "sender_type": sender.sender_type},
                "message": {
                    **{k: getattr(message, k) for k in (
                        "message_id", "create_time", "chat_id", "chat_type",
                        "message_type", "content")},
                    "root_id": getattr(message, "root_id", None),
                    "parent_id": getattr(message, "parent_id", None),
                },
            },
        }
    except AttributeError:
        raise IntakeRejected("invalid SDK message envelope") from None


def _receiver(sdk, settings, intake, staged):
    """No generic payload hook or HTTP listener: registered SDK callback only."""
    def received(event):
        try:
            result = intake.stage_authenticated(_sdk_envelope(event))
        except IntakeRejected:
            return  # Out of scope or bad user input: acknowledge, do not retry.
        except (sqlite3.Error, OSError):
            # Do not report success before commit, or leak IDs/content in an SDK error.
            raise RuntimeError("Owner DM staging failed; safe to redeliver") from None
        if result["status"] in ("pending", "retry"):
            staged.set()

    dispatcher = (sdk.EventDispatcherHandler.builder("", "")
                  .register_p2_im_message_receive_v1(received).build())
    return sdk.ws.Client(settings.route.app_id, settings.app_secret,
                         event_handler=dispatcher, domain=settings.origin,
                         log_level=sdk.LogLevel.ERROR)


class ResourceFetcher:
    """Bounded REST fetch of an already authorized message resource.

    Only FeishuIntake calls this from its one background worker. HTTPX is
    injected so CLI configuration and offline tests don't require any SDK.
    """
    def __init__(self, settings, httpx, *, deadline=RESOURCE_DEADLINE_SECONDS, transport=None):
        if not settings.app_secret or not 0 < deadline <= RESOURCE_DEADLINE_SECONDS:
            raise ConfigurationError("Invalid resource configuration")
        self._settings = settings
        self._httpx = httpx
        self._deadline = deadline
        self._transport = transport
        self._loop = None
        self._token = None
        self._token_until = 0.0

    def close(self):
        self._token = None
        self._token_until = 0.0
        if self._loop is not None:
            try:
                self._loop.run_until_complete(self._close_streams())
            finally:
                self._loop.close()
                self._loop = None

    async def _close_streams(self):
        await self._loop.shutdown_asyncgens()
        # Closing nested HTTPX async iterators can schedule finalizers. Give
        # those finalizers a turn before closing this worker's private loop.
        await asyncio.sleep(0)

    async def _bounded_body(self, response, limit):
        size = response.headers.get("content-length")
        if size is not None and (
                not size.isascii() or not size.isdecimal() or
                len(size) > 10 or int(size) > limit):
            raise ResourceUnavailable("response is above the permitted size")
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding != "identity":
            raise ResourceUnavailable("encoded response not accepted")
        if response.is_stream_consumed:
            # In-memory test transports can supply a pre-read response.
            data = response.content
            if len(data) > limit:
                raise ResourceUnavailable("response is above the permitted size")
            return data
        body = bytearray()
        async with aclosing(response.aiter_raw(chunk_size=min(8192, limit + 1))) as stream:
            async for chunk in stream:
                if len(chunk) > limit - len(body):
                    raise ResourceUnavailable("response is above the permitted size")
                body.extend(chunk)
        if size is not None and int(size) != len(body):
            raise ResourceUnavailable("incomplete response")
        return bytes(body)

    async def _app_token(self, client):
        if self._token and time.monotonic() < self._token_until:
            return self._token
        async with client.stream("POST", TOKEN_PATH, json={
            "app_id": self._settings.route.app_id, "app_secret": self._settings.app_secret,
        }) as response:
            if response.status_code != 200:
                raise ResourceUnavailable("tenant authentication failed")
            body = await self._bounded_body(response, TOKEN_LIMIT)
        try:
            parsed = json.loads(body)
            token, expiry, code = parsed["tenant_access_token"], parsed["expire"], parsed["code"]
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ResourceUnavailable("invalid tenant authentication response") from None
        if (type(code) is not int or code != 0 or not isinstance(token, str) or
                not TOKEN_PATTERN.fullmatch(token) or type(expiry) is not int or not 1 <= expiry <= 7200):
            raise ResourceUnavailable("invalid tenant authentication response")
        self._token = token
        self._token_until = time.monotonic() + max(0, expiry - 60)
        return token

    async def _fetch(self, resource, limit):
        params = {
            "base_url": self._settings.origin,
            "headers": {"Accept-Encoding": "identity"},
            "follow_redirects": False, "trust_env": False, "verify": True,
            "timeout": min(self._deadline, 3.0),
        }
        if self._transport is not None:
            params["transport"] = self._transport
        async with self._httpx.AsyncClient(**params) as client:
            token = await self._app_token(client)
            # ID validation in __call__ makes path interpolation unambiguous.
            path = f"/open-apis/im/v1/messages/{resource.message_id}/resources/{resource.file_key}"
            async with client.stream("GET", path, params={"type": "file"},
                                     headers={"Authorization": f"Bearer {token}"}) as response:
                if response.status_code in (401, 403):
                    self._token = None
                if response.status_code != 200:
                    raise ResourceUnavailable("file resource unavailable")
                mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                disposition = response.headers.get("content-disposition", "").split(";", 1)[0].strip().lower()
                if (mime == "application/problem+json" or mime == "text/html" or
                        (mime == "application/json" and disposition != "attachment")):
                    raise ResourceUnavailable("not a file resource response")
                return await self._bounded_body(response, limit)

    def __call__(self, resource, max_bytes):
        if (not isinstance(resource, Resource) or
                not all(isinstance(s, str) and ID_PATTERN.fullmatch(s)
                        for s in (resource.message_id, resource.file_key)) or
                type(max_bytes) is not int or not 0 < max_bytes <= MAX_FILE_BYTES):
            raise ResourceUnavailable("invalid resource request")
        if self._loop is None:
            # This is a non-SDK worker thread. A persistent loop avoids
            # waiting for the default DNS executor on each timed-out lookup.
            self._loop = asyncio.new_event_loop()
        try:
            return self._loop.run_until_complete(asyncio.wait_for(
                self._fetch(resource, max_bytes), timeout=self._deadline))
        except (self._httpx.HTTPError, asyncio.TimeoutError, OSError):
            raise ResourceUnavailable("file transport unavailable") from None


@contextmanager
def _disable_wire_logs():
    """The official SDK can log a WebSocket URL or raw exception at ERROR."""
    previous = logging.root.manager.disable
    try:
        logging.disable(sys.maxsize)
        yield
    finally:
        logging.disable(previous)


def run_transport(settings, db_path, sdk, fetch_file, *, retry_existing=False,
                  on_queue_ready=None, err=None):
    """Dedicated operator process: SDK on the caller thread, downloads off it."""
    if not settings.app_secret:
        raise ConfigurationError("DOT_FEISHU_APP_SECRET is required")
    err = sys.stderr if err is None else err
    staged, stop = threading.Event(), threading.Event()
    with _disable_wire_logs(), FeishuIntake(db_path, settings.route, fetch_file) as intake:
        ws = _receiver(sdk, settings, intake, staged)

        def handoff():
            if on_queue_ready is not None:
                try:
                    on_queue_ready(intake)
                except Exception:
                    # The durable Inbox is unchanged; retry on the next queued
                    # batch or operator restart, not on a busy loop.
                    print("Feishu Workbench handoff deferred; queued data remains local.", file=err)

        def drain():
            if retry_existing and not stop.is_set():
                try:
                    intake.retry_files(limit=1)
                except Exception:
                    print("Feishu file retry failed locally; contents were not logged.", file=err)
            # Catches a crash after the Inbox committed, before Workbench claimed.
            if not stop.is_set():
                handoff()
            alerted = False
            while not stop.is_set():
                try:
                    results = intake.drain(limit=1)
                    if results:
                        if not stop.is_set() and any(result.get("batch_state") == "queued" for result in results):
                            handoff()
                        alerted = False
                        continue
                    alerted = False
                except Exception:
                    if not alerted:
                        print("Feishu worker could not process its local queue; will retry.", file=err)
                        alerted = True
                    if stop.wait(2):
                        break
                staged.wait(0.35)
                staged.clear()

        worker = threading.Thread(target=drain, name="feishu-receive-worker")
        worker.start()
        try:
            ws.start()
        finally:
            stop.set()
            staged.set()
            worker.join()


def main(argv=None, *, env=None, sdk_loader=None, http_loader=None, out=None, err=None):
    env = os.environ if env is None else env
    out, err = (sys.stdout if out is None else out), (sys.stderr if err is None else err)
    parser = argparse.ArgumentParser(description="Opt-in local Feishu/Lark owner DM intake")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-config", action="store_true", help="no network and no database I/O")
    modes.add_argument("--run", action="store_true", help="start authorized receive-only connection")
    parser.add_argument("--db", help="path to the local Workbench SQLite workspace")
    parser.add_argument("--retry-one-file", action="store_true",
                        help="retry one locally pending file when starting the worker")
    args = parser.parse_args(argv)
    try:
        if args.run and env.get(ENABLE) != "1":
            raise ConfigurationError("Feishu receive-only connection disabled; no network opened")
        if args.run and (not args.db or args.db == ":memory:"):
            raise ConfigurationError("--run requires the private local Workbench --db path")
        if args.retry_one_file and not args.run:
            raise ConfigurationError("--retry-one-file requires --run")
        settings = read_settings(env, require_secret=args.run)
        if args.check_config:
            print("Feishu route syntax OK; "
                  f"secret {'present' if settings.app_secret else 'not provided'}; "
                  "no network or database opened.", file=out)
            return 0
        _require_safe_environment(env)
        sdk = (sdk_loader or (lambda: import_module("lark_oapi")))()
        httpx = (http_loader or (lambda: import_module("httpx")))()
        fetch_file = ResourceFetcher(settings, httpx)
        # Inside this dedicated CLI process only. Existing data/permissions
        # are not modified; operator must keep the workspace folder private.
        mode = os.umask(0o077)
        try:
            run_transport(settings, args.db, sdk, fetch_file,
                          retry_existing=args.retry_one_file, err=err)
        finally:
            os.umask(mode)
            fetch_file.close()
        return 0
    except ConfigurationError as exc:
        print(str(exc), file=err)
        return 2
    except ImportError:
        print("Install the official lark-oapi SDK and HTTPX in this isolated environment.",
              file=err)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception:
        print("Feishu receive-only transport stopped; check local configuration and service access.",
              file=err)
        return 1


if __name__ == "__main__":
    sys.exit(main())
