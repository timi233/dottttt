"""Native local client for Dottttt. Run the service, then: python desktop.py"""
import argparse
import base64
import hashlib
import http.client
import json
import queue
import threading
from pathlib import Path
from urllib.parse import quote

from literal_fields import FIELD_LABEL
from result_export import (MODEL_ATTACHMENT_LABEL, MODEL_ATTACHMENT_NOTE, OFFLINE_ATTACHMENT_LABEL,
                           SOURCE_RECORD_NOTE, SOURCE_RECORD_TITLE)

EVIDENCE_EXAMPLE = "每份附件的负责人是谁？"
LIMIT = 256 * 1024
EXTENSIONS = (".txt", ".md", ".csv", ".tsv", ".json", ".log")
STATES = {"collecting": "收件中", "queued": "已排队", "running": "处理中",
          "complete": "已完成", "failed": "失败"}


class ClientError(Exception):
    pass


class LocalAPI:
    """No proxy, DNS, redirects, or non-loopback targets."""
    def __init__(self, port=8765):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("端口必须在 1 到 65535 之间")
        self.port = port

    def request(self, path, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8")
            conn.request("GET" if body is None else "POST", path, body=body,
                         headers={"Content-Type": "application/json", "Accept": "application/json"})
            response = conn.getresponse()
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ClientError("服务响应过大，未显示。")
            try:
                doc = json.loads(raw)
            except (ValueError, UnicodeError):
                raise ClientError(f"本机服务未返回 JSON（HTTP {response.status}）。") from None
            if not isinstance(doc, dict):
                raise ClientError("本机服务返回了意外的数据格式。")
            if not 200 <= response.status < 300:
                raise ClientError(str(doc.get("error") or f"HTTP {response.status}")[:500])
            return doc
        except (OSError, http.client.HTTPException) as exc:
            raise ClientError(f"未能连接或读取本机服务 127.0.0.1:{self.port}。请确认服务已启动，再刷新。") from exc
        finally:
            conn.close()

    @staticmethod
    def path(batch):
        if not isinstance(batch, str) or not batch or batch in (".", ".."):
            raise ClientError("任务编号无效。")
        return "/api/tasks/" + quote(batch, safe="")

    def tasks(self):
        items = self.request("/api/tasks").get("tasks")
        if not isinstance(items, list):
            raise ClientError("没有收到任务列表。")
        return items

    def create(self, instruction, expected):
        return self.request("/api/tasks", {"instruction": instruction, "expected": expected})

    def task(self, batch):
        return self.request(self.path(batch))

    def start(self, batch):
        return self.request(self.path(batch) + "/start", {})

    def upload(self, batch, path):
        p = Path(path)
        if p.suffix.lower() not in EXTENSIONS:
            raise ClientError(f"{p.name} 不是支持的 UTF-8 文本格式。")
        if not p.is_file():
            raise ClientError(f"不是可读取的文件：{p.name}")
        with p.open("rb") as f:
            raw = f.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ClientError(f"{p.name} 超出每个文件 256 KiB 的限制。")
        # Stable across restarts/retries; no absolute path leaves the desktop.
        key = hashlib.sha256()
        for part in (batch.encode(), str(p.resolve()).encode("utf-8", "surrogatepass"), raw):
            key.update(len(part).to_bytes(8, "big"))
            key.update(part)
        return self.request(self.path(batch) + "/files", {
            "event_id": "desktop-" + key.hexdigest(), "filename": p.name,
            "data": base64.b64encode(raw).decode("ascii")})


def count_value(text):
    if not text.strip():
        return None
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1 <= value <= 32:
        raise ClientError("预计文件数请填 1 至 32，或留空改为手动开始。")
    return value


def details(t):
    files = t.get("files") or []
    ready = t.get("ready", 0)
    target = t.get("expected")
    stage = STATES.get(t.get("state"), t.get("state", "未知"))
    lines = [f"状态：{stage}    已收：{ready} / {target if target is not None else '未指定'}", "",
             "任务说明", t.get("instruction", ""), "", "本批文件"]
    lines.extend(f"  {n}. {f['filename']}  " + ("✓" if f.get("status") == "ready" else "未就绪")
                 for n, f in enumerate(files, 1))
    if not files:
        lines.append("  纯文本任务，无需附件。" if target == 0 else "  尚未添加文件。可分多次选择，均归入本任务。")
    result = t.get("result") or {}
    if result:
        recorded = t.get("state") == "complete" and bool(result.get("files"))
        label = result.get("mode", "")
        if recorded:
            label = {"offline": OFFLINE_ATTACHMENT_LABEL, "local-model": MODEL_ATTACHMENT_LABEL, "literal-fields": FIELD_LABEL}.get(label, label)
        lines.extend(["", f"处理结果  ·  {label}"])
        if recorded and result.get("mode") == "local-model":
            lines.append(MODEL_ATTACHMENT_NOTE)
        lines.append(str(result.get("text") or ""))
        if recorded:
            lines.extend(["", SOURCE_RECORD_TITLE, SOURCE_RECORD_NOTE])
            lines.extend(f"  {f['filename']}  ·  SHA-256 {f.get('sha256', '')}"
                         for f in result["files"])
    elif t.get("state") == "failed":
        lines.extend(["", "处理未完成：" + str(t.get("error") or "请查看本地服务的错误信息。")])
    return "\n".join(lines)


class Desktop:
    def __init__(self, root, api):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.win, self.tk, self.api = root, tk, api
        self.events, self.busy = queue.Queue(), False
        self.items, self.selected = {}, None
        root.title("Dottttt · 本地工作台")
        root.geometry("950x660")
        root.minsize(650, 480)
        wrap = ttk.Frame(root, padding=16)
        wrap.pack(expand=True, fill="both")
        header = ttk.Frame(wrap)
        header.pack(fill="x")
        ttk.Label(header, text="Dottttt   本地工作台", font=("TkDefaultFont", 16, "bold")).pack(side="left")
        self.refresh_btn = ttk.Button(header, text="刷新", command=self.refresh)
        self.refresh_btn.pack(side="right")
        ttk.Label(wrap, text=f"127.0.0.1:{api.port}   ·   支持分批添加 UTF-8 文本，每份最多 256 KiB；收齐或手动开始后统一处理。").pack(anchor="w", pady=(4, 12))
        pane = ttk.Panedwindow(wrap, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left, right = ttk.Frame(pane, padding=(0, 0, 8, 0)), ttk.Frame(pane, padding=(8, 0, 0, 0))
        pane.add(left, weight=1)
        pane.add(right, weight=3)
        ttk.Label(left, text="任务记录").pack(anchor="w")
        tree_box = ttk.Frame(left)
        tree_box.pack(fill="both", expand=True, pady=(5, 0))
        self.tree = ttk.Treeview(tree_box, show="tree", selectmode="browse", height=10)
        self.tree.column("#0", width=180, minwidth=95)
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(tree_box, command=self.tree.yview)
        sb.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self.choose)
        form = ttk.LabelFrame(right, text=" 新建任务 ", padding=8)
        form.pack(fill="x")
        examples = ttk.Frame(form)
        examples.pack(fill="x")
        ttk.Label(examples, text="任务要求 · 逐份核对原文").pack(side="left")
        self.evidence_btn = ttk.Button(examples, text=EVIDENCE_EXAMPLE, command=self.use_evidence)
        self.evidence_btn.pack(side="left", padx=5)
        self.prompt = tk.Text(form, height=3, width=20, wrap="word", undo=True)
        self.prompt.pack(fill="x", pady=4)
        self.text_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(form, text="纯文本任务（需本地模型，不收附件）", variable=self.text_only,
                        command=self.toggle_mode).pack(anchor="w", pady=(0, 5))
        row = ttk.Frame(form)
        row.pack(fill="x")
        ttk.Label(row, text="预计文件数").pack(side="left")
        self.count = ttk.Entry(row, width=4)
        self.count.pack(side="left", padx=4)
        ttk.Label(row, text="留空则手动开始").pack(side="left")
        self.new_btn = ttk.Button(row, text="新建任务", command=self.create)
        self.new_btn.pack(side="right")
        actions = ttk.Frame(right)
        actions.pack(fill="x", pady=10)
        self.add_btn = ttk.Button(actions, text="添加文件（可多选）", command=self.add)
        self.add_btn.pack(side="left")
        self.start_btn = ttk.Button(actions, text="开始处理", command=self.start)
        self.start_btn.pack(side="left", padx=6)
        self.output = ScrolledText(right, wrap="word", height=8, width=20, padx=8, pady=8)
        self.output.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="正在连接本机服务…")
        ttk.Label(wrap, textvariable=self.status, wraplength=780).pack(anchor="w", pady=(8, 0))
        self.paint()
        root.after(60, self.poll)
        root.after(5000, self.tick)
        root.after(0, self.refresh)

    def paint(self):
        t = self.items.get(self.selected)
        collecting = bool(t and t.get("state") == "collecting" and t.get("expected") != 0)
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("end", details(t) if t else (
            "新建任务，或在左侧选择已有任务。\n\n"
            "逐份核对：点击上方例句，可修改字段名。\n"
            "合并查找：输入「查原文字段：负责人、截止日期」。\n"
            "核对原文请使用按“字段：值”逐行书写的 TXT、LOG 或 MD。"))
        self.output.configure(state="disabled")
        for btn, allowed in [(self.refresh_btn, True), (self.new_btn, True), (self.evidence_btn, True),
                             (self.add_btn, collecting),
                             (self.start_btn, collecting and t.get("expected") is None and t.get("ready", 0) > 0)]:
            btn.configure(state="normal" if allowed and not self.busy else "disabled")

    def choose(self, _=None):
        selection = self.tree.selection()
        if selection:
            self.selected = selection[0]
        self.paint()

    def display(self, items, focus=None):
        self.items = {t["batch_id"]: t for t in items}
        for iid in self.tree.get_children():
            if iid not in self.items:
                self.tree.delete(iid)
        for n, (iid, t) in enumerate(self.items.items()):
            label = f"{STATES.get(t['state'], t['state'])}  ·  {' '.join(t['instruction'].split())[:28]}"
            if self.tree.exists(iid):
                self.tree.item(iid, text=label)
                self.tree.move(iid, "", n)
            else:
                self.tree.insert("", "end", iid=iid, text=label)
        if focus not in self.items:
            focus = self.selected if self.selected in self.items else next(iter(self.items), None)
        self.selected = focus
        if focus:
            self.tree.selection_set(focus)
            self.tree.see(focus)
        self.paint()

    def async_call(self, label, work, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(label)
        self.paint()
        def run():
            try:
                self.events.put(("done", done, work()))
            except Exception as exc:
                message = str(exc) if isinstance(exc, ClientError) else (
                    "无法读取所选文件，请检查文件权限。" if isinstance(exc, OSError) else "未能读取本机服务的数据。")
                self.events.put(("error", None, message))
        threading.Thread(target=run, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, fn, val = self.events.get_nowait()
                if kind == "progress":
                    self.status.set(val)
                else:
                    self.busy = False
                    if kind == "error":
                        self.status.set(val)
                        self.paint()
                    else:
                        fn(val)
        except queue.Empty:
            pass
        self.win.after(80, self.poll)

    def tick(self):
        if not self.busy and any(t.get("state") in ("queued", "running") for t in self.items.values()):
            self.refresh()
        self.win.after(5000, self.tick)

    def refresh(self):
        def done(items):
            self.display(items)
            self.status.set(f"已连接 · 共 {len(items)} 个任务")
        self.async_call("正在刷新…", self.api.tasks, done)

    def apply_task(self, task, message):
        existing = [t for i, t in self.items.items() if i != task["batch_id"]]
        self.display([task] + existing, task["batch_id"])
        self.status.set(message)

    def toggle_mode(self):
        self.count.configure(state="disabled" if self.text_only.get() else "normal")

    def use_evidence(self):
        if self.busy:
            return
        self.prompt.focus_set()
        if self.prompt.get("1.0", "end-1c").strip() not in ("", EVIDENCE_EXAMPLE):
            self.status.set("任务要求已有内容，未替换。可参照例句修改。")
            return
        self.prompt.delete("1.0", "end")
        self.prompt.insert("1.0", EVIDENCE_EXAMPLE)
        self.text_only.set(False)
        self.toggle_mode()
        self.status.set("可改成其他字段。逐份核对 TXT、LOG 或纯文本 MD 的“字段：值”行，不调用模型。")

    def create(self):
        instruction = self.prompt.get("1.0", "end-1c").strip()
        if not instruction or len(instruction) > 8192:
            self.status.set("请填写任务说明（1 至 8192 字）。")
            return
        try:
            expected = 0 if self.text_only.get() else count_value(self.count.get())
        except ClientError as exc:
            self.status.set(str(exc))
            return
        def done(t):
            self.prompt.delete("1.0", "end")
            self.text_only.set(False)
            self.toggle_mode()
            self.count.delete(0, "end")
            self.apply_task(t, "已提交纯文本任务。" if expected == 0 else "已新建任务。现在可以添加文件。")
        self.async_call("正在新建任务…", lambda: self.api.create(instruction, expected), done)

    def add(self):
        from tkinter import filedialog
        batch = self.selected
        paths = filedialog.askopenfilenames(parent=self.win, title="添加到当前任务（每份 UTF-8 文本最多 256 KiB）",
                                             filetypes=[("UTF-8 文本", tuple("*" + ext for ext in EXTENSIONS))])
        if not paths or not batch:
            return
        def work():
            t = self.api.task(batch)
            for i, path in enumerate(paths, 1):
                self.events.put(("progress", None, f"正在添加 {i}/{len(paths)}：{Path(path).name}"))
                try:
                    t = self.api.upload(batch, path)
                except (OSError, ClientError) as exc:
                    message = str(exc) if isinstance(exc, ClientError) else "文件无法读取。"
                    return t, f"已确认 {i-1}/{len(paths)} 个；在 {Path(path).name} 处停止。{message} 请刷新核对。"
            return t, f"已确认本次选择的 {len(paths)} 个文件。"
        self.async_call("正在添加文件…", work, lambda pair: self.apply_task(*pair))

    def start(self):
        batch = self.selected
        if batch:
            self.async_call("正在提交处理…", lambda: self.api.start(batch),
                            lambda t: self.apply_task(t, "已提交处理。"))


def main(argv=None):
    p = argparse.ArgumentParser(description="Dottttt 本地桌面客户端；先启动本机服务。")
    p.add_argument("--port", type=int, default=8765, help="本机服务端口，默认 8765")
    args = p.parse_args(argv)
    try:
        api = LocalAPI(args.port)
    except ValueError as exc:
        p.error(str(exc))
    try:
        import tkinter as tk
    except ImportError:
        p.exit(2, "此 Python 未安装 Tk。请使用自带 Tcl/Tk 的 Python，或使用本机 Web 客户端。\n")
    try:
        root = tk.Tk()
    except tk.TclError:
        p.exit(2, f"无法打开桌面窗口；请在图形桌面运行，或浏览 http://127.0.0.1:{api.port}/ 。\n")
    Desktop(root, api)
    root.mainloop()


if __name__ == "__main__":
    main()
