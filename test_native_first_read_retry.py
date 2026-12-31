"""A lost first overview is not a reason to start a second service or a model."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import unix_launcher
from assistant_desktop import AssistantAPI, BASE, ClientError
from evidence.desktop import test_ordinary_memory_native as native


def _visible_connection_badges(root, labels, port):
    """Inspect the initial layout, not a retry of the first overview read."""
    matches = [w for w in labels if str(port) in w.cget("text")]
    badges = [w for w in matches if w.winfo_viewable()]
    # The launcher builds these two packed labels while the root is withdrawn.
    # A timed test poll can see the mapped root before native pack idles run.
    # Only this exact pending-layout state gets one geometry-idle flush; do
    # not wait, run a general event loop, or rescue missing/ambiguous labels.
    if (not badges and len(matches) == 1 and len(labels) == 2
            and root.winfo_viewable()
            and all(w.winfo_manager() == "pack" and not w.winfo_ismapped()
                    and w.winfo_width() == w.winfo_height() == 1
                    and w.winfo_reqwidth() > 1 and w.winfo_reqheight() > 1
                    for w in labels)):
        root.update_idletasks()
        badges = [w for w in labels if w.winfo_viewable() and str(port) in w.cget("text")]
    return badges


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private Linux Tk fixture required")
class FirstReadRetry(unittest.TestCase):
    def test_lost_first_overview_refreshes_same_offline_workspace(self):
        self.check_lost_first_overview()

    def test_unavailable_font_family_at_144dpi_remains_clickable(self):
        # A named fallback and DPI can contaminate another Tk root in the
        # same process. Use the real missing-family path only in this child.
        r = subprocess.run([sys.executable, "-B", "-m", "test_native_first_read_retry",
                            "--font-fallback"], capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_initial_pack_idle_only_resolves_real_pending_geometry(self):
        r = subprocess.run([sys.executable, "-B", "-m", "test_native_first_read_retry",
                            "--initial-layout"], capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def check_initial_pack_idle_only_resolves_real_pending_geometry(self):
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry("700x500")
        root.update()
        self.assertTrue(root.winfo_viewable())
        port = 42747
        message = f"状态未确认 · 127.0.0.1:{port} · 点「刷新」重试，无需配置模型。"

        def labels(*, parent_packed=True, matching_text=message, badge_packed=True):
            outer = ttk.Frame(root)
            if parent_packed:
                outer.pack(fill="both", expand=True)
            badge, status = ttk.Label(outer, text=matching_text), ttk.Label(outer, text="未收到完整的工作区概览。")
            if badge_packed:
                badge.pack()
            status.pack()
            return outer, badge, status

        outer, badge, status = labels()
        pair = [badge, status]
        # Reproduces the hosted state with real Tk, not mocked visibility:
        # root mapped; both native labels packed, yet geometry still 1x1.
        self.assertEqual([(w.winfo_manager(), bool(w.winfo_ismapped()), w.winfo_width(), w.winfo_height())
                          for w in pair], [("pack", False, 1, 1)] * 2)
        self.assertEqual([w for w in pair if w.winfo_viewable() and str(port) in w.cget("text")], [])
        with patch.object(root, "update_idletasks", wraps=root.update_idletasks) as idle:
            self.assertEqual(_visible_connection_badges(root, pair, port), [badge])
            idle.assert_called_once_with()
        self.assertTrue(badge.winfo_viewable())
        self.assertTrue(status.winfo_viewable())
        self.assertEqual(badge.cget("text"), message)
        outer.destroy()

        for kwargs, expected_idle in (({"parent_packed": False}, 1), ({"badge_packed": False}, 0),
                                      ({"matching_text": "本机未连接"}, 0)):
            with self.subTest(kwargs=kwargs):
                outer, badge, status = labels(**kwargs)
                with patch.object(root, "update_idletasks", wraps=root.update_idletasks) as idle:
                    self.assertEqual(_visible_connection_badges(root, [badge, status], port), [])
                    self.assertEqual(idle.call_count, expected_idle)
                self.assertFalse(badge.winfo_viewable())
                outer.destroy()

        outer, badge, status = labels(matching_text="本机未连接")
        root.update_idletasks()
        self.assertTrue(badge.winfo_viewable())
        with patch.object(root, "update_idletasks", wraps=root.update_idletasks) as idle:
            self.assertEqual(_visible_connection_badges(root, [badge, status], port), [])
            idle.assert_not_called()
        outer.destroy()

    def check_lost_first_overview(self, fallback=False):
        draft = "尚未提交的行程草稿"
        reads, writes = [], []
        clicked = False
        request = AssistantAPI.request

        def lose_first_reply(api, path, data=None, **kw):
            if data is not None:
                writes.append(path)
            reply = request(api, path, data, **kw)
            if path == BASE and data is None:
                reads.append(api.port)
                if len(reads) == 1:
                    raise ClientError("未收到完整的工作区概览。")
            return reply

        def visit(app):
            nonlocal clicked
            if app.active or not reads or not app.root.winfo_viewable():
                return False
            root = app.root
            if len(reads) == 1:
                if clicked:
                    return False
                if app.connection.get().startswith("连接本机服务"):
                    return False
                labels = [w for w in app.tabs.master.winfo_children()
                          if w.winfo_class() == "TLabel"]
                badges = _visible_connection_badges(root, labels, reads[0])
                if len(badges) != 1:
                    # Preserve failure after the single eligible initial layout
                    # flush. No further idle, delay, click or overview read.
                    # These are only the disposable fixture's label values.
                    from tkinter import font, ttk
                    self.fail({
                        "badge_matches": len(badges), "overview_reads": len(reads), "writes": len(writes),
                        "connection": app.connection.get(),
                        "tk": root.tk.call("package", "provide", "Tk"),
                        "theme": ttk.Style(root).theme_use(), "workspace_style": app._workspace_style,
                        "root_geometry": root.winfo_geometry(),
                        "screen": (root.winfo_screenwidth(), root.winfo_screenheight()),
                        "scaling": root.tk.call("tk", "scaling"),
                        "actual_font": font.nametofont("TkDefaultFont", root=root).actual(),
                        "labels": [{"text": w.cget("text"), "textvariable": str(w.cget("textvariable")),
                                    "manager": w.winfo_manager(), "mapped": bool(w.winfo_ismapped()),
                                    "viewable": bool(w.winfo_viewable()), "geometry": w.winfo_geometry(),
                                    "requested_size": (w.winfo_reqwidth(), w.winfo_reqheight())}
                                   for w in labels],
                    })
                badge, = badges
                self.assertNotIn("server.py", badge.cget("text"))
                self.assertIn("刷新", badge.cget("text"))
                self.assertIn("状态未确认", badge.cget("text"))
                self.assertIn("无需配置模型", badge.cget("text"))
                self.assertIn("尚未确认", app.history.get("1.0", "end-1c"))
                app.compose.insert("1.0", draft)
                refresh, = [w for w in app.mobile_button.master.winfo_children()
                            if w.winfo_class() == "TButton" and w.cget("text") == "刷新"]
                root.geometry("700x500")
                root.update()
                if fallback:
                    self.assertEqual((root.winfo_width(), root.winfo_height()), (700, 500))
                    actions = [w for w in refresh.master.winfo_children() if w.winfo_class() == "TButton"]
                    for w in actions:
                        self.assertTrue(w.winfo_viewable(), w.cget("text"))
                        self.assertGreaterEqual(w.winfo_width(), w.winfo_reqwidth(), w.cget("text"))
                        self.assertGreaterEqual(w.winfo_height(), w.winfo_reqheight(), w.cget("text"))
                        x, y = w.winfo_width()//2, w.winfo_height()//2
                        self.assertIs(root.winfo_containing(w.winfo_rootx()+x, w.winfo_rooty()+y),
                                      w, w.cget("text"))
                    self.assertEqual({w.cget("text") for w in actions},
                                     {"多文件工作台", "刷新", app.mobile_button.cget("text")})
                x, y = refresh.winfo_width()//2, refresh.winfo_height()//2
                self.assertIs(root.winfo_containing(refresh.winfo_rootx()+x, refresh.winfo_rooty()+y),
                              refresh, [(w.cget("text"), w.winfo_reqwidth(), w.winfo_geometry(), str(w.cget("width")))
                                       for w in refresh.master.winfo_children() if w.winfo_class() == "TButton"])
                clicked = True
                refresh.event_generate("<ButtonPress-1>", x=x, y=y)
                refresh.event_generate("<ButtonRelease-1>", x=x, y=y)
                return False
            if not app.snapshot:
                return False
            self.assertTrue(clicked)
            self.assertEqual(reads, [app.api.port] * 2)
            self.assertIs(app.snapshot["model_enabled"], False)
            self.assertIn("暂不生成模型回答", app.history.get("1.0", "end-1c"))
            self.assertEqual(app.compose.get("1.0", "end-1c"), draft)
            self.assertEqual(app.thread_rows, [])
            self.assertEqual(writes, [])
            return True

        initialize = unix_launcher._initialize_tk
        def fixed_font(*args):
            from tkinter import font
            tk, root = initialize(*args)
            family = "Noto Sans CJK SC"
            if fallback:
                root.tk.call("tk", "scaling", 2.0)
                family = "R192 Nonexistent Family"
                self.assertNotIn(family, font.families(root))
            font.nametofont("TkDefaultFont", root=root).configure(family=family, size=12)
            return tk, root

        with (TemporaryDirectory() as tmp, patch.object(unix_launcher, "_initialize_tk", fixed_font),
              patch.object(AssistantAPI, "request", lose_first_reply)):
            native.OrdinaryMemoryNative().run_app(Path(tmp)/"empty.sqlite", visit, discard_verified_text=True)


if __name__ == "__main__" and sys.argv[1:] in (["--font-fallback"], ["--initial-layout"]):
    case = FirstReadRetry()
    try:
        if sys.argv[1] == "--initial-layout":
            case.check_initial_pack_idle_only_resolves_real_pending_geometry()
        else:
            # Same single Refresh and all original observations; only the
            # initial font and DPI differ.
            case.check_lost_first_overview(fallback=True)
    finally:
        case.doCleanups()
