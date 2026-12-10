"""App-side permission boundary; tests never reach a real model service."""
import http.client
from http.server import ThreadingHTTPServer
import json
import threading
import unittest

from start import Handler, local_http_origin
from model_transport import ModelTransport, _request_bytes


class FixtureModel:
    def __init__(self):
        self.calls = []

    def enabled(self, kind):
        return True

    def complete(self, kind, messages):
        self.calls.append((kind, messages))
        return json.dumps({"kind":"swap","category":"shoes","keep":True,
                           "text":"换成平底鞋","criteria":{"heel":"flat"}}, ensure_ascii=False)


class TestModelAPI(unittest.TestCase):
    def setUp(self):
        s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        s.models = FixtureModel()
        self.s = s
        self.port = s.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        task = threading.Thread(target=s.serve_forever, daemon=True, kwargs={"poll_interval":.01})
        task.start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)

    def request(self, path, *, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            c.request("GET" if body is None else "POST", path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def post(self, path="/api/model/intent", body=b'{"text":"Change the shoes"}', **headers):
        changes = {k.replace("_", "-"):v for k,v in headers.items()}
        request_headers = {"Content-Type":"application/json","Origin":self.origin,"X-Wardrobe-Client":"wardrobe-v1"}
        request_headers.update(changes)
        return self.request(path, body=body, headers=request_headers)

    def test_invalid_vision_does_not_disable_valid_text(self):
        client = ModelTransport.from_env({"WARDROBE_TEXT_URL":"http://127.0.0.1:11434/v1/chat/completions",
                                          "WARDROBE_TEXT_MODEL":"valid",
                                          "WARDROBE_VISION_MODEL":"missing endpoint"}, strict=False)
        self.assertTrue(client.enabled("text"))
        self.assertFalse(client.enabled("vision"))
        self.assertEqual(client.invalid_profiles, ("vision",))

    def test_portable_defaults_and_optional_json_mode(self):
        args = ("fixture","text",[{"role":"user","content":"fixture"}],10000)
        self.assertNotIn("response_format",json.loads(_request_bytes(*args)))
        self.assertEqual(json.loads(_request_bytes(*args, json_mode=True))["response_format"],
                         {"type":"json_object"})

    def test_capabilities_and_good_request_expose_no_service_metadata(self):
        self.assertEqual(self.request("/api/model/capabilities"), (200, {"text":True,"vision":True}))
        status, data = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(data["result"]["kind"], "swap")
        self.assertEqual(data["result"]["criteria"], {"heel":"flat"})
        self.assertEqual(len(self.s.models.calls), 1)
        self.assertEqual(self.s.models.calls[0][0], "text")

    def test_wrong_origin_and_untrusted_host_cannot_reach_model(self):
        self.assertEqual(self.post(Origin="https://different.invalid")[0], 403)
        self.assertEqual(self.post(Host=f"another.invalid:{self.port}",
                                   Origin=f"http://another.invalid:{self.port}")[0], 403)
        self.assertEqual(self.post(Sec_Fetch_Site="cross-site")[0], 403)
        self.assertEqual(self.s.models.calls, [])
        self.assertIsNone(local_http_origin("169.254.169.254:80", 80))

    def test_vision_explicit_and_no_remote_image_inputs(self):
        self.assertEqual(self.post("/api/model/vision", body=b'{"image":"https://example.invalid/photo.jpg"}')[0],403)
        self.assertEqual(self.post("/api/model/vision", body=b'{"image":"https://example.invalid/photo.jpg"}',
                                   X_Wardrobe_Photo_Consent="this-photo")[0],400)
        self.assertEqual(self.s.models.calls, [])

    def test_bad_and_oversized_inputs_rejected(self):
        self.assertEqual(self.post(body=b'{"text":"one","text":"two"}')[0], 400)
        self.assertEqual(self.post(body=b'{"text":"one","image":"not a text prompt"}')[0],400)
        self.assertEqual(self.post(body=b'x' * (12*1024+1))[0],413)
        self.assertEqual(self.s.models.calls, [])

    def test_offline_defaults_and_unauthorized_model_result(self):
        self.s.models = None
        self.assertEqual(self.request("/api/model/capabilities"), (200,{"text":False,"vision":False}))
        self.assertEqual(self.post()[0], 503)
        self.s.models = FixtureModel()
        self.s.models.complete = lambda *args: '{"kind":"save","text":"go","category":null,"keep":false,"criteria":{}}'
        self.assertEqual(self.post()[0], 502)


if __name__ == "__main__":
    unittest.main()
