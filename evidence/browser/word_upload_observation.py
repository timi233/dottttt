"""Failure-only, redacted observation of the existing browser Word upload gate.

No product hooks, no additional service requests, no retries, no raw payloads,
paths or source strings in the report. Network events describe the browser's
view only, not the state of a SQLite transaction or server worker.
"""
from contextlib import contextmanager
import json
from time import monotonic


# This DOM snapshot reads just the current presentation; no refresh or action.
# Classify fixed application copy rather than printing any notice/error string.
DOM = """id => {
 const e = x => document.getElementById(x);
 const states = {'收集中':'collecting','已排队':'queued','处理中':'running','已完成':'complete','失败':'failed'};
 const shown = e('state')?.textContent;
 const count = /^已就绪 (\\d+) \\/ (\\d+)$/.exec(e('counts')?.textContent || '');
 const notice = e('notice')?.textContent || '';
 const progress = /^正在(准备|提交)第 (\\d+) \\/ (\\d+) 个附件，/.exec(notice);
 const category = progress ? (progress[1]==='准备'?'preparing':'submitting') :
   !notice?'empty':notice.includes('没有收到匹配')?'receipt_mismatch':
   notice.includes('暂时无法核对收件记录')?'reconcile_unavailable':
   notice.includes('所选文件超出剩余名额')?'capacity_rejected':
   notice.includes('超过 256 KiB')?'size_rejected':
   notice.startsWith('附件已添加')?'files_added':
   notice.startsWith('无法连接本机服务')?'read_unavailable':'other';
 return {selected:typeof selected==='string'?selected===id:null,
  state:Object.hasOwn(states,shown)?states[shown]:'unknown',
  ready:count&&Number(count[1])<=32?Number(count[1]):null,
  expected:count&&Number(count[2])<=32?Number(count[2]):null,
  picked:e('picker')?.files.length ?? null,
  upload_disabled:e('upload')?.disabled ?? null,
  notice:category,position:progress&&Number(progress[2])<=32?Number(progress[2]):null,
  total:progress&&Number(progress[3])<=32?Number(progress[3]):null};
}"""


class WordUploadObservation:
    def __init__(self, page, origin, batch):
        self.page, self.batch = page, batch
        self.upload = origin + "/api/tasks/" + batch + "/files"
        self.exact = origin + "/api/tasks/" + batch
        self.list = origin + "/api/tasks"
        self.start = monotonic()
        self.events, self.finished = [], []
        self.overflow = 0

    def _route(self, request):
        return ("upload" if request.method == "POST" and request.url == self.upload
                else "exact" if request.method == "GET" and request.url == self.exact
                else "list" if request.method == "GET" and request.url == self.list
                else None)

    def _event(self, request, phase, status=None):
        scope = self._route(request)
        if scope is None:
            return
        if len(self.events) >= 48:
            self.overflow += 1
            return
        item = {"route": scope, "phase": phase,
                "ms": int((monotonic() - self.start) * 1000)}
        if type(status) is int and 100 <= status <= 599:
            item["status"] = status
        self.events.append(item)
        if scope == "upload" and phase == "finished" and len(self.finished) < 6:
            self.finished.append(request)

    @contextmanager
    def watch(self):
        handlers = {
            "request": lambda r: self._event(r, "request"),
            "response": lambda r: self._event(r.request, "headers", r.status),
            "requestfinished": lambda r: self._event(r, "finished"),
            "requestfailed": lambda r: self._event(r, "failed"),
        }
        for name, handler in handlers.items():
            self.page.on(name, handler)
        try:
            yield self
        finally:
            for name, handler in handlers.items():
                self.page.remove_listener(name, handler)

    def report(self):
        # Inspect only already-finished responses. This is the browser's
        # existing receipt, not a new GET. Never print a body or exception text.
        # Freeze the observed wire before any browser RPC used for diagnostics.
        # The DOM is a post-failure sample, not proof it was still unchanged
        # at the moment Playwright's matcher expired.
        events, overflow, finished = list(self.events), self.overflow, list(self.finished)
        try:
            dom = self.page.evaluate(DOM, self.batch)
        except Exception:
            dom = {"snapshot": "unavailable"}
        receipts = []
        for request in finished:
            try:
                row = request.response().json()
                state = row.get("state")
                ready = row.get("ready")
                files = row.get("files")
                receipts.append({"same_task": row.get("batch_id") == self.batch,
                                 "state": state if state in ("collecting", "queued", "running", "complete", "failed") else "unknown",
                                 "ready": ready if type(ready) is int and 0 <= ready <= 32 else None,
                                 "files": len(files) if isinstance(files, list) and len(files) <= 32 else None})
            except Exception:
                receipts.append({"snapshot": "unavailable"})
        return json.dumps({"events": events, "overflow": overflow,
                           "finished_receipts": receipts, "ui": dom}, ensure_ascii=True,
                          separators=(",", ":"))
