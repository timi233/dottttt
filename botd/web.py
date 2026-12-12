"""Local dashboard + JSON API. Loopback only; no file path ever comes from the client.

Writes require the custom header `X-Botd: 1` (a cross-site form cannot set it)
and a loopback Host header (blocks DNS rebinding).
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
from urllib.parse import parse_qs, unquote, urlsplit

from . import memory as mem
from .cron import describe

log = logging.getLogger("botd.web")
DASHBOARD = Path(__file__).with_name("dashboard.html")
MAX_BODY = 256 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


class Api:
    def __init__(self, app):
        self.app = app

    @property
    def engine(self):
        return self.app.engine

    def state(self):
        reg = self.engine.registry
        store = self.engine.store
        nxt = self.app.scheduler.next_runs() if self.app.scheduler else {}
        running = {name for kind, name in self.engine.running_jobs() if kind == "job"}
        jobs = []
        for job in reg.jobs.values():
            last = store.last_run(job.name)
            jobs.append({
                "name": job.name, "bot": job.bot, "kind": job.kind, "description": job.description,
                "schedule": job.cron.text, "schedule_text": describe(job.cron.text),
                "enabled": job.enabled, "running": job.name in running,
                "next_run": nxt[job.name].isoformat() if job.name in nxt else None,
                "actions": sorted(job.actions),
                "last": {k: last[k] for k in ("id", "status", "level", "verdict", "summary",
                                              "started_at", "finished_at")} if last else None,
            })
        bots = [{"name": b.name, "model": b.model, "review_model": b.review_model,
                 "description": b.description,
                 "jobs": [j.name for j in reg.jobs.values() if j.bot == b.name]}
                for b in reg.bots.values()]
        s = reg.settings
        return {
            "home": str(s.home), "timezone": str(s.tz),
            "models": {"default": s.models.default, "review": s.models.review},
            "runner": self.engine.runner.name, "notifier": self.engine.notifier.channel,
            "bots": bots, "jobs": jobs, "errors": reg.errors,
            "approvals": store.approvals(state="pending"),
            "notifications": store.notifications(limit=15),
        }

    def bot_files(self, name):
        bot = self.engine.registry.bots[name]
        notes = sorted((p.stem for p in bot.notes_dir.glob("*.md")), reverse=True)[:14]
        soul, memory = bot.soul(), bot.memory()
        return {"name": name, "soul": soul, "soul_sha": mem.sha(soul),
                "memory": memory, "memory_sha": mem.sha(memory), "notes": notes}

    def note(self, name, day):
        bot = self.engine.registry.bots[name]
        if day not in {p.stem for p in bot.notes_dir.glob("*.md")}:
            raise KeyError(day)
        return {"day": day, "text": (bot.notes_dir / f"{day}.md").read_text(encoding="utf-8")}

    def save_bot_file(self, name, body):
        bot = self.engine.registry.bots[name]
        which = body.get("file")
        path = {"soul": bot.soul_path, "memory": bot.memory_path}.get(which)
        text = body.get("text")
        if path is None or not isinstance(text, str) or len(text) > 64 * 1024:
            raise ValueError("file 只能是 soul 或 memory，text 不超过 64 KiB")
        if which == "soul" and not text.strip():
            raise ValueError("SOUL.md 不能为空")
        mem.write_checked(path, text, body.get("expected_sha", ""))
        return self.bot_files(name)


class App:
    def __init__(self, engine, scheduler, reload_fn=None):
        self.engine = engine
        self.scheduler = scheduler
        self.reload_fn = reload_fn
        self.api = Api(self)

    def serve(self, host, port):
        app = self

        class Handler(_Handler):
            pass
        Handler.app = app
        server = ThreadingHTTPServer((host, port), Handler)
        server.daemon_threads = True
        return server


class _Handler(BaseHTTPRequestHandler):
    app = None
    server_version = "botd"

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.address_string(), fmt % args)

    # ---- plumbing ------------------------------------------------------
    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in LOOPBACK_HOSTS

    def _send(self, status, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._send(status, {"error": message})

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("请求太大")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("请求体应为 JSON 对象")
        return data

    def _parts(self):
        url = urlsplit(self.path)
        return [unquote(p) for p in url.path.split("/") if p], parse_qs(url.query)

    # ---- routes --------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._error(403, "只接受本机访问")
        parts, query = self._parts()
        api = self.app.api
        try:
            if parts == []:
                return self._send(200, DASHBOARD.read_bytes(), "text/html; charset=utf-8")
            if parts == ["api", "state"]:
                return self._send(200, api.state())
            if parts == ["api", "runs"]:
                q = {k: v[0] for k, v in query.items()}
                return self._send(200, self.app.engine.store.runs(
                    job=q.get("job"), bot=q.get("bot"), limit=min(int(q.get("limit", 50)), 200)))
            if len(parts) == 3 and parts[:2] == ["api", "runs"]:
                run = self.app.engine.store.run(parts[2])
                return self._send(200, run) if run else self._error(404, "没有这条运行记录")
            if len(parts) == 4 and parts[:2] == ["api", "bots"] and parts[3] == "files":
                return self._send(200, api.bot_files(parts[2]))
            if len(parts) == 5 and parts[:2] == ["api", "bots"] and parts[3] == "notes":
                return self._send(200, api.note(parts[2], parts[4]))
            if parts == ["api", "approvals"]:
                return self._send(200, self.app.engine.store.approvals())
        except KeyError:
            return self._error(404, "找不到")
        except ValueError as exc:
            return self._error(400, str(exc))
        return self._error(404, "找不到")

    def do_POST(self):
        if not self._host_ok():
            return self._error(403, "只接受本机访问")
        if self.headers.get("X-Botd") != "1":
            return self._error(403, "缺少 X-Botd 请求头")
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).hostname not in {"127.0.0.1", "localhost", "::1"}:
            return self._error(403, "来源不是本机")
        parts, _ = self._parts()
        app = self.app
        try:
            body = self._body()
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "run":
                app.scheduler.run_now(parts[2])
                return self._send(202, {"queued": parts[2]})
            if len(parts) == 4 and parts[:2] == ["api", "bots"] and parts[3] == "files":
                return self._send(200, app.api.save_bot_file(parts[2], body))
            if len(parts) == 4 and parts[:2] == ["api", "bots"] and parts[3] == "ask":
                question = body.get("question")
                if not isinstance(question, str) or not question.strip() or len(question) > 4000:
                    raise ValueError("问题不能为空，且不超过 4000 字")
                name = parts[2]
                app.engine.registry.bots[name]  # 404 early
                threading.Thread(target=app.engine.ask, args=(name, question), daemon=True).start()
                return self._send(202, {"asked": name})
            if len(parts) == 3 and parts[:2] == ["api", "approvals"]:
                approve = body.get("approve")
                if not isinstance(approve, bool) or not isinstance(body.get("binding"), str):
                    raise ValueError("需要 approve（true/false）和 binding")
                approval, message = app.engine.decide(parts[2], approve=approve,
                                                      binding=body["binding"])
                if approval is None:
                    return self._error(409, message)
                return self._send(200, {"approval": approval, "message": message})
            if parts == ["api", "reload"]:
                if not app.reload_fn:
                    return self._error(400, "不支持重载")
                return self._send(200, {"errors": app.reload_fn()})
        except KeyError:
            return self._error(404, "找不到")
        except mem.Conflict as exc:
            return self._error(409, str(exc))
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, str(exc))
        return self._error(404, "找不到")
