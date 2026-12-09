"""Strict loopback-only OpenAI-compatible E2E fixture. No secrets or external calls."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json

calls = {"text": 0, "vision": 0, "photo_in_text": False}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def json(self, result):
        raw = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/stats":
            self.send_error(404)
            return
        self.json(calls)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length"))))
        model = payload.get("model")
        if model == "synthetic-text":
            calls["text"] += 1
            messages = payload.get("messages", [])
            user = messages[-1]["content"]
            if not isinstance(user, str) or "data:image/" in user:
                calls["photo_in_text"] = True
                self.send_error(400)
                return
            text = json.loads(user)["text"]
            if "合成故障" in text:
                choice = {"kind":"save","text":"不得执行","keep":False,"category":None,"criteria":{}}
            else:
                # Deliberately maps a paraphrase not covered by the older fixed parser.
                choice = {"kind":"swap","text":"换成白色平底鞋","category":"shoes","keep":True,
                          "criteria":{"heel":"flat","colors":["白色"]}}
        elif model == "synthetic-vision":
            messages = payload.get("messages", [])
            content = messages[-1]["content"]
            if not any(part.get("image_url", {}).get("url", "").startswith("data:image/jpeg;base64,")
                       for part in content):
                self.send_error(400)
                return
            calls["vision"] += 1
            choice = {"category":"top","color":"红色","style":"smart","warmth":"medium","name":"合成衬衫","confidence":.9}
        else:
            self.send_error(400)
            return
        self.json({"choices":[{"finish_reason":"stop","message":{"role":"assistant",
                    "content":json.dumps(choice,ensure_ascii=False)}}]})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8921)
    with ThreadingHTTPServer(("127.0.0.1", p.parse_args().port), Fixture) as server:
        server.serve_forever()
