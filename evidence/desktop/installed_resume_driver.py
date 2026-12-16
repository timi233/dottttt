"""One disposable Tk client lifetime against the separately installed service.

The installed path is injected by the -I runner. Only file chooser and
confirmation are stubbed; the window, worker, and all accepted HTTP are real.
"""
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import patch


def run(phase, port, data):
    import tkinter as tk
    import assistant_desktop as product
    from assistant_desktop import AssistantAPI, AssistantWindow, BASE, ClientError, thread_path

    assert Path(product.__file__).resolve().parent == Path(sys.path[0]).resolve()

    class TraceAPI(AssistantAPI):
        def __init__(self, port):
            super().__init__(port)
            self.posts = []
            self.interrupted = False

        def request(self, path, data=None, *, source_preview=False):
            event = data.get("event_id") if isinstance(data, dict) else None
            if phase == "start" and path.endswith("/files") and event.endswith(":1"):
                self.interrupted = True
                raise ClientError("Synthetic interruption before the second file leaves this window.")
            result = super().request(path, data, source_preview=source_preview)
            if data is not None:
                self.posts.append((path, event))
            return result

    root = tk.Tk()
    root.geometry("760x560")
    api = TraceAPI(port)
    control = AssistantAPI(port)

    def pump(check):
        until = monotonic() + 10
        while monotonic() < until:
            root.update()
            if check():
                return
            sleep(.018)
        raise AssertionError("installed native attachment controls did not reach the expected state")

    if phase == "start":
        other, thread = (control.request(BASE + "/threads", {"title": "合成同名附件会话"})["id"]
                         for _ in range(2))
    else:
        thread, other = data["thread"], data["other"]
    app = AssistantWindow(root, api)
    try:
        pump(lambda: app.chat_id == thread and not app.active)
        assert not app.attachment_pending and not app.attachment_drafts and not api.posts
        if phase == "source":
            pump(lambda: app.attachment_links.get(thread) == (data["task"], "complete")
                 and app.attachment_link.winfo_viewable() and not app.active)
            with patch("assistant_desktop.webbrowser.open", return_value=True) as opened:
                app.attachment_link.invoke()
                opened.assert_called_once_with(f"http://127.0.0.1:{port}/#task={data['task']}", new=2)
            assert not api.posts
            return {"opened_original_task": data["task"]}
        if phase == "start":
            with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(data["paths"])) as picker:
                app.attach_button.invoke()
                assert picker.call_count == 1
            pump(lambda: app.attachment_list.size() == len(data["paths"]) and "attach-read" not in app.active)
            app.compose.insert("1.0", data["question"])
            app.send_button.invoke()
            pump(lambda: api.interrupted and "send" not in app.active)
            links, = control.request(thread_path(thread) + "/task-links")["tasks"]
            task = links["task_id"]
            assert links == {"task_id": task, "state": "collecting", "inline": True}
            first, = control.task(task)["files"]
            request_id, index = first["event_id"].split(":")
            assert index == "0" and api.posts == [
                (thread_path(thread) + "/attachment-batches", None),
                (f"/api/tasks/{task}/files", request_id + ":0"),
            ]
            return {"task": task, "request": request_id, "thread": thread, "other": other}

        # The old Tk process is gone. New selection comes from disk, not its
        # draft, retry container, or retained data. Confirm in the original chat.
        app.activate(other)
        pump(lambda: app.chat_id == other and not app.active)
        assert not app.attachment_resume.winfo_manager()
        app.activate(thread)
        pump(lambda: app.attachment_resume.winfo_viewable() and not app.active)
        assert not app.attachment_pending and not app.attachment_drafts and not api.posts
        with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(data["paths"])) as picker, \
                patch("tkinter.messagebox.askyesno", return_value=True) as confirm:
            app.attachment_resume.invoke()
            pump(lambda: confirm.called and not app.active)
            assert picker.call_count == confirm.call_count == 1
        assert api.posts == [(f"/api/tasks/{data['task']}/files", f"{data['request']}:{i}") for i in (1, 2)]
        return {"uploads": len(api.posts), "registration": 0}
    finally:
        for timer in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(timer)
        root.destroy()


if __name__ == "__main__":
    phase, port, data = sys.argv[1:]
    assert phase in {"start", "resume", "source"}
    print(json.dumps(run(phase, int(port), json.loads(data)), sort_keys=True))
