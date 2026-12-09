"""Network fixtures are synthetic; no real provider, account, model or image is contacted."""
import contextlib
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from model_transport import ModelTransport, ModelError

MESSAGES = [{"role": "user", "content": "明天穿什么？"}]
PATH = "/v1/chat/completions"


def profile(url="http://127.0.0.1" + PATH, kind="TEXT", **kwargs):
    env = {"WARDROBE_" + kind + "_URL": url, "WARDROBE_" + kind + "_MODEL": "fixture/model"}
    env.update(kwargs)
    return env


def answer(content="{}", **extra):
    msg = {"role": "assistant", "content": content}
    msg.update(extra)
    return json.dumps({"choices": [{"message": msg, "finish_reason": "stop"}]}).encode()


@contextlib.contextmanager
def fixture(responder):
    class Server(ThreadingHTTPServer):
        daemon_threads = True

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                responder(self, data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port) + PATH
        finally:
            server.shutdown()
            thread.join(2)


def send(handler, body, status=200, **headers):
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    for key, value in headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(body)


class TransportTests(unittest.TestCase):
    def test_default_off_and_profiles_separate(self):
        for kind in ("text", "vision", "other"):
            self.assertFalse(ModelTransport.from_env({}).enabled(kind))
        with self.assertRaises(ModelError):
            ModelTransport.from_env({}).complete("text", MESSAGES)
        client = ModelTransport.from_env(profile(kind="VISION"))
        self.assertTrue(client.enabled("vision"))
        self.assertFalse(client.enabled("text"))
        with patch.dict("os.environ", profile(), clear=True):
            self.assertTrue(ModelTransport.from_env().enabled("text"))

    def test_valid_literal_urls(self):
        for host in ("localhost", "127.0.0.5:8000", "10.1.2.3", "172.16.0.4:9443", "172.31.255.254", "192.168.0.2", "[::1]"):
            with self.subTest(host=host):
                self.assertTrue(ModelTransport.from_env(profile("https://" + host + PATH)).enabled("text"))

    def test_bad_urls_are_configuration_failures(self):
        urls = ["http://" + host + PATH for host in (
            "169.254.169.254", "100.64.0.1", "0.0.0.0", "172.32.0.1", "8.8.8.8", "router.lan", "localhost.example",
            "127.0.0.1.", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:080", "user@127.0.0.1",
            "127.1", "0177.0.0.1", "2130706433", "[::ffff:127.0.0.1]", "[fe80::1]")] + [
            "https://localhost" + PATH + "?secret", "http://127.0.0.1" + PATH + "#a", "http://localhost//v1/chat/completions",
            "file://localhost" + PATH, "http://localhost" + PATH + "\n", "http://localhost/v1"]
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ModelError):
                ModelTransport.from_env(profile(url))

    def test_missing_or_bad_configuration_does_not_echo_details(self):
        for env in ({"WARDROBE_TEXT_MODEL": "secret-fixture"}, {"WARDROBE_VISION_API_KEY": "secret-fixture"},
                    profile(WARDROBE_TEXT_API_KEY="secret-fixture\nx"), profile(WARDROBE_TEXT_MODEL="secret-fixture\t")):
            with self.assertRaises(ModelError) as raised:
                ModelTransport.from_env(env)
            self.assertNotIn("secret-fixture", str(raised.exception))

    def test_actual_post_is_minimal_and_ignores_system_proxy(self):
        seen = []
        def good(h, body):
            seen.append((h.path, h.headers["Authorization"], body))
            send(h, answer("  一个建议。 "))

        with fixture(good) as url, patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}):
            c = ModelTransport.from_env(profile(url.replace("127.0.0.1", "localhost"), WARDROBE_TEXT_API_KEY="fixture-key"))
            self.assertEqual(c.complete("text", MESSAGES), "一个建议。")
        self.assertEqual(len(seen), 1)
        path, auth, req = seen[0]
        self.assertEqual((path, auth, req["model"], req["messages"], req["stream"]), (PATH, "Bearer fixture-key", "fixture/model", MESSAGES, False))
        self.assertNotIn("tools", req)

    def test_vision_posts_inline_images_and_uses_separate_model(self):
        seen = []
        def good(h, body):
            seen.append((h.headers.get("Authorization"), body))
            send(h, answer())
        with fixture(good) as url:
            env = {**profile(), **profile(url, kind="VISION", WARDROBE_VISION_MODEL="fixture-vision")}
            msgs = [{"role": "user", "content": [{"type":"text","text":"describe"},
                        {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,YWJj","detail":"low"}}]}]
            self.assertEqual(ModelTransport.from_env(env).complete("vision", msgs), "{}")
        self.assertEqual(seen[0][0], None)
        self.assertEqual((seen[0][1]["model"], seen[0][1]["messages"]), ("fixture-vision", msgs))

    def test_rejects_untrusted_messages_before_any_connection(self):
        c = ModelTransport.from_env({**profile(), **profile(kind="VISION")})
        with patch("model_transport.http.client.HTTPConnection") as connect:
            for kind, msgs in [
                    ("text", []), ("text", [{"role": "tool", "content": "x"}]),
                    ("text", [{"role":"assistant","content":"x","tool_calls":[]}]),
                    ("text", [{"role":"user","content":[{"type":"text","text":"photo"}]}]),
                    ("vision", [{"role":"user","content":[{"type":"image_url","image_url":{"url":"https://example.invalid/p"}}]}])]:
                with self.subTest(kind=kind, msgs=msgs), self.assertRaises(ModelError):
                    c.complete(kind, msgs)
            c.REQUEST_LIMIT = 15
            with self.assertRaises(ModelError):
                c.complete("text", MESSAGES)
        connect.assert_not_called()

    def test_invalid_and_tool_responses_are_not_interpreted(self):
        bad = [b"not JSON", b"\xff", b"{}", answer(None, reasoning_content="internal"), answer(" "),
               answer("<think>reasoning only</think>"), answer("{}", tool_calls=[{"id":"x"}]), answer("{}", function_call={"name":"x"}),
               answer("{}", refusal="no"), answer("{}", role="tool"), answer("{}").replace(b'"stop"', b'"length"')]
        for body in bad:
            with self.subTest(body=body), fixture(lambda h, b: send(h, body)) as url:
                with self.assertRaises(ModelError):
                    ModelTransport.from_env(profile(url)).complete("text", MESSAGES)

    def test_response_and_declared_size_limits(self):
        for headers, content in (({}, b"a" * 513), ({"Content-Length": "9999"}, b"x"),
                                 ({"Content-Length": "500"}, answer()), ({"Content-Encoding":"gzip"}, b"x")):
            with fixture(lambda h, b: send(h, content, **headers)) as url:
                c = ModelTransport.from_env(profile(url))
                c.RESPONSE_LIMIT = 512
                with self.assertRaises(ModelError):
                    c.complete("text", MESSAGES)

    def test_redirects_and_failures_are_generic_and_never_retried(self):
        seen = []
        def redirect(h, data):
            seen.append(h.path)
            send(h, b"private provider error", 302, Location="/another")
        with fixture(redirect) as url, self.assertRaises(ModelError) as raised:
            ModelTransport.from_env(profile(url)).complete("text", MESSAGES)
        self.assertNotIn("private provider error", str(raised.exception))
        self.assertEqual(seen, [PATH])

    def test_busy_is_nonqueued_and_slot_released(self):
        entered, release = threading.Event(), threading.Event()
        def responder(h, data):
            entered.set()
            release.wait(3)
            send(h, answer())
        with fixture(responder) as url, patch.object(ModelTransport, "SLOTS", 1):
            c = ModelTransport.from_env(profile(url))
            result = []
            first = threading.Thread(target=lambda: result.append(c.complete("text", MESSAGES)), daemon=True)
            first.start()
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaisesRegex(ModelError, "忙"):
                    c.complete("text", MESSAGES)
            finally:
                release.set()
                first.join(3)
            self.assertEqual(result, ["{}"])
            self.assertEqual(c.complete("text", MESSAGES), "{}")

    def test_overall_deadline_includes_trickling_body(self):
        def responder(h, data):
            h.send_response(200)
            h.end_headers()
            for byte in answer():
                h.wfile.write(bytes([byte]))
                h.wfile.flush()
                time.sleep(0.02)
        with fixture(responder) as url:
            c = ModelTransport.from_env(profile(url))
            c.DEADLINE = 0.15
            start = time.monotonic()
            with self.assertRaises(ModelError):
                c.complete("text", MESSAGES)
            self.assertLess(time.monotonic() - start, 1.1)


if __name__ == "__main__":
    unittest.main()

