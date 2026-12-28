"""One fresh actual native/HTTP/SQLite combined partial-intake→receipt→typed-source journey."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from base64 import b64decode
from unittest.mock import patch
import os
import subprocess
import sys
import unittest

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, src, book_xml, cols, typed_row
from test_native_multifile_receipt import snapshot, export

FIELD, ENTITY, TARGET = "库号", "Basalt-42", "原件读数"
DRAFT = "后续想法——仅本机草稿\n先保留这行，不发送。"
INSTRUCTION = f"逐份比较这3份附件中「{FIELD}」为「{ENTITY}」的「{TARGET}」原文字面及原始类型"


def exercise(folder):
    case = native.OrdinaryMemoryNative()
    items = (
        txt(f"{FIELD}\t{TARGET}\nLapis-18\tText-Other\n{ENTITY}\tText-A19", "同名清点.txt"),
        src("原始读数.xlsx", book_xml(cols(1, FIELD, TARGET)
            + typed_row(4, "Lapis-18", "n", "73.50")
            + typed_row(14, ENTITY, "n", "73.50"))[1]),
        txt(f"{FIELD}\t{TARGET}\n{ENTITY}\tText-C62", "同名清点.txt"),
    )
    db = folder / "ordinary.sqlite"
    paths = []
    for i, (name, raw, _) in enumerate(items):
        sub = folder / f"slot-{i}"; sub.mkdir()
        p = sub / name; p.write_bytes(raw); paths.append(str(p))
    digests = [h for _, _, h in items]
    prior = AssistantAPI.request
    requests, owner, source_responses = [], None, []
    stage, task, baseline, saved, md = 0, None, None, None, None
    entered, release = Event(), Event(); deadline = None

    def request(api, path, data=None, **kw):
        nonlocal task
        requests.append((path, data, kw.get("source_preview", False)))
        if data is not None and path.endswith("/files") and data["event_id"].endswith(":1"):
            entered.set(); case.assertTrue(release.wait(5), "partial-intake fixture did not release")
        doc = prior(api, path, data, **kw)
        if data is not None and path.endswith("/attachment-batches"):
            task = doc["batch_id"]
        if path.endswith("/relation-compare"):
            source_responses.append(doc)
        return doc

    def card(app): return app.attachment_card.get("1.0", "end-1c")
    def draft(app): return app.compose.get("1.0", "end-1c")
    def source_calls(): return [(p, d, proof) for p, d, proof in requests if "/sources/" in p]

    def click(app, button):
        app.root.update_idletasks()
        case.assertTrue(button.instate(["!disabled"]), str(button))
        case.assertTrue(button.winfo_viewable(), str(button))
        case.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth(), str(button))
        case.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight(), str(button))
        x = button.winfo_rootx() + button.winfo_width() // 2
        y = button.winfo_rooty() + button.winfo_height() // 2
        case.assertIs(app.root.winfo_containing(x, y), button, "visible action must not be covered")
        button.invoke()

    def unchanged(app):
        case.assertEqual(snapshot(db), baseline)
        case.assertEqual(prior(app.api, f"/api/tasks/{task}"), saved)
        case.assertEqual(export(app.api, task), md)
        case.assertEqual(prior(app.api, thread_path(owner)), {"messages": []})
        case.assertEqual(draft(app), DRAFT)
        case.assertFalse(app.attachment_list.size())
        case.assertNotIn(owner, app.attachment_pending)
        case.assertNotIn(owner, app._attachment_upload_runs)

    def drive(app):
        nonlocal stage, owner, baseline, saved, md, deadline
        if not app.snapshot or (stage != 3 and app.active): return False
        if stage == 0:
            owner = prior(app.api, BASE + "/threads", {"title": "独立合成逐份验收"})["id"]
            app.refresh(explicit=True)
        elif stage == 1:
            if app.chat_id != owner:
                if any(row["id"] == owner for row in app.thread_rows):
                    index = next(i for i, row in enumerate(app.thread_rows) if row["id"] == owner)
                    app.threads.selection_clear(0, "end"); app.threads.selection_set(index)
                    app.threads.event_generate("<<ListboxSelect>>")
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames", new=lambda *a, **kw: tuple(paths)):
                click(app, app.attach_button)
        elif stage == 2:
            case.assertEqual(app.attachment_list.size(), 3)
            app.compose.insert("1.0", INSTRUCTION)
            click(app, app.send_button)
        elif stage == 3:
            if not entered.is_set(): return False
            if deadline is None: deadline = monotonic() + 1.2
            if "收件确认 · 1/3" not in app.attachment_summary.get():
                case.assertLess(monotonic(), deadline, "first valid receipt did not paint before second POST")
                return False
            doc = prior(app.api, f"/api/tasks/{task}")
            case.assertEqual((doc["state"], doc["ready"], doc["expected"]), ("collecting", 1, 3))
            case.assertEqual([row["sha256"] for row in doc["files"]], digests[:1])
            labels = app.attachment_list.get(0, "end")
            case.assertTrue(labels[0].startswith("已确认收件"))
            case.assertTrue(all(label.startswith("待收件确认") for label in labels[1:]))
            case.assertIn("收件不等于分析", app.attachment_notice.get())
            case.assertFalse(source_calls())
            release.set()
        elif stage == 4:
            doc = prior(app.api, f"/api/tasks/{task}")
            if doc["state"] != "complete" or app.attachment_history_rows != ((task, "complete"),):
                case.assertNotEqual(doc["state"], "failed", doc)
                app.refresh(explicit=True); return False
            case.assertEqual((doc["ready"], doc["expected"]), (3, 3))
            case.assertEqual(doc["result"]["mode"], "literal-fields")
            case.assertEqual(doc["result"]["files"], [{"filename": n, "sha256": h} for n, _, h in items])
            case.assertFalse(app.attachment_list.size()); case.assertEqual(draft(app), "")
            case.assertNotIn("收件确认", app.attachment_summary.get())
            case.assertNotIn(owner, app.attachment_pending); case.assertNotIn(owner, app._attachment_upload_runs)
            saved = doc; md = export(app.api, task); baseline = snapshot(db)
            case.assertEqual(md[0], 200)
            app.compose.insert("1.0", DRAFT)
            click(app, app.attachment_history_button)
            click(app, app.attachment_receipt)
        elif stage == 5:
            text = card(app)
            case.assertIn("登记收件 3/3", text); case.assertIn("收件不等于已分析", text)
            for i, (name, _, digest) in enumerate(items, 1):
                case.assertIn(f"附件 {i} · {name}", text); case.assertIn(digest, text)
            case.assertEqual([text.index(h) for h in digests], sorted(text.index(h) for h in digests))
            for value in ("Text-A19", "73.50", "Text-C62", "已逐份比较原文关系"):
                case.assertNotIn(value, text)
            case.assertFalse(source_calls()); case.assertFalse(app.attachment_table_actions.winfo_manager())
            unchanged(app)
            click(app, app.attachment_read)
        elif stage == 6:
            expected_card = ("原文核对 · 3 份附件\n" + saved["result"]["text"]
                             + "\n\n原件清单（3 份）\n" + "\n".join(
                                 f"附件 {i} · {name} · {digest[:12]}" for i, (name, _, digest) in enumerate(items, 1)))
            case.assertEqual(card(app), expected_card)
            case.assertFalse(source_calls()); case.assertIn("实体 A14 / 值 B14", card(app))
            case.assertIn("数值（未格式化）", card(app))
            case.assertEqual(len(app.attachment_table_choice.cget("values")), 3)
            case.assertIn("B14", app.attachment_table_choice.cget("values")[1])
            app.attachment_table_choice.current(1)
            app.attachment_table_choice.event_generate("<<ComboboxSelected>>")
            click(app, app.attachment_table_read)
        elif stage == 7:
            text = card(app)
            for expected in ("附件 2 · 原始读数.xlsx", "实体 A14 / 值 B14", "73.50〔数值（未格式化）〕", digests[1]):
                case.assertIn(expected, text)
            for absent in ("Text-A19", "Text-C62", "已逐份比较原文关系"):
                case.assertNotIn(absent, text)
            case.assertEqual([(p, proof) for p, _, proof in source_calls()], [(f"/api/tasks/{task}/sources/1/relation-compare", True)])
            case.assertEqual(len(source_responses), 1)
            case.assertEqual((source_responses[0]["attachment"], source_responses[0]["sha256"], source_responses[0]["value"]), (2, digests[1], "73.50"))
            unchanged(app)
            click(app, app.attachment_history_button)
        elif stage == 8:
            app.root.update_idletasks()
            case.assertFalse(app.attachment_history_open)
            case.assertFalse(app.attachment_table_actions.winfo_viewable())
            case.assertTrue(app.compose.winfo_viewable())
            case.assertTrue(app.attach_button.winfo_viewable())
            unchanged(app)
            posts = [(path, data) for path, data, _ in requests if data is not None]
            case.assertEqual([p for p, _ in posts], [thread_path(owner)+"/attachment-batches"]+[f"/api/tasks/{task}/files"]*3+[f"/api/tasks/{task}/sources/1/relation-compare"])
            case.assertEqual([b64decode(data["data"]) for path, data in posts if path.endswith("/files")], [body for _, body, _ in items])
            print("PASS combined actual 1/3→3/3→receipt→typed source→return to exact draft; one batch/3 uploads/one explicit source; SQLite and MD unchanged", flush=True)
            return True
        stage += 1; return False

    with patch.object(AssistantAPI, "request", request), patch("server.ask_model", side_effect=AssertionError("offline only")):
        try: case.run_app(db, drive, discard_verified_text=True)
        finally: release.set()


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeAttachmentJourney(unittest.TestCase):
    def test_partial_intake_receipt_exact_source_and_return_to_draft(self):
        run = subprocess.run([sys.executable, "-B", "-m", "evidence.desktop.check_native_attachment_journey", "--fixture"],
                             capture_output=True, text=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr[-5000:])
        self.assertIn("PASS combined actual 1/3→3/3→receipt→typed source→return to exact draft", run.stdout)


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        with TemporaryDirectory() as folder:
            exercise(Path(folder))
    else:
        unittest.main()
