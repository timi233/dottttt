"""Actual ordinary native comparison draft and ordered typed-original reads."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from test_attachment_typed_field import txt, book_xml, cols, typed_row, src

ENTITY, OTHER = "Quartz-38", "Fjord-06"
FIELD, TARGET = "资产标识", "余量"
NATURAL = f"帮我查一下「{FIELD}」是「{ENTITY}」的「{TARGET}」原文是什么？"
EQUAL = f"逐份核对这4份附件中「{FIELD}」为「{ENTITY}」的「{TARGET}」原文值"
COMPARE = f"逐份比较这4份附件中「{FIELD}」为「{ENTITY}」的「{TARGET}」原文字面及原始类型"
DATE = "2026-10-02"


def originals(missing=False):
    head = cols(1, FIELD, TARGET)
    def workbook(body, name):
        return src(name, book_xml(head + body)[1])
    return (
        txt(f"{FIELD}\t{TARGET}\n{OTHER}\t1\n{ENTITY}\t1","清点.txt"),
        workbook(typed_row(4, OTHER, "n", "1") + typed_row(7, ENTITY, "n", "1"), "同名.xlsx"),
        workbook(typed_row(5, OTHER, "b", "1") + typed_row(9, ENTITY, "b", "1"), "同名.xlsx"),
        workbook(typed_row(11, OTHER if missing else ENTITY, "d", DATE), "记录.xlsx"),
    )


def require_visible_source_choice(case, app, slot, thread, task, scope_count):
    """Observe the *first* failed mapping check; never re-admit a later mapping."""
    from tkinter import TclError

    combo = app.attachment_table_choice
    was_viewable = combo.winfo_viewable()
    if was_viewable:
        return  # No idle drain or observation on the ordinary success path.
    initial_context = app.attachment_table_context

    def snapshot():
        context = app.attachment_table_context
        widgets = []
        w = combo
        while w is not None:
            role = ("selector" if w is combo else "actions" if w is app.attachment_table_actions
                    else "tray" if w is app.attachment_tray else "root" if w is app.root
                    else w.winfo_class())
            widgets.append([role, w.winfo_manager(), w.winfo_ismapped(), w.winfo_viewable(),
                            w.winfo_x(), w.winfo_y(), w.winfo_width(), w.winfo_height(),
                            w.winfo_reqwidth(), w.winfo_reqheight()])
            w = w.master
        return dict(
            same_context=context is initial_context,
            current_context=app._current_table_card(context),
            expected_task=context is not None and tuple(context[:2]) == (thread, task),
            expected_thread=app.chat_id == thread,
            active_count=len(app.active), source_active=("attachment-table", thread, task) in app.active,
            scope_count=scope_count(), selected=combo.current(),
            card_slot=app._attachment_table_selected, revision=app._attachment_table_revision,
            widgets=widgets,
        )

    # Never log source values or task identifiers. stdout is preserved even
    # when the subprocess error traceback is trimmed by the enclosing test.
    observation = {"requested_slot": slot,
                   "widget_columns": "role manager mapped view x y width height reqwidth reqheight"}
    try:
        observation["before_idle"] = snapshot()
        app.root.update_idletasks()  # Geometry only; no new click or retry.
        observation["after_idle"] = snapshot()
    except TclError:
        observation["snapshot_error"] = "TclError"
    print("relation-selector-map: " + json.dumps(observation, separators=(",", ":")), flush=True)
    case.assertTrue(was_viewable, "source selector was not visible before diagnostic idle")


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    original = AssistantAPI.request
    writes, owners = [], []
    arrivals = []
    release, pending = Event(), Event()
    stage, index = 0, 0
    next_source = None
    task = None
    sources = originals(mode == "missing")
    paths = []
    for n, (name, raw, _) in enumerate(sources):
        location = folder / f"slot-{n}"
        location.mkdir()
        p = location / name
        p.write_bytes(raw)
        paths.append(str(p))

    def request(api, path, data=None, **kw):
        if data is not None:
            writes.append((path, data, kw.get("source_preview", False)))
        record = original(api, path, data, **kw)
        if path.endswith("/relation-compare"):
            arrivals.append(record)
            if mode == "foreign":
                return {**record, "context_refs": [{**record["context_refs"][0], "row":True},
                                                    *record["context_refs"][1:]]}
            if mode == "late":
                pending.set()
                case.assertTrue(release.wait(5), "synthetic UI visit did not release read")
        return record

    def pick(app, thread):
        ix = next(i for i, r in enumerate(app.thread_rows) if r["id"] == thread)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def card(app):
        return app.attachment_card.get("1.0", "end-1c")

    def walk(w):
        yield w
        for child in w.winfo_children():
            yield from walk(child)

    def scope_calls():
        return [(p,d,f) for p,d,f in writes if "/sources/" in p]

    def require_fit(win, control):
        case.assertTrue(control.winfo_viewable(), str(control))
        case.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth(), str(control))
        case.assertGreaterEqual(control.winfo_height(), control.winfo_reqheight(), str(control))
        case.assertLessEqual(control.winfo_rootx() + control.winfo_width(), win.winfo_rootx() + win.winfo_width())
        case.assertLessEqual(control.winfo_rooty() + control.winfo_height(), win.winfo_rooty() + win.winfo_height())

    def select_source(app, slot, afterwards):
        nonlocal stage, next_source
        combo = app.attachment_table_choice
        require_visible_source_choice(case, app, slot, owners[0], task, lambda: len(scope_calls()))
        next_source = (slot, afterwards, len(scope_calls()), app.attachment_table_context,
                       app._attachment_table_revision)
        # Tk's stock native combobox posts its selection event at "mark".
        # Do not combine this gesture with a source click in the same
        # callback before the selected row has actually been painted.
        app.root.tk.call("ttk::combobox::SelectEntry", str(combo), slot)
        stage = "source-selected"

    def click_source(app, slot):
        control = app.attachment_table_read
        case.assertTrue(app._current_table_card(app.attachment_table_context))
        case.assertEqual(app.attachment_table_choice.current(), slot)
        case.assertEqual(app._attachment_table_selected, slot)
        case.assertTrue(control.instate(["!disabled"]))
        require_fit(app.root, control)
        x, y = control.winfo_width() // 2, control.winfo_height() // 2
        case.assertIs(app.root.winfo_containing(control.winfo_rootx()+x, control.winfo_rooty()+y),
                      control, "the selected source button must be visibly clickable")
        # One actual button press/release at the painted control, not a
        # programmatic command on a retired or unpainted selection.
        control.event_generate("<ButtonPress-1>", x=x, y=y)
        control.event_generate("<ButtonRelease-1>", x=x, y=y)
        case.assertIn(("attachment-table", owners[0], task), app.active,
                      "one explicit click must begin the exact selected source read")

    def drive(app):
        nonlocal stage, index, task
        if not app.snapshot or (stage not in (7,8,9) and app.active):
            return False
        if stage == 0:
            owners[:] = [original(app.api, BASE + "/threads", {"title":"同名库存"})["id"] for _ in range(2)]
            app.refresh(explicit=True)
        elif stage == 1:
            if app.chat_id != owners[0]:
                if any(r["id"] == owners[0] for r in app.thread_rows):
                    pick(app, owners[0])
                return False
            app.root.geometry("700x500")
            with patch("tkinter.filedialog.askopenfilenames", new=lambda *a,**kw:tuple(paths)):
                app.attach_button.invoke()
        elif stage == 2:
            case.assertEqual(app.attachment_list.size(), 4)
            app.root.update_idletasks()
            require_fit(app.root, app.attachment_field_example)
            require_fit(app.root, app.attachment_relation_plan)
            app.compose.insert("1.0", NATURAL)
            app.compose.event_generate("<KeyRelease>", keysym="a")
            with patch("assistant_desktop.read_chat_attachments", side_effect=AssertionError("no new file reads")):
                app.attachment_relation_plan.invoke()
            app.root.update_idletasks()
            win = app._relation_plan_window
            case.assertIsNotNone(win)
            controls = list(walk(win))
            choices = [w for w in controls if w.winfo_class() == "TRadiobutton"]
            case.assertEqual(len(choices), 2, "旧等值问法和新比较词必须由用户明确区分选择")
            eq = next(w for w in choices if w.cget("text").startswith("核对："))
            comp = next(w for w in choices if w.cget("text").startswith("比较："))
            adopt = next(w for w in controls if w.winfo_class() == "TButton" and w.cget("text") == "采用此问法")
            labels = [w for w in controls if w.winfo_class() == "TLabel"]
            texts = lambda:[w.cget("text") for w in labels]
            case.assertIn(EQUAL, texts())
            case.assertNotIn(COMPARE, texts())
            comp.invoke()
            case.assertIn(COMPARE, texts())
            eq.invoke()
            case.assertIn(EQUAL, texts())
            comp.invoke()
            for width in (360, 420, 700):
                win.geometry(f"{width}x460")
                app.root.update_idletasks()
                for control in [*labels, *choices, adopt]:
                    require_fit(win, control)
            case.assertEqual(writes, [])
            case.assertEqual(app.compose.get("1.0","end-1c"), NATURAL)
            with patch("assistant_desktop.read_chat_attachments", side_effect=AssertionError("no new file reads")):
                adopt.invoke()
            case.assertEqual(writes, [])
            case.assertEqual(app.compose.get("1.0","end-1c"), COMPARE)
            app.send_button.invoke()
            case.assertFalse(app.attachment_relation_plan.winfo_manager())
        elif stage == 3:
            links = original(app.api, thread_path(owners[0]) + "/task-links")["tasks"]
            if not links or links[0]["state"] not in ("complete", "failed"):
                app.refresh(explicit=True)
                return False
            task = links[0]["task_id"]
            if app.attachment_history_rows != ((task,links[0]["state"]),):
                app.refresh(explicit=True)
                return False
            case.assertEqual([p for p,_,_ in writes], [thread_path(owners[0])+"/attachment-batches"]+
                             [f"/api/tasks/{task}/files"]*4)
            doc = original(app.api, f"/api/tasks/{task}")
            case.assertEqual(doc["instruction"], COMPARE)
            if mode == "missing":
                case.assertEqual(doc["state"], "failed")
                case.assertIsNone(doc["result"])
                app.attachment_history_button.invoke()
                case.assertFalse(app.attachment_read.instate(["!disabled"]))
                case.assertFalse(app.attachment_table_actions.winfo_manager())
                case.assertNotIn(DATE, card(app))
                return True
            case.assertEqual(doc["state"], "complete")
            case.assertEqual(doc["result"]["files"], [{"filename":n,"sha256":h} for n,_,h in sources])
            app.attachment_history_button.invoke()
            app.attachment_read.invoke()
        elif stage == 4:
            text = card(app)
            for part in ("已逐份比较原文关系 · 4 份附件",
                         "字面值：不一致；原始类型：不一致。",
                         "数值（未格式化）", "布尔值（1 = TRUE）", "日期（未格式化）",
                         "TXT 第 3 行", "实体 A7 / 值 B7", "实体 A9 / 值 B9", "实体 A11 / 值 B11",
                         "未调用模型"):
                case.assertIn(part,text)
            case.assertTrue(app.attachment_table_actions.winfo_manager())
            app.root.update_idletasks()
            require_fit(app.root, app.attachment_table_read)
            options = app.attachment_table_choice.cget("values")
            case.assertEqual(len(options), 4)
            case.assertIn("TXT 第 3 行", options[0])
            case.assertIn("项目!B7", options[1])
            case.assertIn("项目!B9", options[2])
            case.assertIn("项目!B11", options[3])
            case.assertEqual(scope_calls(), [])
            if mode in ("foreign","late"):
                select_source(app, 2, 6 if mode == "foreign" else 7)
                return False
            click_source(app, 0)
        elif stage == "source-selected":
            slot, afterwards, before, context, revision = next_source
            case.assertIs(app.attachment_table_context, context)
            case.assertEqual(app.attachment_table_choice.current(), slot)
            case.assertEqual(len(scope_calls()), before,
                             "selection alone must not submit an original read")
            # Wait only for the stock selection/geometry event, not for a
            # failed request to be retried. The existing 12s fixture bound
            # still applies if the native control never becomes reachable.
            app.root.update_idletasks()
            if (app._attachment_table_selected != slot or app._attachment_table_revision <= revision
                    or not app.attachment_table_read.winfo_viewable()
                    or app.attachment_table_read.instate(["disabled"])):
                return False
            case.assertFalse(app._attachment_table_visible)
            case.assertIn("已逐份比较原文关系", card(app))
            click_source(app, slot)
            stage = afterwards
            return False
        elif stage == 5:
            label = ("文本","数值（未格式化）","布尔值（1 = TRUE）","日期（未格式化）")[index]
            location = ("实体第 3 行第 1 列 / 值第 2 列", "实体 A7 / 值 B7", "实体 A9 / 值 B9", "实体 A11 / 值 B11")[index]
            literal = ("1", "1", "1", DATE)[index]
            name, _, digest = sources[index]
            text = card(app)
            case.assertIn(f"附件 {index+1} · {name}",text)
            case.assertIn(location,text)
            case.assertIn(f"「{TARGET}」：{literal}〔{label}〕",text)
            case.assertIn(digest,text)
            case.assertNotIn("已逐份比较原文关系",text)
            case.assertEqual(arrivals[index]["attachment"], index+1)
            case.assertEqual(arrivals[index]["sha256"], digest)
            case.assertEqual(arrivals[index]["value"],literal)
            case.assertEqual([p for p,_,_ in scope_calls()],
                             [f"/api/tasks/{task}/sources/{i}/relation-compare" for i in range(index+1)])
            index += 1
            if index < len(sources):
                select_source(app, index, 5)
                return False
            with closing(HTTPConnection("127.0.0.1", app.api.port, timeout=5)) as conn:
                conn.request("GET",f"/api/tasks/{task}/result.md")
                response=conn.getresponse()
                case.assertEqual(response.status,200)
                case.assertIn("字面值：不一致；原始类型：不一致。",response.read().decode())
            case.assertEqual(original(app.api, thread_path(owners[1])+"/task-links")["tasks"], [])
            return True
        elif stage == 6:
            case.assertIn("未显示原文", card(app))
            case.assertNotIn("实体 A9 / 值 B9", card(app))
            case.assertFalse(app.attachment_table_actions.winfo_manager())
            case.assertEqual(len(scope_calls()),1)
            return True
        elif stage == 7:
            if not pending.is_set():
                return False
            pick(app,owners[1])
        elif stage == 8:
            if app.chat_id != owners[1]:
                return False
            pick(app,owners[0])
        else:
            if app.chat_id != owners[0]:
                return False
            release.set()
            if app.active:
                return False
            case.assertNotIn("已核对全批原件关系",card(app))
            case.assertFalse(app._attachment_table_visible)
            case.assertEqual(len(scope_calls()),1)
            return True
        stage += 1
        return False

    with patch.object(AssistantAPI,"request",request), patch("server.ask_model",side_effect=AssertionError("offline only")):
        try:
            case.run_app(folder/"ordinary.sqlite",drive)
        finally:
            release.set()


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated loopback required")
class NativeRelationComparison(unittest.TestCase):
    def test_selector_observation_preserves_the_first_geometry_verdict(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from tkinter import Tk, ttk
        from types import SimpleNamespace
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux

        loopback_only_linux()
        root = Tk()
        self.addCleanup(root.destroy)
        tray = ttk.Frame(root)
        actions = ttk.Frame(tray)
        combo = ttk.Combobox(actions, values=("first", "second"), state="readonly")
        tray.pack()
        actions.pack()
        combo.pack()
        combo.current(0)
        root.update()
        context = ("test-thread", "test-task")
        app = SimpleNamespace(root=root, attachment_tray=tray, attachment_table_actions=actions,
                              attachment_table_choice=combo, attachment_table_context=context,
                              chat_id=context[0], active=set(), _attachment_table_selected=0,
                              _attachment_table_revision=1,
                              _current_table_card=lambda c: c is context)
        gestures = []
        combo.bind("<<ComboboxSelected>>", lambda _event: gestures.append("selected"))
        idle = []
        root.after_idle(lambda: idle.append("done"))
        with redirect_stdout(StringIO()) as output:
            require_visible_source_choice(self, app, 1, *context, lambda: 0)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(idle, [], "a visible selector must not change event ordering")
        root.update_idletasks()
        self.assertEqual(idle, ["done"])

        for recovered in (False, True):
            with self.subTest(recovered=recovered):
                tray.pack_forget()
                root.update_idletasks()
                self.assertFalse(combo.winfo_viewable())
                if recovered:
                    root.after_idle(tray.pack)
                with redirect_stdout(StringIO()) as output, self.assertRaisesRegex(
                        AssertionError, "not visible before diagnostic idle"):
                    require_visible_source_choice(self, app, 1, *context, lambda: 0)
                lines = output.getvalue().splitlines()
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith("relation-selector-map: "))
                record = json.loads(lines[0].partition(": ")[2])
                self.assertEqual(record["requested_slot"], 1)
                for tag, expected in (("before_idle", False), ("after_idle", recovered)):
                    snapshot = record[tag]
                    by_role = {values[0]: values for values in snapshot["widgets"]}
                    self.assertEqual(set(by_role), {"selector", "actions", "tray", "root"})
                    self.assertEqual(bool(by_role["selector"][3]), expected)
                    self.assertEqual(bool(by_role["tray"][3]), expected)
                    self.assertEqual(by_role["tray"][1], "pack" if expected else "")
                    self.assertGreater(by_role["selector"][8], 0)
                    self.assertEqual((snapshot["current_context"], snapshot["expected_task"],
                                      snapshot["expected_thread"], snapshot["scope_count"],
                                      snapshot["source_active"]), (True, True, True, 0, False))
                self.assertEqual(combo.current(), 0)
                self.assertEqual(gestures, [], "observer must not select or click")

    def check(self,mode):
        with TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,"-B",__file__,"--fixture",folder,mode],
                                  capture_output=True,text=True,timeout=40)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3500:])
    def test_explicit_comparison_instead_of_equality_and_four_ordered_typed_sources(self):
        self.check("compare")
    def test_wrong_physical_context_type_is_not_displayed(self):
        self.check("foreign")
    def test_late_same_thread_revisit_cannot_paint_old_comparison_source(self):
        self.check("late")
    def test_missing_entity_has_no_partial_values_or_source_controls(self):
        self.check("missing")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main()
