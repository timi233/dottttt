"""HTTP-only diagnostic for a lifecycle owning a newly created simulator.
No CLI or device discovery. The caller supplies its successful create receipt,
never a user-selected device. A UUID string alone does not prove ownership.
An ordered pair is a synthetic request observation, not Safari UI or product proof.
"""
import asyncio
import re
import secrets
import subprocess
import time
import uuid


def created_uuid(receipt):
    if (not isinstance(receipt, subprocess.CompletedProcess) or receipt.returncode
            or not isinstance(receipt.args, (list, tuple)) or len(receipt.args) != 6
            or tuple(receipt.args[:4]) != ("xcrun", "simctl", "create", "Disposable Personal Agent Probe")
            or not str(receipt.args[4]).startswith("com.apple.CoreSimulator.SimDeviceType.iPhone-")
            or not str(receipt.args[5]).startswith("com.apple.CoreSimulator.SimRuntime.iOS-")):
        raise ValueError("successful fresh simctl create receipt required")
    raw = receipt.stdout
    if isinstance(raw, bytes):
        raw = raw.decode("ascii")
    value = raw.strip() if isinstance(raw, str) else ""
    if not re.fullmatch(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", value):
        raise ValueError("explicit simulator UUID required")
    return str(uuid.UUID(value)).upper()


async def _stock_dispatch(device, url):
    if (str(uuid.UUID(device)).upper() != device
            or not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/[A-Za-z0-9_-]{32}", url)):
        raise ValueError("explicit simulator UUID and fresh loopback HTTP URL required")
    proc = await asyncio.create_subprocess_exec(
        "xcrun", "simctl", "openurl", device, url,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        return await proc.wait()
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def probe(create_receipt, help_receipt, *, seconds=30, dispatch=_stock_dispatch):
    device = created_uuid(create_receipt)
    if not (isinstance(help_receipt, subprocess.CompletedProcess)
            and help_receipt.returncode == 0
            and help_receipt.args in (("xcrun", "simctl", "help", "openurl"),
                                     ["xcrun", "simctl", "help", "openurl"])):
        raise ValueError("successful simctl help openurl preflight required")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 < seconds <= 120:
        raise ValueError("deadline must be within 120 seconds")
    started = time.monotonic()
    deadline = started + seconds
    page = "/" + secrets.token_urlsafe(24)
    style = "/" + secrets.token_urlsafe(24) + ".css"
    phase, first_ua, code = "no_request", None, None
    observed = asyncio.Event()
    host_write_completed = {"html": False, "css": False}
    handlers = {}
    closing = False

    async def handle(reader, writer):
        nonlocal phase, first_ua
        try:
            buf = await reader.readuntil(b"\r\n\r\n")
            rows = buf.decode("latin-1").split("\r\n")
            method, path, version = rows[0].split(" ")
            hdr = {}
            duplicate = False
            for line in rows[1:-2]:
                key, sep, val = line.partition(":")
                if not sep:
                    return
                key = key.lower()
                duplicate |= key in hdr
                hdr[key] = val.strip()
            status, mime, body = "404 Not Found", "text/plain", b""
            resource = None
            if path in (page, style):
                ua = hdr.get("user-agent", "")
                ok = (method == "GET" and version in ("HTTP/1.0", "HTTP/1.1")
                      and writer.get_extra_info("peername")[0] == "127.0.0.1"
                      and hdr.get("host") == host and not duplicate
                      and not {"cookie", "authorization", "proxy-authorization"} & hdr.keys()
                      and "AppleWebKit/" in ua and "Mobile/" in ua and "Safari/" in ua)
                if ok and path == page and phase == "no_request":
                    phase, first_ua = "initial_only", ua
                    resource = "html"
                    status, mime = "200 OK", "text/html; charset=utf-8"
                    body = ('<!doctype html><title>Local probe</title>'
                            '<link rel="stylesheet" href="' + style + '">').encode("ascii")
                elif ok and path == style and phase == "initial_only" and ua == first_ua:
                    phase = "ordered_pair"
                    resource = "css"
                    status, mime, body = "200 OK", "text/css", b"body{color:inherit}"
                else:
                    phase = "invalid"
                    observed.set()
            header = (f"HTTP/1.0 {status}\r\nContent-Type: {mime}\r\n"
                      f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                      "Content-Security-Policy: default-src 'none'; style-src 'self'\r\n"
                      "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n")
            writer.write(header.encode("ascii") + body)
            await writer.drain()
            if resource is not None:
                # Host-side write/backpressure receipt, not TCP ACK, rendered
                # CSS, visible Safari UI, TLS, conversation or device proof.
                host_write_completed[resource] = True
                if phase == "ordered_pair" and all(host_write_completed.values()):
                    observed.set()
        except (ConnectionError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    def accept(reader, writer):
        if closing:
            writer.close()
            return
        task = asyncio.create_task(handle(reader, writer))
        handlers[task] = writer
        task.add_done_callback(lambda done: handlers.pop(done, None))

    # Bind but do not accept until the exact Host value is installed.
    server = await asyncio.start_server(accept, "127.0.0.1", 0, limit=8192, start_serving=False)
    host = "127.0.0.1:" + str(server.sockets[0].getsockname()[1])
    dispatch_state = "not_started"
    try:
        async with asyncio.timeout_at(asyncio.get_running_loop().time() + max(0, deadline - time.monotonic())):
            await server.start_serving()
            dispatch_state = "started"
            code = await dispatch(device, "http://" + host + page)
            dispatch_state = "exited"
            if code == 0:
                await observed.wait()
    except TimeoutError:
        if dispatch_state == "started":
            dispatch_state = "timed_out"
    except OSError:
        dispatch_state = "unavailable"
    finally:
        closing = True
        server.close()
        pending = tuple(handlers)
        for task in pending:
            handlers[task].close()
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await server.wait_closed()
    outcome = phase
    if code != 0:
        outcome = "dispatch_failed"
    elif phase == "ordered_pair" and not all(host_write_completed.values()):
        outcome = "response_write_unconfirmed"
    return {"dispatch": dispatch_state, "exit_code": code, "receipt": phase,
            "host_write_completed": host_write_completed, "outcome": outcome,
            "elapsed_s": round(time.monotonic() - started, 3)}
