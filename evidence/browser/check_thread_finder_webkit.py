"""Title and identifier discovery with actual ordinary WebKit, HTTP and SQLite, synthetic only."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestSuite, TextTestRunner
from unittest.mock import patch

from assistant_api import AssistantAPI
from assistant_desktop import BASE
from evidence.browser import test_dashboard_poll_receipt_webkit as dashboard
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Handler


class ThreadFinderWebKit(dashboard.DashboardPollWebKit):
    def create(self, title, text=None):
        row = self.api.request(BASE + "/threads", {"title": title})
        if text:
            self.api.request(BASE + "/threads/" + row["id"], {"text": text})
        return row["id"]

    def seed(self, fillers=4):
        a = self.create("ＡＵＤＩＴ 旧项目 Q4", "甲项目的已保存原文")
        b = self.create("ＡＵＤＩＴ 旧项目 Q4", "乙项目的已保存原文")
        for i in range(fillers):
            self.create(f"其他会话 {i:02d}")
        current = self.create("正在编辑的会话", "body-only secret text")
        self.poll()
        self.b.expect(f"state.threads.length==={fillers+3}", "real thread overview not loaded")
        self.b.act(f"document.querySelector('#threads [data-thread-id=\"{current}\"]').click()")
        self.b.expect(f"active==='{current}'&&document.querySelector('#messages .human p')?.textContent==='body-only secret text'&&"
                      "document.activeElement.id==='prompt'", "existing conversation not opened")
        self.b.act("document.querySelector('#prompt').value='仅保留在当前会话的草稿';"
                   "document.querySelector('#prompt').setSelectionRange(3,3);"
                   "document.querySelector('#title').value='另一个未提交的会话标题'")
        return a, b, current

    def poll(self):
        self.b.act("window.finishedPoll=false;window.testPoll().then(()=>window.finishedPoll=true)")
        self.b.expect("window.finishedPoll", "actual overview poll not settled")

    def focus_query(self):
        self.b.act("document.querySelector('#threadFilter').focus()")
        self.b.expect("document.activeElement.id==='threadFilter'", "no keyboard-reachable local title finder")

    def type_query(self, text):
        for ch in text:
            keypress(self.b, ord(ch))

    def visible_ids(self, ids):
        sequence = "|".join(ids)
        self.b.expect("[...document.querySelectorAll('#threads button[data-thread-id]')].map(e=>e.dataset.threadId).join('|')"
                      f"==='{sequence}'", "filtered exact thread IDs or order not correct")

    def no_writes(self, a, b, current):
        for thread, text in ((a, "甲项目的已保存原文"), (b, "乙项目的已保存原文"),
                             (current, "body-only secret text")):
            self.assertEqual([r["text"] for r in self.api.request(BASE+"/threads/"+thread)["messages"]
                              if r["role"]=="user"], [text])
        self.assertEqual(self.turns, [])

    def test_long_history_title_only_keyboard_search_and_explicit_same_name_choice(self):
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(window, 1160, 800)
        self.b.expect("innerWidth>1050", "desktop grid")
        a, b, current = self.seed(48)
        self.b.expect("document.querySelector('#threads').scrollHeight>document.querySelector('#threads').clientHeight*2",
                      "fixture must represent a long archived conversation list")
        original = Handler.reply
        gets, posts = [], []
        def count(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                if handler.command=="POST": posts.append(handler.path)
                if handler.command=="GET" and (handler.path==BASE or handler.path in
                        [BASE+"/threads/"+t for t in (a,b,current)] or "?" in handler.path):
                    gets.append(handler.path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",count):
            self.b.act("document.querySelector('#newForm button').focus()")
            keypress(self.b,0xff09)
            self.b.expect("document.activeElement.id==='threadFilter'", "no keyboard-reachable local title finder")
            self.type_query("q4 audit")
            self.visible_ids([b,a])
            self.b.expect(f"active==='{current}'&&state.threads.length===51&&"
                          "document.querySelector('#prompt').value==='仅保留在当前会话的草稿'&&"
                          "document.querySelector('#threadFilterCount').textContent.includes('当前对话不在筛选结果')",
                          "filter changed active chat, full catalogue, draft or outside-result hint")
            self.b.expect("[...document.querySelectorAll('#threads button')].every(e=>"
                          "e.getAttribute('aria-describedby')&&document.getElementById(e.getAttribute('aria-describedby'))"
                          "?.textContent.includes('编号'))&&"
                          "new Set([...document.querySelectorAll('#threads button')].map(e=>document.getElementById("
                          "e.getAttribute('aria-describedby')).textContent)).size===2", "identical titles not distinguishable")
            keypress(self.b,0xff54)  # Down moves focus, does not open the result.
            self.b.expect(f"document.activeElement.dataset.threadId==='{b}'&&active==='{current}'",
                          "query Down automatically changed selected conversation")
            keypress(self.b,0xff54)
            self.b.expect(f"document.activeElement.dataset.threadId==='{a}'&&active==='{current}'", "second exact result not reachable")
            self.b.expect("!location.href.includes('q4%20audit')&&"
                          "[localStorage,sessionStorage].every(store=>Array.from({length:store.length},"
                          "(_,i)=>store.getItem(store.key(i))).every(v=>!v?.includes('q4 audit')))",
                          "ephemeral search query persisted")
            self.assertEqual(gets, [], "title search did unexpected overview or transcript read")
            self.assertEqual(posts, [], "title search wrote")
            keypress(self.b,0xff0d)
            self.b.expect(f"active==='{a}'&&document.activeElement.id==='prompt'&&"
                          "document.querySelector('#messages .human p')?.textContent==='甲项目的已保存原文'&&"
                          "document.querySelector('#prompt').value===''", "Enter opened wrong same-name thread or copied old draft")
            self.assertEqual(gets, [BASE+"/threads/"+a], "explicit opening read wrong conversation")
            self.assertEqual(posts, [])
            self.focus_query()
            keypress(self.b,0xff1b)
            self.b.expect("document.querySelector('#threadFilter').value===''&&"
                          "document.querySelectorAll('#threads button').length===51&&"
                          "document.activeElement.id==='threadFilter'", "Escape did not restore full list")
            self.b.act(f"document.querySelector('#threads [data-thread-id=\"{current}\"]').click()")
            self.b.expect(f"active==='{current}'&&document.querySelector('#prompt').value==='仅保留在当前会话的草稿'&&"
                          "document.querySelector('#title').value==='另一个未提交的会话标题'", "returning lost independent drafts")
            self.assertEqual(posts, [])
        self.no_writes(a,b,current)

    def test_new_filter_starts_at_first_match_but_poll_keeps_reader_position(self):
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(window, 1160, 800)
        self.b.expect("innerWidth>1050", "desktop scrollable session catalogue")
        a, b, current = self.seed(48)
        self.focus_query()
        self.b.act("window.catalogue=document.querySelector('#threads');"
                   "catalogue.scrollTop=catalogue.scrollHeight")
        self.b.expect("catalogue.scrollTop>catalogue.clientHeight", "old history genuinely scrolled")
        wire=[]
        original=Handler.reply
        def count(handler,status,body,html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                wire.append((handler.command,handler.path))
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",count):
            self.type_query("0")
            self.b.expect("catalogue.querySelectorAll('button').length>=14&&"
                          "catalogue.querySelectorAll('button').length<51&&"
                          "catalogue.scrollHeight>catalogue.clientHeight*2", "many real matches")
            self.b.expect("catalogue.scrollTop===0&&catalogue.firstElementChild.getBoundingClientRect().top"
                          ">=catalogue.getBoundingClientRect().top-1", "new query left first result off screen")
            self.b.act("catalogue.scrollTop=catalogue.scrollHeight;window.readingTop=catalogue.scrollTop")
            self.b.expect("readingTop>catalogue.clientHeight", "reader browsed older matching results")
            self.assertEqual(wire,[])
            self.poll()
            self.b.expect("catalogue.scrollTop===readingTop", "passive catalogue update lost place")
            before=list(wire)
            keypress(self.b,0xff1b)
            self.b.expect("!document.querySelector('#threadFilter').value&&"
                          "catalogue.querySelectorAll('button').length===51&&catalogue.scrollTop===0&&"
                          "document.activeElement.id==='threadFilter'", "clearing kept stale scroll offset")
            self.assertEqual(wire,before)
            self.b.expect(f"active==='{current}'&&document.querySelector('#prompt').value==='仅保留在当前会话的草稿'"
                          "&&document.querySelector('#title').value==='另一个未提交的会话标题'", "draft or scope changed")
        self.no_writes(a,b,current)

    def test_no_match_search_is_title_only_and_keeps_editors(self):
        a,b,current = self.seed()
        self.focus_query()
        self.type_query("body-only")
        self.visible_ids([])
        self.b.expect("document.querySelector('#threads').textContent.includes('没有匹配')&&"
                      "document.querySelector('#threadFilterCount').textContent.includes('0')&&"
                      f"active==='{current}'&&document.querySelector('#prompt').value==='仅保留在当前会话的草稿'",
                      "no match misrepresented title search or active draft")
        keypress(self.b,0xff54)
        self.b.expect("document.activeElement.id==='threadFilter'", "Down on empty result escaped editor")
        self.b.expect("document.querySelector('#threadFilterClear').offsetWidth>0&&"
                      "document.querySelector('#threadFilter').getBoundingClientRect().right<="
                      "document.querySelector('#sessions').getBoundingClientRect().right&&"
                      "document.documentElement.scrollWidth<=innerWidth", "narrow ordinary Web search overflow")
        keypress(self.b,0xff09)
        self.b.expect("document.activeElement.id==='threadFilterClear'", "clear action not keyboard reachable")
        keypress(self.b,0xff0d)
        self.b.expect("document.activeElement.id==='threadFilter'&&document.querySelector('#threadFilter').value===''&&"
                      "document.querySelectorAll('#threads button').length===7", "clear did not restore query focus and rows")
        self.b.act("const field=document.querySelector('#threadFilter');field.value='旧项目';"
                   "field.dispatchEvent(new Event('input',{bubbles:true}));"
                   "field.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',isComposing:true,bubbles:true}))")
        self.visible_ids([b,a])
        self.b.expect(f"document.activeElement.id==='threadFilter'&&active==='{current}'",
                      "Chinese title filter or composing keyboard event changed destination")
        keypress(self.b,0xff54)
        keypress(self.b,0xff52)
        self.b.expect("document.activeElement.id==='threadFilter'&&document.querySelector('#threadFilter').value==='旧项目'",
                      "Up from first result did not return to query")
        self.no_writes(a,b,current)

    def test_exact_visible_short_and_full_id_keyboard_search(self):
        a,b,current=self.seed()
        self.b.expect(f"document.getElementById('thread-detail-{a}').textContent.includes('编号 {a[:8]}')&&"
                      f"document.getElementById('thread-detail-{b}').textContent.includes('编号 {b[:8]}')",
                      "same-name cards must expose their exact short identifiers")
        original = Handler.reply
        gets, posts = [], []
        def count(handler, status, body, html=False):
            if handler.server is self.srv and "WebKit" in handler.headers.get("User-Agent", ""):
                if handler.command=="POST": posts.append(handler.path)
                if handler.command=="GET" and (handler.path==BASE or handler.path in
                        [BASE+"/threads/"+t for t in (a,b,current)] or "?" in handler.path):
                    gets.append(handler.path)
            return original(handler,status,body,html)
        with patch.object(Handler,"reply",count):
            self.focus_query()
            self.type_query(a[:8])
            self.visible_ids([a])
            keypress(self.b,0xff0d)
            self.b.expect(f"document.activeElement.id==='threadFilter'&&active==='{current}'",
                          "Enter in an identifier query guessed a destination")
            keypress(self.b,0xff1b)
            self.type_query(a[:7])
            self.visible_ids([])
            keypress(self.b,0xff1b)
            self.type_query("q4 "+b[:8])
            self.visible_ids([b])
            keypress(self.b,0xff1b)
            self.type_query(a)
            self.visible_ids([a])
            # Exact case-normalization for copied text, independent of the
            # private X11 keyboard mapping used by typing above.
            self.b.act(f"const field=document.querySelector('#threadFilter');field.value='{a.upper()}';"
                       "field.dispatchEvent(new Event('input',{bubbles:true}))")
            self.b.expect(f"document.querySelector('#threadFilter').value==='{a.upper()}'",
                          "copied full identifier was not retained")
            self.visible_ids([a])
            keypress(self.b,0xff54)
            self.b.expect(f"document.activeElement.dataset.threadId==='{a}'&&active==='{current}'&&"
                          "document.querySelector('#prompt').value==='仅保留在当前会话的草稿'&&"
                          "document.querySelector('#title').value==='另一个未提交的会话标题'",
                          "identifier search changed active conversation, keyboard destination or draft")
            self.assertEqual(gets, [], "identifier search read the overview or transcript before selection")
            self.assertEqual(posts, [], "identifier search wrote")
            keypress(self.b,0xff0d)
            self.b.expect(f"active==='{a}'&&document.activeElement.id==='prompt'&&"
                          "document.querySelector('#messages .human p')?.textContent==='甲项目的已保存原文'&&"
                          "document.querySelector('#prompt').value===''", "identifier activation opened wrong conversation")
            self.assertEqual(gets, [BASE+"/threads/"+a], "identifier selection read the wrong conversation")
            self.assertEqual(posts, [])
            self.focus_query()
            keypress(self.b,0xff1b)
            self.b.act(f"document.querySelector('#threads [data-thread-id=\"{current}\"]').click()")
            self.b.expect(f"active==='{current}'&&document.querySelector('#prompt').value==='仅保留在当前会话的草稿'&&"
                          "document.querySelector('#title').value==='另一个未提交的会话标题'",
                          "identifier navigation lost independent drafts")
            self.assertEqual(posts, [])
        self.no_writes(a,b,current)

    def test_refresh_matching_arrival_preserves_exact_result_focus(self):
        a,b,current=self.seed()
        self.focus_query()
        self.type_query("audit")
        self.visible_ids([b,a])
        keypress(self.b,0xff54)
        self.b.act("window.oldKeyboardTarget=document.activeElement")
        c=self.create("其他 AUDIT 任务")
        self.poll()
        self.visible_ids([c,b,a])
        self.b.expect(f"document.activeElement===window.oldKeyboardTarget&&document.activeElement.dataset.threadId==='{b}'&&"
                      f"active==='{current}'&&document.querySelector('#threadFilter').value==='audit'",
                      "matching arrival changed reader's exact selection or query")
        keypress(self.b,0xff0d)
        self.b.expect(f"active==='{b}'&&document.querySelector('#messages .human p')?.textContent==='乙项目的已保存原文'",
                      "Enter after reordering opened another row")
        self.assertEqual(self.api.request(BASE+"/threads/"+c)["messages"],[])
        self.no_writes(a,b,current)

    def test_service_change_does_not_reuse_stale_keyboard_result(self):
        a,b,current=self.seed()
        self.focus_query()
        self.type_query("audit")
        keypress(self.b,0xff54)
        self.b.act("window.oldKeyboardTarget=document.activeElement")
        old=self.srv.assistant
        self.srv.assistant=AssistantAPI(old.store, actions=old.actions, file_watch=old.file_watch)
        self.poll()
        self.visible_ids([b,a])
        self.b.expect("!window.oldKeyboardTarget.isConnected&&document.activeElement.id==='sessions-title'&&"
                      f"active==='{current}'&&document.querySelector('#threadFilter').value==='audit'",
                      "stale keyboard target transferred to new service")
        keypress(self.b,0xff0d)
        self.b.expect(f"active==='{current}'&&document.querySelector('#prompt').value==='仅保留在当前会话的草稿'",
                      "stale activation opened another conversation")
        self.no_writes(a,b,current)


if __name__=="__main__":
    private_display()
    import sys
    cases = sys.argv[1:] or [name for name in ThreadFinderWebKit.__dict__ if name.startswith("test_")]
    raise SystemExit(not TextTestRunner(verbosity=2).run(TestSuite(ThreadFinderWebKit(n) for n in cases)).wasSuccessful())
