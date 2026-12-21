"""Plan, ownership and first-map tests; none substitute for Windows acceptance."""
import gc
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import windows_tk_startup_geometry as g


class PlanTests(unittest.TestCase):
    def fit(self, frame, work, *, client=None, monitor=None, minimum=(700, 500)):
        x, y, r, b = frame
        client = client or (x+8, y+32, r-8, b-8)
        return g._fit_frame(frame, client, monitor or work, work, minimum)

    def test_previous_default_moves_and_trims_only_the_height(self):
        # (164,187)+(990,710) observed hosted client; illustrative measured
        # decorations/rcWork here. The native gate must measure both itself.
        self.assertEqual(self.fit((156,155,1162,905), (0,0,1024,720)), (18,0,1024,720))

    def test_already_fits_leaves_os_placement_untouched(self):
        self.assertIsNone(self.fit((125,80,1131,830), (0,0,1920,1040)))

    def test_translate_keeps_full_size_no_unneeded_centering(self):
        self.assertEqual(self.fit((230,200,1236,950), (0,0,1200,900)), (194,150,1200,900))

    def test_negative_origin_and_left_and_top_docks(self):
        self.assertEqual(self.fit((-1300,-60,-294,690), (-1240,-40,0,800)),
                         (-1240,-40,-234,710))

    def test_tiny_work_area_never_drops_below_minimum(self):
        self.assertEqual(self.fit((100,100,1106,850), (24,20,640,480)), (24,20,740,560))

    def test_large_asymmetric_scaled_decorations_not_fixed_constants(self):
        self.assertEqual(self.fit((110,-140,1300,774), (100,-500,1300,600),
                                  client=(128,-88,1281,752)), (110,-314,1300,600))

    def test_bad_work_area_or_noncontained_client_abstains(self):
        frame = (30,20,1036,770)
        for work, mon, inner in [
                ((10,10,10,750), (0,0,1024,768), None),
                ((-10,0,1000,750), (0,0,1024,768), None),
                ((0,0,1024,750), (0,0,1024,768), (10,10,1000,730)),
                ((0,0,1024,750), (0,0,1024,768), (40,40,50,60))]:
            with self.subTest(work=work, inner=inner):
                self.assertIsNone(self.fit(frame, work, client=inner, monitor=mon))


def _setrect(rect, values):
    rect.left, rect.top, rect.right, rect.bottom = values


class User32Double:
    def __init__(self, client=(164,187,1154,897), frame=(156,155,1162,905), work=(0,0,1024,720)):
        self._client, self._frame, self._work = client, frame, work
        self.owns = lambda hwnd: hwnd in (12, 34)
        self.ancestor = lambda hwnd, method: 34 if (hwnd, method) == (12,2) else None
        self.visible, self.iconic, self.zoomed = (lambda h: True), (lambda h: False), (lambda h: False)
        self.position = Mock(return_value=True)

    def client(self, hwnd, out):
        x,y,r,b = self._client
        _setrect(out._obj, (0,0,r-x,b-y))
        return hwnd == 12

    def frame(self, hwnd, out):
        _setrect(out._obj, self._frame)
        return hwnd == 34

    def to_screen(self, hwnd, point):
        point._obj.x += self._client[0]
        point._obj.y += self._client[1]
        return hwnd == 12

    def monitor(self, hwnd, flags):
        return 56 if (hwnd, flags) == (34,2) else 0

    def info(self, handle, out):
        _setrect(out._obj.rcMonitor, (0,0,1024,768))
        _setrect(out._obj.rcWork, self._work)
        return handle == 56 and out._obj.cbSize == g.C.sizeof(g._MonitorInfo)


def _root():
    root = Mock()
    for name, result in {"winfo_id":12, "winfo_ismapped":True, "state":"normal",
                         "overrideredirect":False, "attributes":0, "winfo_rootx":164,
                         "winfo_rooty":187, "winfo_width":990, "winfo_height":710,
                         "minsize":(700,500)}.items():
        getattr(root, name).return_value = result
    return root


