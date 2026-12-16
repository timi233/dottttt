"""Installed Tk acceptance for one damaged file in a mixed attachment chooser."""
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import patch


def run(port, fixture):
    import tkinter as tk
    import assistant_desktop as product
    from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path

    assert __debug__ and Path(product.__file__).resolve().parent == Path(sys.path[0]).resolve()
    assert Path(fixture["bad"]).suffix == ".docx"
    control = AssistantAPI(port)
    assert control.request(BASE)["model_enabled"] is False
    other, owner = (control.request(BASE + "/threads", {"title": "合成文件校验会话"})["id"] for _ in range(2))

    class TraceAPI(AssistantAPI):
        def __init__(self, port):
            super().__init__(port)
            self.writes = []

        def request(self, path, data=None, *, source_preview=False):
            result = super().request(path, data, source_preview=source_preview)
            if data is not None and path.endswith(("/attachment-batches", "/files")):
                self.writes.append((path, data.get("event_id"), result.get("ready")))
            return result

    api = TraceAPI(port)
    root = tk.Tk()
    root.geometry("800x620")
    app = AssistantWindow(root, api)

    def until(check, checkpoint):
        deadline = monotonic() + 12
        while monotonic() < deadline:
            root.update()
            if check():
                return
            sleep(.015)
        raise AssertionError("Native mixed DOCX fixture stalled: " + checkpoint)

    def pick(*paths):
        with patch("tkinter.filedialog.askopenfilenames", return_value=paths) as chooser:
            app.attach_button.invoke()
        assert chooser.call_count == 1
        until(lambda: "attach-read" not in app.active, "attachment chooser finished")

    try:
        until(lambda: root.winfo_viewable() and app.chat_id == owner and not app.active, "owner window loaded")
        # Seed an actual completed task through the same window, not a test DB write.
        app.compose.insert("1.0", "查原文字段：负责人")
        pick(fixture["previous"])
        app.send_button.invoke()
        until(lambda: app.attachment_links.get(owner, ("", ""))[1] == "complete" and not app.active,
              "existing attachment task")
        old, _ = app.attachment_links[owner]
        old_receipt = control.task(old)
        old_links = control.request(thread_path(owner) + "/task-links")
        old_alerts = control.request(BASE)["alerts"]
        assert len(old_alerts) == 1 and old_alerts[0]["task_id"] == old
        assert "原任务无改动" in control.preview_source(old, 0)
        api.writes.clear()

        app.compose.insert("1.0", fixture["question"])
        pick(fixture["staged"])
        prior_draft = app.attachment_drafts[owner]
        prior_list = app.attachment_list.get(0, "end")
        assert len(prior_draft) == len(prior_list) == 1 and not api.writes
        # Put the bad Word file LAST to catch a leak of the already-read good files.
        pick(fixture["word"], fixture["text"], fixture["bad"])
        error = app.status.get()
        assert Path(fixture["bad"]).name in error and "未加入这次选择" in error, error
        assert str(Path(fixture["bad"]).parent) not in error
        assert app.chat_id == owner and app.compose.get("1.0", "end-1c") == fixture["question"]
        assert app.attachment_drafts[owner] == prior_draft and app.attachment_list.get(0, "end") == prior_list
        assert not app.attachment_pending and not api.writes
        assert control.task(old) == old_receipt and control.request(thread_path(owner) + "/task-links") == old_links
        assert control.request(BASE)["alerts"] == old_alerts and len(control.tasks()) == 1
        assert app.attachment_links[owner] == (old, "complete")

        # The corrupted file was never added. Reselect only healthy files from
        # that chooser; the earlier accepted TXT remains in front of the batch.
        pick(fixture["word"], fixture["text"])
        assert [file.filename for file in app.attachment_drafts[owner]] == [
            Path(fixture[key]).name for key in ("staged", "word", "text")]
        assert app.attachment_list.size() == 3 and not api.writes
        assert str(app.chat_only_button["state"]) == "disabled"
        app.send_button.invoke()
        until(lambda: app.attachment_links.get(owner, (old, ""))[0] != old
              and app.attachment_links[owner][1] == "complete" and not app.active, "recovered task completed")
        task, _ = app.attachment_links[owner]
        writes = api.writes
        assert len(writes) == 4 and writes[0][0] == thread_path(owner) + "/attachment-batches"
        ids = [event_id for _, event_id, _ in writes[1:]]
        request = ids[0].split(":")[0]
        assert writes[1:] == [(f"/api/tasks/{task}/files", f"{request}:{i}", i + 1) for i in range(3)]
        assert control.task(old) == old_receipt and control.request(thread_path(other) + "/task-links") == {"tasks": []}
        assert control.request(thread_path(owner))["messages"] == [] and len(control.tasks()) == 2
        return {"owner": owner, "other": other, "previous": old, "task": task, "request": request}
    finally:
        for timer in root.tk.splitlist(root.tk.call("after", "info")):
            root.after_cancel(timer)
        root.destroy()


if __name__ == "__main__":
    port, raw = sys.argv[1:]
    print(json.dumps(run(int(port), json.loads(raw)), sort_keys=True))
