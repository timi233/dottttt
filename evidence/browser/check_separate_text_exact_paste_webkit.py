"""Real WebKit paste in the independent text editor of a partially received attachment batch."""
import json
from ctypes import CDLL, c_char_p, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler
from test_attachment_typed_field import src


class SeparateTextPaste(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    pick = MixedFieldComposer.pick

    def test_no_silently_clipped_message_on_unfinished_attachment_batch(self):
        private_display()
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a, b = [self.api.request(BASE + "/threads", {"title": "同名交接"})["id"] for _ in range(2)]
        self.poll(); self.choose(a)
        label = "三份附件的「负责人」是谁？"
        self.b.act("$('prompt').value=" + json.dumps(label) + ";$('prompt').dispatchEvent(new Event('input'))")
        self.pick([src("原件.txt", s.encode()) for s in ("负责人：甲","负责人：乙","负责人：丙")])
        posts = []
        real = Handler.reply

        def reply(handler,status,body,html=False):
            if handler.server is self.srv and handler.command == "POST" and 'WebKit' in handler.headers.get('User-Agent',''):
                posts.append((handler.path,status))
                if handler.path.endswith("/files") and sum(p.endswith("/files") for p,_ in posts)==2:
                    # The second original was really committed; withhold its receipt.
                    status,body=503,{"error":"synthetic upload receipt unavailable"}
            return real(handler,status,body,html)

        with patch.object(Handler,"reply",reply):
            self.b.act("$('send').click()")
            self.b.expect("!sending && !$('chatSeparateOpen').hidden && !$('chatSeparateOpen').disabled",
                          "a genuine unfinished batch should allow an independent text message")
            task, = self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            path="/api/tasks/"+task["task_id"]
            self.assertEqual(self.api.request(path)["ready"],2)
            self.assertEqual(posts,[(BASE+"/threads/"+a+"/attachment-batches",201),(path+"/files",200),(path+"/files",200)])
            self.b.act("$('chatSeparateOpen').click();window.box=$('chatSeparateText');box.value='甲旧乙';"
                       "box.dispatchEvent(new Event('input'));box.focus();box.setSelectionRange(1,2,'backward');"
                       "window.pastes=0;box.addEventListener('paste',()=>pastes++)")
            gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
            atom = bind(gdk,"gdk_atom_intern_static_string",c_void_p,c_char_p)(b"CLIPBOARD")
            clip = bind(gtk,"gtk_clipboard_get",c_void_p,c_void_p)(atom)
            put = bind(gtk,"gtk_clipboard_set_text",None,c_void_p,c_char_p,c_int)
            paste = bind(CDLL("libwebkit2gtk-4.1.so.0"),"webkit_web_view_execute_editing_command",
                         None,c_void_p,c_char_p)
            fit="例"*7991+"\n𠮷不发送。"
            self.assertEqual(len(fit.encode("utf-16-le"))//2,7998)
            put(clip,(fit+"不要遗漏末尾例外。").encode(),-1);paste(self.b.view,b"Paste")
            self.b.expect("pastes===1","native paste not delivered")
            self.b.expect("box.value==='甲旧乙'&&document.activeElement===box&&box.selectionStart===1&&box.selectionEnd===2&&box.selectionDirection==='backward'&&"
                          "box.getAttribute('aria-describedby').split(' ').some(id=>$(id)?.innerText.includes('未粘贴'))",
                          "missing scoped paste correction")
            self.assertEqual(len(posts),3)
            put(clip,fit.encode(),-1);paste(self.b.view,b"Paste")
            expected="甲"+fit+"乙"
            self.b.expect("pastes===2&&box.value==="+json.dumps(expected)+
                          "&&!$('chatSeparateSend').disabled&&!box.getAttribute('aria-describedby').split(' ').some(id=>$(id)?.innerText.includes('未粘贴'))",
                          "exact corrected replacement not available intact")
            self.release.set()
            self.b.act("$('chatSeparateSend').click()")
            self.b.expect("!sending && !separateEditor && $('notice').innerText.includes('独立文字已保存') && "
                          "$('prompt').value==="+json.dumps(label),"separate text receipt altered original attachment draft")
            self.assertEqual(posts[3:],[(BASE+"/threads/"+a+"/turns",200)])
            self.assertEqual([row["text"] for row in self.api.request(BASE+"/threads/"+a)["messages"] if row["role"]=="user"],[expected])
            self.assertEqual(self.api.request(BASE+"/threads/"+b)["messages"],[])
            self.assertEqual(self.api.request(path)["ready"],2)
        model.assert_not_called()


if __name__=="__main__":
    main(module=__name__, defaultTest="SeparateTextPaste", verbosity=2)
