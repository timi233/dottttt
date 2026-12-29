"""A late mixed source preview must not interrupt a newer reading position."""
from base64 import b64encode
from ctypes import CDLL, c_double, c_int, c_void_p
import json
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, main
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit as _Dashboard
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler
from test_attachment_typed_field import book, cols, txt, word


class ReadingIntent(TestCase):
    setUp = _Dashboard.setUp
    held = _Dashboard.held

    def test_pageup_while_exact_word_pending_does_not_jump_back_on_receipt(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        thread = self.api.request(BASE+"/threads", {"title":"阅读位置"})["id"]
        field, name = "库位", "库位记录"+"合成清单"*6+".docx"
        values = [p+"临时核对记录"*9 for p in ("甲", "乙", "丙", "丁")]
        originals = (txt(field+"："+values[0]), word(field+"："+values[1], name=name),
                     word(field+"："+values[2], name=name), book(cols(13,field,values[3])))
        rid = uuid4().hex
        task = self.api.request(BASE+"/threads/"+thread+"/attachment-batches", {
            "request_id":rid, "instruction":"逐份列出这四份附件中「库位」的原文值", "expected":4,
            "files":[{"filename":n, "sha256":d} for n,_,d in originals]}, source_preview=True)["batch_id"]
        start = "/api/tasks/"+task
        for i,(n,data,_) in enumerate(originals):
            self.api.request(start+"/files", {"event_id":rid+":"+str(i), "filename":n,
                "data":b64encode(data).decode()}, source_preview=True)
        end = monotonic()+8
        while monotonic()<end:
            row = self.api.task(task)
            if row["state"] in ("complete","failed"):
                break
            sleep(.015)
        self.assertEqual((row["state"], row["result"]["mode"]), ("complete","literal-fields"))
        for value in values:
            self.assertIn(value,row["result"]["text"])
        b=self.b
        window=bind(CDLL("libgtk-3.so.0"),"gtk_widget_get_toplevel",c_void_p,c_void_p)(b.view)
        bind(CDLL("libgtk-3.so.0"),"gtk_window_resize",None,c_void_p,c_int,c_int)(window,480,660)
        bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_web_view_set_zoom_level",None,c_void_p,c_double)(b.view,1.5)
        real=Handler.reply
        arrived,release=Event(),Event()
        posts=[]
        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="POST" and "WebKit" in handler.headers.get("User-Agent",""):
                posts.append((handler.path,status))
                if handler.path==start+"/sources/2":
                    arrived.set()
                    if not release.wait(14):
                        raise AssertionError("held synthetic source response not released")
            return real(handler,status,body,html)
        with patch.object(Handler,"reply",reply):
            try:
                b.navigate(f"http://127.0.0.1:{self.srv.server_port}/#task={task}")
                b.expect("innerWidth===320&&!el('result').hidden&&el('sources').children.length===4",
                         "actual 150% WebKit four-original report not available at 320 CSS pixels")
                b.act("el('hashes').open=true;window.trigger=el('sources').children[2].querySelector('button');"
                      "trigger.focus();trigger.scrollIntoView({block:'center'});")
                b.expect("trigger.innerText.includes('附件 3')&&document.activeElement===trigger&&scrollY>innerHeight/2",
                         "third slot not distinguishable or page not scrollable")
                keypress(b,0xff0d)
                self.held(arrived)
                b.act("window.startY=scrollY")
                b.spin(.08)
                keypress(b,0xff55)  # real Page Up; reader resumes earlier report without focusing a new control
                b.expect("scrollY<startY-60&&document.activeElement===trigger",
                         "real Page Up did not move while source was pending")
                b.spin(.45)
                b.act("window.readY=scrollY")
                b.spin(.08)
                release.set()
                b.expect("!el('sourceBody').hidden&&el('sourceBody').textContent.includes('丙临时核对记录')",
                         "matched third slot did not complete")
                b.spin(.18)
                b.act("document.title=JSON.stringify([readY,scrollY,document.activeElement.id])")
                b.spin(.07)
                metrics=b._title(b.view).decode()
                read_y, final_y, _ = json.loads(metrics)
                self.assertAlmostEqual(read_y, final_y, delta=2, msg='late read displaced page: '+metrics)
                b.expect("document.activeElement===trigger&&document.documentElement.scrollWidth<=innerWidth",
                         "late source stole keyboard or clipped the page")
                # Revisiting the source explicitly without later navigation must still
                # focus the verified excerpt. No automatic extra request is allowed.
                b.act("el('sourceClose').click();trigger.focus();trigger.scrollIntoView({block:'center'});")
                keypress(b,0xff0d)
                b.expect("document.activeElement===el('sourceBody')&&el('sourceBody').textContent.includes('丙临时核对记录')",
                         "explicit fresh read without moving lost its normal keyboard destination")
            finally:
                release.set()
        self.assertEqual(posts,[(start+"/sources/2",200)]*2)
        self.assertEqual(self.api.task(task)["result"],row["result"])
        model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2,defaultTest="ReadingIntent")
