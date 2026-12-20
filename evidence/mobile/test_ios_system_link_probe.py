"""Pure/loopback contract tests. Never dispatch to a simulator."""
import asyncio
import re
import subprocess
import unittest
from unittest import mock
from urllib.parse import urlsplit

import ios_system_link_probe as p

HELP = subprocess.CompletedProcess(["xcrun", "simctl", "help", "openurl"], 0)
DEVICE = "41E8DE72-F93E-48B5-91E9-A86D4297A0FD"
UA = "Mozilla/5.0 (iPhone) AppleWebKit/605.1 Mobile/15E148 Safari/604.1"


def fresh(output=DEVICE):
    return subprocess.CompletedProcess([
        "xcrun", "simctl", "create", "Disposable Personal Agent Probe",
        "com.apple.CoreSimulator.SimDeviceType.iPhone-17",
        "com.apple.CoreSimulator.SimRuntime.iOS-26-4"], 0, output + "\n")


async def request(url, *, path=None, host=None, ua=UA, extra="", method="GET"):
    u = urlsplit(url)
    assert u.hostname == "127.0.0.1" and u.scheme == "http"
    reader, writer = await asyncio.open_connection(u.hostname, u.port)
    try:
        writer.write((f"{method} {path or u.path} HTTP/1.1\r\nHost: {host or u.netloc}\r\n"
                      f"User-Agent: {ua}\r\n{extra}\r\n").encode("ascii"))
        await writer.drain()
        return await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_explicit_id_required_before_dispatch(self):
        calls = mock.AsyncMock()
        for receipt in (DEVICE, fresh("booted"), fresh("default"), fresh(""),
                        fresh(DEVICE + "\n" + DEVICE), subprocess.CompletedProcess([], 0, DEVICE)):
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                await p.probe(receipt, HELP, dispatch=calls)
        bad = fresh()
        bad.returncode = 1
        with self.assertRaises(ValueError):
            await p.probe(bad, HELP, dispatch=calls)
        with self.assertRaises(ValueError):
            await p.probe(fresh(), subprocess.CompletedProcess(HELP.args, 1), dispatch=calls)
        calls.assert_not_called()

    async def test_no_retry_no_request_deadline(self):
        dispatch = mock.AsyncMock(return_value=0)
        result = await p.probe(fresh(), HELP, seconds=.08, dispatch=dispatch)
        self.assertEqual((result["dispatch"], result["outcome"]), ("exited", "no_request"))
        self.assertLess(result["elapsed_s"], .8)
        dispatch.assert_awaited_once()

    async def test_initial_not_a_pair_and_no_nonce_in_result(self):
        urls = []
        async def initial(device, url):
            urls.append(url)
            self.assertEqual(device, DEVICE)
            body = await request(url)
            self.assertIn(b"Cache-Control: no-store", body)
            self.assertNotIn(b"Set-Cookie", body)
            return 0
        result = await p.probe(fresh(), HELP, seconds=.12, dispatch=initial)
        self.assertEqual(result["outcome"], "initial_only")
        self.assertEqual(result["host_write_completed"], {"html": True, "css": False})
        self.assertNotIn(urlsplit(urls[0]).path, repr(result))

    async def test_ordered_pair_discovered_only_from_html(self):
        paths = []
        async def both(_, url):
            first = await request(url)
            self.assertIn(b"HTTP/1.0 200", first)
            style = re.search(rb'<link rel="stylesheet" href="(/[-a-zA-Z0-9_]+\.css)">', first)[1].decode()
            self.assertNotEqual(style[:-4], urlsplit(url).path)
            self.assertNotIn(b"<script", first)
            self.assertIn(b"style-src 'self'", first)
            self.assertIn(b"text/css", await request(url, path=style))
            paths.extend((urlsplit(url).path, style))
            return 0
        for _ in range(2):
            result = await p.probe(fresh(), HELP, seconds=1, dispatch=both)
            self.assertEqual((result["receipt"], result["dispatch"], result["outcome"]),
                             ("ordered_pair", "exited", "ordered_pair"))
            self.assertEqual(result["host_write_completed"], {"html": True, "css": True})
        self.assertEqual(len(set(paths)), 4)

    async def test_style_request_before_stalled_host_write_cannot_pass(self):
        original = asyncio.StreamWriter.drain
        style_requested = False
        host_port = None
        started_css_write = asyncio.Event()

        async def block_only_host_css(writer):
            if style_requested and writer.get_extra_info("sockname")[1] == host_port:
                started_css_write.set()
                await asyncio.Event().wait()
            return await original(writer)

        async def both(_, url):
            nonlocal style_requested, host_port
            u = urlsplit(url)
            host_port = u.port
            html = await request(url)
            style = re.search(rb'href="([^"]+)"', html)[1].decode()
            style_requested = True
            _, css = await asyncio.open_connection(u.hostname, u.port)
            try:
                css.write((f"GET {style} HTTP/1.1\r\nHost: {u.netloc}\r\n"
                           f"User-Agent: {UA}\r\n\r\n").encode("ascii"))
                await css.drain()
                await started_css_write.wait()
                return 0
            finally:
                css.close()
                await css.wait_closed()

        with mock.patch.object(asyncio.StreamWriter, "drain", new=block_only_host_css):
            result = await p.probe(fresh(), HELP, seconds=.5, dispatch=both)
        self.assertEqual((result["dispatch"], result["exit_code"], result["receipt"],
                          result["outcome"], result["host_write_completed"]),
                         ("exited", 0, "ordered_pair", "response_write_unconfirmed",
                          {"html": True, "css": False}))
        self.assertLess(result["elapsed_s"], 1.5)

    async def test_wrong_headers_or_method_cannot_advance(self):
        for kwargs in ({"host":"localhost"}, {"ua":"curl/1"}, {"method":"POST"},
                       {"extra":"Host: bad\r\n"}, {"extra":"Cookie: example=synthetic\r\n"}):
            async def wrong(_, url):
                self.assertIn(b"404 Not Found", await request(url, **kwargs))
                return 0
            with self.subTest(kwargs=kwargs):
                self.assertEqual((await p.probe(fresh(), HELP, seconds=1, dispatch=wrong))["outcome"], "invalid")

    async def test_unrelated_404_does_not_count(self):
        async def other(_, url):
            self.assertIn(b"404 Not Found", await request(url, path="/favicon.ico"))
            return 0
        self.assertEqual((await p.probe(fresh(), HELP, seconds=.08, dispatch=other))["outcome"], "no_request")

    async def test_wrong_order_or_browser_identity(self):
        for mode in ("style_first", "different_ua", "double_html"):
            async def wrong(_, url):
                if mode == "style_first":
                    await request(url, path="/bbbb.css")
                else:
                    first = await request(url)
                    style = re.search(rb'href="([^"]+)"', first)[1].decode()
                    if mode == "different_ua":
                        await request(url, path=style, ua=UA + " other")
                    else:
                        await request(url)
                return 0
            with self.subTest(mode=mode), mock.patch.object(p.secrets, "token_urlsafe", side_effect=["aaaa","bbbb"]):
                self.assertEqual((await p.probe(fresh(), HELP, seconds=1, dispatch=wrong))["outcome"], "invalid")

    async def test_nonzero_exit_trumps_partial_receipts(self):
        async def failed(_, url):
            await request(url)
            return 9
        result = await p.probe(fresh(), HELP, seconds=1, dispatch=failed)
        self.assertEqual((result["outcome"], result["exit_code"], result["receipt"]),
                         ("dispatch_failed", 9, "initial_only"))

    async def test_hanging_dispatch_and_partial_socket_are_closed(self):
        opened = []
        async def hang(_, url):
            u = urlsplit(url)
            reader, writer = await asyncio.open_connection(u.hostname, u.port)
            opened.append((reader, writer, u.port))
            writer.write(b"GET ")
            await writer.drain()
            await asyncio.Event().wait()
        result = await p.probe(fresh(), HELP, seconds=.12, dispatch=hang)
        self.assertEqual((result["dispatch"], result["outcome"]), ("timed_out", "dispatch_failed"))
        reader, writer, port = opened[0]
        self.assertEqual(await asyncio.wait_for(reader.read(1), .5), b"")
        writer.close()
        await writer.wait_closed()
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", port)

    async def test_bounds_and_stock_one_exact_operation_without_running_it(self):
        for seconds in (-1, 0, 121, True, float("nan")):
            with self.assertRaises(ValueError):
                await p.probe(fresh(), HELP, seconds=seconds, dispatch=mock.AsyncMock())
        url = "http://127.0.0.1:49999/" + "A" * 32
        fake = mock.Mock(returncode=0, wait=mock.AsyncMock(return_value=0))
        with mock.patch.object(p.asyncio, "create_subprocess_exec", new_callable=mock.AsyncMock, return_value=fake) as spawn:
            self.assertEqual(await p._stock_dispatch(DEVICE, url), 0)
            self.assertEqual(spawn.await_args.args, ("xcrun", "simctl", "openurl", DEVICE, url))
            for bad_id, bad_url in (("booted", url), (DEVICE, "https://example.invalid/"), (DEVICE, "file:///tmp/x")):
                with self.assertRaises(ValueError):
                    await p._stock_dispatch(bad_id, bad_url)
            spawn.assert_awaited_once()
