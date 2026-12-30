"""A pasted conditional preference must survive ordinary creation, revision and restart."""
from contextlib import ExitStack
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
import unittest
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import AssistantAPI as Client, BASE
from assistant_store import memory_match
from evidence.browser import check_memory_edit_correction_webkit as edit
from evidence.mobile.run_webkit_relay_draft import bind
from test_task_alerts import running_httpd


class CreateLines(unittest.TestCase):
    setUp = edit.EditCorrection.setUp
    open = edit.EditCorrection.open

    def test_paste_create_revise_reopen_delete_only_selected_preference(self):
        b = self.b
        old = "工作日：只收摘要\n\n周末：保留原文"
        revised = old.replace("保留原文", "仅在点开时显示原文")
        route = BASE + "/memory"
        other = self.api.request(route, {"text": "会议纪要：保留决定"})
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/assistant")
        b.expect("state.ready && state.memory.length===1", "ordinary memory scope not ready")
        self.open()

        gtk, gdk = CDLL("libgtk-3.so.0"), CDLL("libgdk-3.so.0")
        atom = bind(gdk, "gdk_atom_intern_static_string", c_void_p, c_char_p)(b"CLIPBOARD")
        clip = bind(gtk, "gtk_clipboard_get", c_void_p, c_void_p)(atom)
        put = bind(gtk, "gtk_clipboard_set_text", None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                     None, c_void_p, c_char_p)
        writes = []
        handle = AssistantAPI.handle

        def observe(api, method, path, payload=None):
            if method == "POST":
                writes.append((path, payload))
            return handle(api, method, path, payload)

        with patch.object(AssistantAPI, "handle", observe):
            b.act("window.box=$('memText');box.focus();window.edits=0;box.oninput=()=>++edits")
            b.expect("document.activeElement===box", "new memory editor focused")
            put(clip, old.encode(), -1)
            paste(b.view, b"Paste")
            b.expect("edits===1", "native clipboard edit delivered")
            self.assertEqual(writes, [])
            # Inspect the durable record rather than assuming the browser preserves native paste.
            b.act("$('memForm').querySelector('button[type=submit]').click()")
            b.expect("$('notice').textContent.includes('记忆已保存')", "explicit save lacked receipt")
            rows = self.api.request(BASE)["memory"]
            self.assertEqual(len(rows), 2)
            target = next(row for row in rows if row["id"] != other["id"])
            self.assertEqual(target["text"], old, "new memory silently flattened separate conditions")
            self.assertEqual([(p,d['text']) for p,d in writes], [(route+'/once', old)])

            sel = "document.querySelector('#memory li[data-memory-id=\""+target["id"]+"\"]')"
            b.act(sel+".querySelector('button').click();window.entry=document.activeElement")
            b.expect("entry.tagName==='TEXTAREA' && entry.value==="+json.dumps(old), "exact note not editable")
            b.act("entry.value="+json.dumps(revised)+";"+sel+".querySelector('[data-memory-save]').click()")
            b.expect("$('notice').textContent.includes('记忆已更新')", "revision lacked receipt")
            epoch1 = self.srv.assistant._memory_create_epoch
            self.assertEqual(writes[1:], [(route, {"id":target["id"], "text":revised,
                             "if_match":memory_match(target["id"], old), "epoch":epoch1})])
            self.first.close()
            second = self.enterContext(ExitStack())
            reopened = second.enter_context(running_httpd(self.db))
            b.navigate(f"http://127.0.0.1:{reopened.server_port}/assistant")
            b.expect("state.ready && state.memory.length===2", "two durable records after restart")
            self.open()
            b.expect(sel+".querySelector('p').textContent==="+json.dumps(revised),
                     "explicitly revised conditions did not survive restart")
            # Accept only the displayed confirmation for this exact active record.
            b.act("window.confirm=q=>q.endsWith("+json.dumps("\n\n"+revised)+");"+
                  sel+".querySelector('.danger').click()")
            b.expect("$('notice').textContent.includes('记忆已删除') && !"+sel, "delete receipt not applied")
            self.assertEqual(writes[2:], [(route, {"id":target["id"], "delete":True,
                "if_match":memory_match(target["id"], revised), "epoch":reopened.assistant._memory_create_epoch})])
            second.close()
            final = self.enterContext(running_httpd(self.db))
            self.assertEqual(Client(final.server_port).request(BASE)["memory"], [other])


if __name__ == "__main__":
    unittest.main()