class NativeContractTests(unittest.TestCase):
    def test_only_our_wrapper_moves_with_no_activation_or_stacking_change(self):
        api = User32Double()
        self.assertTrue(g._fit_native(_root(), api))
        api.position.assert_called_once_with(34, None, 18, 0, 1006, 720, 0x214)

    def test_translate_without_resize(self):
        api = User32Double(client=(164,187,964,787), frame=(156,155,972,795))
        root = _root()
        root.winfo_width.return_value, root.winfo_height.return_value = 800, 600
        self.assertTrue(g._fit_native(root, api))
        api.position.assert_called_once_with(34, None, 156, 80, 816, 640, 0x215)

    def test_absent_native_data_never_moves_never_guesses(self):
        for op in ("client", "frame", "to_screen", "ancestor", "visible", "owns", "monitor", "info"):
            api = User32Double()
            setattr(api, op, lambda *_: 0)
            with self.subTest(op=op):
                self.assertFalse(g._fit_native(_root(), api))
                api.position.assert_not_called()

    def test_other_process_top_and_maximized_or_iconic_and_non_normal_tk_abstain(self):
        for name, change in [
                ("foreign-top", lambda a,r: setattr(a,"owns",lambda h: h==12)),
                ("iconic", lambda a,r: setattr(a,"iconic",lambda _: True)),
                ("zoomed", lambda a,r: setattr(a,"zoomed",lambda _: True)),
                ("hidden", lambda a,r: setattr(r.winfo_ismapped,"return_value",False)),
                ("zoomed-Tk", lambda a,r: setattr(r.state,"return_value","zoomed")),
                ("override", lambda a,r: setattr(r.overrideredirect,"return_value",True)),
                ("fullscreen", lambda a,r: setattr(r.attributes,"return_value",True))]:
            api, root = User32Double(), _root()
            change(api,root)
            with self.subTest(name=name):
                self.assertFalse(g._fit_native(root, api))
                api.position.assert_not_called()

    def test_mixed_native_tk_origin_or_size_abstains(self):
        for method in ("winfo_rootx", "winfo_rooty", "winfo_width", "winfo_height"):
            api, root = User32Double(), _root()
            getattr(root,method).return_value += 1
            with self.subTest(method=method):
                self.assertFalse(g._fit_native(root, api))
                api.position.assert_not_called()

    def test_native_refusal_not_success_or_retried(self):
        api = User32Double()
        api.position.return_value = False
        self.assertFalse(g._fit_native(_root(), api))
        self.assertEqual(api.position.call_count, 1)


class TkMapTests(unittest.TestCase):
    def check_map(self, pre_mapped):
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display required")
        # A later threaded backend test must not collect a Tk interpreter
        # on its service thread. Release test-held mock/widget cycles here.
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        observed = []
        root.bind("<Map>", lambda event: observed.append(event.widget), add="+")
        root.withdraw()
        root.geometry("800x600")
        if pre_mapped:
            root.deiconify()
            root.update()
        with patch.object(g, "_User32"), patch.object(g, "_fit_native") as fit:
            g.schedule_startup_fit(root)
            fit.assert_not_called()
            if not pre_mapped:
                root.update()
                fit.assert_not_called()
                root.deiconify()
            root.update()
            fit.assert_called_once()
            self.assertIs(fit.call_args.args[0], root)
            self.assertEqual(root.winfo_width(), 800)
            self.assertIn(root, observed)
            root.withdraw()
            root.update()
            root.geometry("750x550")
            root.deiconify()
            root.update()
            self.assertEqual(root.winfo_width(), 750)
            fit.assert_called_once()

    def test_mapped_before_product_construction(self):
        self.check_map(True)

    def test_waits_for_first_map_and_never_repositions_user_on_reopen(self):
        self.check_map(False)
