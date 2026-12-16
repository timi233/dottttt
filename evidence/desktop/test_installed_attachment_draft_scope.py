"""Installed Unix launcher + native chat attachment draft across two lifetimes.

The system picker answers only with test-owned files. Tk event loop, installed
window and service, file reader, HTTP, and restarted SQLite are the real ones.
Run the named test on a disposable native display with assertions enabled.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from time import monotonic, sleep
from unittest.mock import patch


def run_native(port, stage, data):
    import tkinter as tk
    from tkinter import filedialog
    import assistant_desktop as product
    from assistant_desktop import AssistantAPI, BASE, row_id, thread_path
    import unix_launcher

    installed = Path(sys.path[0]).resolve(strict=True)
    assert Path(product.__file__).resolve().parent == installed
    assert Path(unix_launcher.__file__).resolve().parent == installed
    control = AssistantAPI(port)
    assert control.request(BASE)["model_enabled"] is False
    if stage == "pick":
        a, b = (control.request(BASE + "/threads", {"title": "合成同名会话"})["id"] for _ in range(2))
    else:
        a, b = data["a"], data["b"]
    assert a != b
    posts = []
    original = AssistantAPI.request

    def trace(api, path, payload=None, *, source_preview=False):
        if api is app.api and payload is not None:
            posts.append(path)
        return original(api, path, payload, source_preview=source_preview)

    root = tk.Tk()
    app = unix_launcher._window(root, port)
    root.geometry("700x500")

    def pump(predicate):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            root.update()
            if predicate():
                return
            sleep(.015)
        raise AssertionError("installed attachment draft did not reach its expected state")

    def select(identifier):
        index = next(i for i, row in enumerate(app.thread_rows) if row_id(row) == identifier)
        app.threads.selection_clear(0, tk.END)
        app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")
        assert app.chat_id == identifier

    def choose(paths):
        with patch.object(filedialog, "askopenfilenames", return_value=paths) as picker:
            app.attach_button.invoke()
            picker.assert_called_once()
        pump(lambda: not app.active)

    def route(identifier):
        return thread_path(identifier) + "/task-links"

    try:
        with patch.object(AssistantAPI, "request", trace):
            pump(lambda: len(app.thread_rows) == 2 and not app.active)
            select(a)
            pump(lambda: not app.active and app.attach_button.instate(["!disabled"]))
            assert not app.attachment_drafts and not app.attachment_list_row.winfo_ismapped()
            if stage == "restart":
                assert not posts and app.compose.get("1.0", "end-1c") == ""
                assert app.attachment_link.winfo_viewable()
                with patch.object(product.webbrowser, "open") as opened:
                    app.attachment_link.invoke()
                    opened.assert_called_once_with(f"http://127.0.0.1:{port}/#task={data['task']}", new=2)
                select(b)
                pump(lambda: not app.active)
                assert app.compose.get("1.0", "end-1c") == ""
                assert not app.attachment_list_row.winfo_ismapped() and not app.attachment_drafts
                assert not app.attachment_link.winfo_ismapped() and not app.attachment_resume.winfo_ismapped()
                assert control.request(route(b))["tasks"] == []
                assert control.task(data["task"])["result"] == data["result"]
                assert not posts
                return {"reopened": data["task"], "posts": 0}

            # Cancelling a native selection neither reads files nor sends data.
            with patch.object(product, "read_chat_attachments", wraps=product.read_chat_attachments) as reads:
                choose(())
                reads.assert_not_called()

                def older_picker(**_kwargs):
                    # Modal system pickers dispatch the Tk queue while open.
                    # Run ordinary thread selection in that nested loop.
                    settled = tk.BooleanVar(master=root, value=False)

                    def return_to_a():
                        select(a)
                        settled.set(True)

                    def leave_a():
                        select(b)
                        root.after_idle(return_to_a)

                    root.after(0, leave_a)
                    root.wait_variable(settled)
                    return (data["old"],)

                with patch.object(filedialog, "askopenfilenames", side_effect=older_picker):
                    app.attach_button.invoke()
                pump(lambda: not app.active)
                assert not reads.called, "the file picker opened before A→B→A was still accepted"
                assert not app.attachment_drafts and not posts

            choose((data["first"],))
            assert app.attachment_list.get(0, "end")[0].startswith("同名.txt")
            assert app.attachment_list.size() == 1
            assert app.attachment_notice_label.winfo_viewable()
            assert "尚未提交" in app.attachment_notice.get() and "退出" in app.attachment_notice.get()
            assert app.attachment_notice_label.winfo_width() >= app.attachment_notice_label.winfo_reqwidth()
            app.compose.insert("1.0", "查原文字段：负责人")
            draft_a = app.attachment_drafts[a]
            choose("")
            assert app.attachment_drafts[a] is draft_a
            assert app.compose.get("1.0", "end-1c") == "查原文字段：负责人"

            select(b)
            pump(lambda: not app.active)
            assert not app.attachment_list_row.winfo_ismapped() and app.attachment_notice.get() == ""
            assert app.compose.get("1.0", "end-1c") == ""
            choose((data["second"],))
            app.compose.insert("1.0", "合成的未提交 B 文本")
            draft_b = app.attachment_drafts[b]
            assert draft_a[0].data != draft_b[0].data
            assert draft_a[0].filename == draft_b[0].filename == "同名.txt"
            assert not posts and control.request(route(a))["tasks"] == control.request(route(b))["tasks"] == []

            select(a)
            pump(lambda: not app.active)
            assert app.attachment_drafts[a] is draft_a
            assert app.compose.get("1.0", "end-1c") == "查原文字段：负责人"
            app.send_button.invoke()
            pump(lambda: a in app.attachment_links and "send" not in app.active)
            task = app.attachment_links[a][0]
            pump(lambda: control.task(task)["state"] == "complete")
            result = control.task(task)["result"]
            assert result["mode"] == "literal-fields" and "DRAFT-SCOPE-A" in result["text"]
            assert "DRAFT-SCOPE-B" not in result["text"]
            assert posts == [thread_path(a) + "/attachment-batches", f"/api/tasks/{task}/files"]
            assert control.request(route(b))["tasks"] == []
            select(b)
            pump(lambda: not app.active)
            assert app.attachment_drafts[b] is draft_b
            assert app.compose.get("1.0", "end-1c") == "合成的未提交 B 文本"
            return {"a": a, "b": b, "task": task, "result": result}
    finally:
        for timer in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(timer)
        try:
            root.destroy()
        finally:
            app.release_native_view()


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--driver":
    _, _, port, stage, params = sys.argv
    print(json.dumps(run_native(int(port), stage, json.loads(params)), sort_keys=True))
else:
    from unix.test_install import InstallerTests, command

    class InstalledAttachmentDraftScope(InstallerTests):
        def test_first_picker_cancellation_switch_and_restart(self):
            if not __debug__:
                self.fail("native attachment-draft evidence requires assertions")
            self.check(self.source("install"))
            package = self.installed_version()
            script = Path(__file__).resolve()
            for filename in ("assistant_desktop.py", "unix_launcher.py"):
                self.assertEqual((package / filename).read_bytes(), (script.parents[2] / filename).read_bytes())

            def native(port, stage, data):
                driver = ("import runpy,sys; sys.path.insert(0,sys.argv[1]); "
                          "del sys.argv[:2]; runpy.run_path(sys.argv[0],run_name='__main__')")
                result = command((sys.executable, "-IB", "-c", driver, package, script,
                                  "--driver", port, stage, json.dumps(data)), self.home, timeout=35)
                self.check(result)
                self.assertEqual(result.stderr, "")
                return json.loads(result.stdout)

            raw_a = "负责人：DRAFT-SCOPE-A\n".encode()
            raw_b = "负责人：DRAFT-SCOPE-B\n".encode()
            paths = {}
            for label, name, raw in (("first", "同名.txt", raw_a), ("second", "同名.txt", raw_b),
                                     ("old", "过期选择.txt", b"synthetic stale picker")):
                folder = self.work / label
                folder.mkdir()
                path = folder / name
                path.write_bytes(raw)
                paths[label] = str(path)

            with self.app(self.db) as port:
                note = native(port, "pick", paths)
            # Both processes exited, including their Tk and app service. The
            # original second file cannot be re-read while proving restart.
            Path(paths["second"]).unlink()
            with self.app(self.db) as port:
                self.assertEqual(native(port, "restart", note), {"reopened": note["task"], "posts": 0})
            with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("SELECT id, outcome FROM workbench_tasks").fetchall(),
                                 [(note["task"], "complete")])
                self.assertEqual(db.execute("SELECT content FROM files").fetchall(), [(raw_a,)])
