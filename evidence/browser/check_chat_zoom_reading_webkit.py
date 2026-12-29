"""An explicitly removed attachment must not leave zoomed keyboard users focused off-screen."""
from ctypes import CDLL, c_int, c_void_p, c_double
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_attachment_typed_field import src


class ZoomRead(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    pick = MixedFieldComposer.pick
    observe = Harness.observe

    def test_keyboard_removal_returns_to_an_on_screen_control_at_large_zoom(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a = self.api.request(BASE + "/threads", {"title":"核对原件顺序"})["id"]
        self.poll(); self.choose(a)
        b = self.b
        gtk, wk = CDLL("libgtk-3.so.0"), CDLL("libwebkit2gtk-4.1.so.0")
        win = bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(b.view)
        settings = bind(wk,"webkit_web_view_get_settings",c_void_p,c_void_p)(b.view)
        text_only = bind(wk,"webkit_settings_set_zoom_text_only",None,c_void_p,c_int)
        resize = bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)
        zoom = bind(wk,"webkit_web_view_set_zoom_level",None,c_void_p,c_double)
        draft = "保留原问题：逐份核对差异"
        common = "合成巡检会议交接说明"*10 + ".txt"
        files = [src(common, b"x"*n) for n in range(1,9)]
        b.act("$('prompt').value=" + json.dumps(draft) + ";$('prompt').dispatchEvent(new Event('input'));"
              "$('prompt').setSelectionRange(4,7);window.byteReads=0;"
              "for (const k of ['text','arrayBuffer','stream','slice']) {const fn=Blob.prototype[k];"
              "if(fn)Blob.prototype[k]=function(...xs){byteReads++;return fn.apply(this,xs)}}")
        with self.observe() as traffic:
            self.pick(files[:7])
            for only_text in (False, True):
                zoom(b.view,1); text_only(settings,only_text); zoom(b.view,2)
                for width in (320,700):
                    resize(win, width*(1 if only_text else 2), 700)
                    b.expect(f"innerWidth==={width}", "zoomed viewport did not settle")
                    self.pick(files[7:])
                    b.expect("document.querySelectorAll('#chatFiles li').length===8", "missing eighth original")
                    b.act("window.originals=chatFileDraft().files.slice();"
                          "window.finalRemove=$('chatFiles').lastElementChild.querySelector('button');"
                          "finalRemove.scrollIntoView({block:'center'});finalRemove.focus({preventScroll:true})")
                    b.expect("document.activeElement===finalRemove&&finalRemove.getBoundingClientRect().top>=0"
                             "&&finalRemove.getBoundingClientRect().bottom<=innerHeight"
                             "&&$('chatAddFiles').getBoundingClientRect().bottom<0",
                             "last removal control must be on screen, with the add control far above")
                    keypress(b, 0xff0d)
                    b.expect("document.activeElement===$('chatAddFiles')&&chatFileDraft().files.length===7",
                             "Enter did not remove the eighth file and restore the add control")
                    b.act("(()=>{const target=$('chatAddFiles').getBoundingClientRect();"
                          "document.title=JSON.stringify([target.top,target.bottom,innerHeight])})()")
                    b.spin(.18)
                    top,bottom,height=json.loads(b._title(b.view).decode())
                    self.assertTrue(0 <= top < bottom <= height,
                                    f"keyboard focus off-screen after removal: {width}px, text-only={only_text}, "
                                    f"add top={top}, bottom={bottom}, viewport={height}")
                    b.expect("chatFileDraft().files.every((file,i)=>file===originals[i])&&byteReads===0"
                             "&&document.documentElement.scrollWidth<=innerWidth"
                             "&&$('prompt').value==="+json.dumps(draft)+"&&$('prompt').selectionStart===4"
                             "&&$('prompt').selectionEnd===7","removal changed text, selection, or other originals")
            # Pointer-style click does not ask to navigate back up the page.
            self.pick(files[7:])
            b.act("window.finalRemove=$('chatFiles').lastElementChild.querySelector('button');"
                  "finalRemove.scrollIntoView({block:'center'});")
            b.expect("$('chatAddFiles').getBoundingClientRect().bottom<0","pointer precondition")
            b.act("finalRemove.dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}))")
            b.expect("document.activeElement===$('chatAddFiles')&&chatFileDraft().files.length===7"
                     "&&$('chatAddFiles').getBoundingClientRect().bottom<0&&byteReads===0",
                     "pointer removal unexpectedly navigated away from the attachment list")
            self.assertEqual(traffic, [])
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="ZoomRead",verbosity=2)
