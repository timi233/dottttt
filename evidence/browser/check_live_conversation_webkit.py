"""Same-conversation external delivery in the actual local Web UI; no model or device."""
from threading import Event
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from server import Handler


class LiveConversation(dashboard.DashboardPollWebKit):
    def setup_chats(self):
        a, b = (self.api.request(BASE + "/threads", {"title": "同名对话"})["id"] for _ in range(2))
        self.api.request(BASE + "/threads/" + a, {"text": "已在本机保存 A"})
        self.api.request(BASE + "/threads/" + b, {"text": "已在本机保存 B"})
        self.b.act("window.testPoll()")
        button = f"document.querySelector('#threads [data-thread-id=\"{a}\"]')"
        self.b.expect(button, "thread overview unavailable")
        self.b.act(button + ".click()")
        self.b.expect("document.querySelector('#messages .human p')?.textContent==='已在本机保存 A'", "original history")
        return a, b

    def poll(self):
        self.b.act("window.checked=false;window.testPoll().then(()=>window.checked=true)")
        self.b.expect("window.checked", "overview poll did not settle")

    def test_multiline_draft_selection_survives_same_title_thread_switch(self):
        a, b = self.setup_chats()
        def choose(thread):
            self.b.act(f"document.querySelector('#threads [data-thread-id=\"{thread}\"]').click()")
            self.b.expect(f"active==='{thread}'&&document.activeElement.id==='prompt'&&"
                          "document.querySelector('#messages .human p')", "ordinary selection didn't settle")
        self.b.act("window.ed=document.querySelector('#prompt');window.raw='开头 🐸\\n第二行 中间原词\\n末尾不要改';"
                   "ed.value=raw;ed.dispatchEvent(new Event('input',{bubbles:true}));"
                   "window.i=raw.indexOf('中间原词');ed.setSelectionRange(i,i+4,'backward')")
        self.b.expect("ed.selectionStart===i&&ed.selectionEnd===i+4&&ed.selectionDirection==='backward'",
                      "fixture didn't establish a real backward selection")
        choose(b)
        self.b.act("ed.value='乙的草稿';ed.dispatchEvent(new Event('input',{bubbles:true}));ed.setSelectionRange(1,1)")
        choose(a)
        self.b.expect("ed.value===raw&&ed.selectionStart===i&&ed.selectionEnd===i+4&&ed.selectionDirection==='backward'",
                      "the correct draft returned but its selected phrase moved or collapsed")
        keypress(self.b, 0x78)
        self.b.expect("ed.value===raw.replace('中间原词','x')", "typing didn't replace the original selection")
        choose(b)
        keypress(self.b, 0x79)
        self.b.expect("ed.value==='乙y的草稿'", "sibling draft did not resume at its own caret")
        self.assertEqual(self.turns, [])
        self.assertEqual([m["text"] for m in self.api.request(BASE+"/threads/"+a)["messages"] if m["role"]=="user"],
                         ["已在本机保存 A"])
        self.assertEqual([m["text"] for m in self.api.request(BASE+"/threads/"+b)["messages"] if m["role"]=="user"],
                         ["已在本机保存 B"])

    def test_selected_chat_receives_new_messages_without_losing_current_input(self):
        a, b = self.setup_chats()
        path = BASE + "/threads/" + a
        gets, heads, posts = [], [], []
        original = Handler.reply
        def reply(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                if handler.command == "GET" and handler.path in (path, BASE + "/threads/" + b): gets.append(handler.path)
                if handler.command == "GET" and handler.path.endswith("/history-head"): heads.append(handler.path)
                if handler.command == "POST": posts.append(handler.path)
            return original(handler, status, body, html)
        with patch.object(Handler, "reply", reply):
            self.b.act("const e=document.querySelector('#prompt');e.value='尚未发出的草稿';e.focus();e.setSelectionRange(2,2);"
                       "window.originalBubble=document.querySelector('#messages .human')")
            self.b.expect("document.activeElement.id==='prompt'&&document.querySelector('#prompt').selectionStart===2", "draft and caret")
            self.api.request(path, {"text": "第二个客户端已发来新消息"})
            self.poll()
            self.b.expect("[...document.querySelectorAll('#messages .human p')].map(e=>e.textContent).join('|')"
                          "==='已在本机保存 A|第二个客户端已发来新消息'", "new committed turn missing from open conversation")
            self.b.expect("window.originalBubble.isConnected&&document.activeElement.id==='prompt'&&"
                          "document.querySelector('#prompt').value==='尚未发出的草稿'&&document.querySelector('#prompt').selectionStart===2",
                          "sync replaced existing messages, draft or focus")
            keypress(self.b, 0x78)
            self.b.expect("document.querySelector('#prompt').value==='尚未x发出的草稿'", "typing did not continue at same caret")
            self.poll()
            self.assertEqual(gets, [path], "unchanged or sibling history repeatedly fetched")
            self.assertEqual(heads, [path + "/history-head"] * 2, "head not confined to selected chat")
            self.assertEqual(posts, [], "passive sync wrote data")
            self.assertEqual([x["text"] for x in self.api.request(path)["messages"] if x["role"]=="user"],
                             ["已在本机保存 A", "第二个客户端已发来新消息"])

    def test_foreground_return_preserves_selection_and_scroll_in_long_conversation(self):
        a, _ = self.setup_chats()
        path = BASE + "/threads/" + a
        self.api.request(path, {"text":"合成旧段落。" * 280})
        self.poll()
        self.b.expect("document.querySelector('#messages').scrollHeight>document.querySelector('#messages').clientHeight+120",
                      "test history should scroll")
        self.b.act("const box=document.querySelector('#messages');box.focus();box.scrollTop=8;"
                   "const node=box.querySelector('.human p').firstChild;window.originalTextNode=node;"
                   "const range=document.createRange();range.setStart(node,0);range.setEnd(node,3);"
                   "const s=window.getSelection();s.removeAllRanges();s.addRange(range);window.priorTop=box.scrollTop")
        self.b.expect("window.getSelection().anchorNode===window.originalTextNode&&window.getSelection().toString().length===3",
                      "real text selection")
        self.api.request(path, {"text":"回到前台后追加，不挪动选区"})
        self.b.act("document.dispatchEvent(new Event('visibilitychange'))")
        self.b.expect("document.querySelectorAll('#messages .human p')[2]?.textContent==='回到前台后追加，不挪动选区'&&"
                      "window.getSelection().anchorNode===window.originalTextNode&&window.getSelection().toString().length===3&&"
                      "document.activeElement.id==='messages'&&Math.abs(document.querySelector('#messages').scrollTop-window.priorTop)<=1",
                      "foreground update destroyed the reader's selection or scroll position")

    def test_one_line_scrollback_is_not_follow_latest(self):
        a, _ = self.setup_chats()
        path = BASE + "/threads/" + a
        self.api.request(path, {"text": "已经保存的对话正文。\n" * 55})
        self.poll()
        self.b.act("window.box=document.querySelector('#messages');box.focus();box.scrollTop=box.scrollHeight;"
                   "window.gap=()=>box.scrollHeight-box.clientHeight-box.scrollTop;"
                   "window.getSelection().removeAllRanges();"
                   "window.field=document.querySelector('#prompt');field.value='未发草稿';field.setSelectionRange(2,2)")
        self.b.expect("document.activeElement===box&&gap()<=1&&box.scrollHeight>box.clientHeight*2",
                      "fixture must begin at the bottom of a real overflowing history")
        # Position the actual scrollport a single rendered line above the tail;
        # no selected text, installation hooks or replacement scroll functions.
        self.b.act("window.line=Math.ceil(parseFloat(getComputedStyle(box.querySelector('p')).lineHeight));"
                   "box.scrollTop-=line")
        self.b.expect("gap()>3&&gap()<60&&Math.abs(gap()-line)<=1&&window.getSelection().isCollapsed",
                      "reader must be just above the latest message with no text selection")
        self.b.act("window.before=box.scrollTop;window.previous=box.lastElementChild")
        self.api.request(path, {"text": "另一端追加的新消息。\n" * 50})
        self.poll()
        self.b.expect("box.querySelectorAll('.human').length===3&&previous.isConnected&&"
                      "Math.abs(box.scrollTop-before)<=1&&document.activeElement===box&&"
                      "field.value==='未发草稿'&&field.selectionStart===2",
                      "a new incoming turn pulled the reader away from a one-line scrollback")
        # Explicitly return to the bottom: normal follow-latest must still work.
        self.b.act("box.scrollTop=box.scrollHeight")
        self.b.expect("gap()<=1", "reader did not return to the bottom")
        self.api.request(path, {"text": "又一条已保存的新消息。\n" * 20})
        self.poll()
        self.b.expect("box.querySelectorAll('.human').length===4&&gap()<=1&&document.activeElement===box&&"
                      "field.value==='未发草稿'&&field.selectionStart===2",
                      "after returning to the bottom, new arrivals no longer follow the tail")
        self.assertEqual(self.turns, [])

    def test_late_history_cannot_cross_same_name_thread_or_take_focus(self):
        a, b = self.setup_chats()
        path = BASE + "/threads/" + a
        held, release = Event(), Event()
        self.api.request(path, {"text":"甲新增，仅限甲"})
        original = Handler.reply
        def hold(handler, status, body, html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path==path:
                held.set()
                if not release.wait(15): raise AssertionError("fixture read not released")
            return original(handler, status, body, html)
        with patch.object(Handler, "reply", hold):
            try:
                self.b.act("window.finished=false;window.testPoll().then(()=>window.finished=true)")
                self.held(held)
                self.b.act(f"document.querySelector('#threads [data-thread-id=\"{b}\"]').click()")
                self.b.expect("document.querySelector('#messages .human p')?.textContent==='已在本机保存 B'", "switch to B")
                self.b.act("document.querySelector('#prompt').focus();document.querySelector('#prompt').value='乙的新草稿'")
                release.set()
                self.b.expect("window.finished&&document.activeElement.id==='prompt'&&"
                              "document.querySelector('#prompt').value==='乙的新草稿'&&"
                              "!document.querySelector('#messages').textContent.includes('甲新增')&&"
                              "document.querySelector('#historySyncStatus').textContent===''", "late reply escaped its thread")
            finally:
                release.set()

    def test_wrong_or_incomplete_history_not_displayed_manual_check_can_recover(self):
        a, b = self.setup_chats()
        path=BASE + "/threads/" + a
        saved=self.api.request(path, {"text":"已保存的另一端答复"})["messages"]
        other=self.api.request(BASE + "/threads/" + b)["messages"]
        original=Handler.reply
        for rows in (other, saved[2:], saved[:1]+saved):
            def alter(handler, status, body, html=False):
                if handler.server is self.srv and handler.command=="GET" and handler.path==path:
                    return original(handler,status,{"messages":rows},html)
                return original(handler,status,body,html)
            with patch.object(Handler, "reply", alter):
                self.poll()
                self.b.expect("document.querySelectorAll('#messages .bubble').length===2&&"
                              "document.querySelector('#messages .human p')?.textContent==='已在本机保存 A'",
                              "foreign/short/duplicate history replaced known messages")
        self.b.act("document.querySelector('#checkHistory').focus()")
        keypress(self.b,0xff0d)
        self.b.expect("document.querySelectorAll('#messages .human p')[1]?.textContent==='已保存的另一端答复'&&"
                      "document.activeElement.id==='checkHistory'&&document.querySelector('#historySyncStatus').textContent.includes('2')",
                      "exact read did not recover after malformed results")
        self.assertEqual(self.turns, [])

    def test_mismatched_head_never_fetches_history(self):
        a, b = self.setup_chats()
        path = BASE + "/threads/" + a
        self.api.request(path, {"text": "真实新增消息，只等待合法核对"})
        original = Handler.reply
        reads = []
        for invalid in ({"thread_id": b}, {"epoch": "0" * 32}, {"last_message_id": "unknown"}):
            def alter(handler, status, body, html=False):
                if handler.server is self.srv and handler.command == "GET":
                    if handler.path == path + "/history-head":
                        return original(handler, status, {**body, **invalid}, html)
                    if handler.path == path:
                        reads.append(path)
                return original(handler, status, body, html)
            with patch.object(Handler, "reply", alter):
                self.poll()
                self.b.expect("document.querySelectorAll('#messages .human').length===1",
                              "invalid head permitted an unverified replacement")
        self.assertEqual(reads, [])
        self.poll()
        self.b.expect("document.querySelectorAll('#messages .human p')[1]?.textContent==='真实新增消息，只等待合法核对'",
                      "legitimate head could not recover")

    def test_restart_does_not_use_old_observation_to_read_history(self):
        a, _ = self.setup_chats()
        path = BASE + "/threads/" + a
        old=self.srv.assistant
        epoch=self.api.request(BASE)["memory_create_epoch"]
        self.srv.assistant=AssistantAPI(old.store,actions=old.actions,file_watch=old.file_watch)
        self.assertNotEqual(self.api.request(BASE)["memory_create_epoch"],epoch)
        self.api.request(path, {"text":"另一次本机服务的新记录"})
        reads=[]
        original=Handler.reply
        def count(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path==path: reads.append(path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",count):
            self.poll()
            self.assertEqual(reads,[])
            self.b.expect("document.querySelectorAll('#messages .human').length===1","new service history mixed into old view")

    def test_pending_write_is_never_reconciled_by_background_history(self):
        a, _=self.setup_chats()
        path=BASE+"/threads/"+a
        self.b.act("document.querySelector('#prompt').value='本页发送的合成文字';document.querySelector('#send').click()")
        self.held(self.turn_held)
        gets=[]
        original=Handler.reply
        def count(handler,status,body,html=False):
            if handler.server is self.srv and handler.command=="GET" and handler.path==path: gets.append(path)
            return original(handler,status,body,html)
        try:
            self.api.request(path, {"text":"等待回执时另一客户端发来的消息"})
            with patch.object(Handler,"reply",count):
                self.poll()
                self.assertEqual(gets,[])
                self.b.expect("document.querySelector('#send').disabled&&document.querySelector('#messages .human p')?.textContent==='已在本机保存 A'&&"
                              "document.querySelectorAll('#messages .human').length===1",
                              "background poll replaced a pending operation or claimed success")
        finally:
            self.release.set()
        self.b.expect("!document.querySelector('#send').disabled", "real turn receipt not returned")
        self.poll()
        self.b.expect("document.querySelectorAll('#messages .human p')[2]?.textContent==='等待回执时另一客户端发来的消息'",
                      "durable external message missing after own confirmed write")
        self.assertEqual(len(self.turns),1)


if __name__ == "__main__":
    private_display()
    cases = [name for name in LiveConversation.__dict__ if name.startswith("test_")]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(LiveConversation(n) for n in cases)).wasSuccessful())
