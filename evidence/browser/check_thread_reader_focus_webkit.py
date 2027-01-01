"""A passive catalogue refresh must respect the reader as well as the keyboard target."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main

from evidence.browser.check_thread_exact_title_webkit import ExactThreadTitle as Fixture
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class ThreadReaderFocus(TestCase):
    setUp = Fixture.setUp
    create = Fixture.create
    poll = Fixture.poll
    observe = Fixture.observe

    def test_scrolled_away_from_keyboard_target_survives_unrelated_overview(self):
        gtk = CDLL("libgtk-3.so.0")
        win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(self.b.view)
        bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)(win, 1160, 800)
        b = self.b
        b.expect("innerWidth>1050", "desktop layout not reached")
        entries = [self.create(f"项目记录 {i:02d}") for i in range(32)]
        current = self.create("正在写的会话")
        self.poll()
        b.act(f"document.querySelector('[data-thread-id=\"{current}\"]').click()")
        b.expect(f"active==='{current}'&&$('prompt')===document.activeElement", "editor not open")
        b.act("$('prompt').value='未发送的意见';const q=$('threadFilter');q.focus();q.value='项目记录';"
              "q.dispatchEvent(new Event('input',{bubbles:true}))")
        keypress(b,0xff54)  # Focus the first match; do not activate it.
        b.act("window.list=$('threads');window.target=document.activeElement;window.next=target.parentElement.nextElementSibling.querySelector('button');"
              "list.scrollTop=list.scrollHeight")
        b.expect(f"target.dataset.threadId==='{entries[-1]}'&&list.scrollTop>list.clientHeight&&"
                 "target.getBoundingClientRect().bottom<list.getBoundingClientRect().top",
                 "fixture did not move to older matches while retaining the keyboard target")
        b.act("window.place=list.scrollTop")
        self.create("不匹配的新增会话")  # Overview changed, visible result order did not.
        calls=[]
        with self.observe(calls):
            self.poll()
            b.expect("list.scrollTop===place&&document.activeElement===target",
                     "background catalogue refresh scrolled back to an offscreen focused row")
            b.expect(f"state.threads.length===34&&list.children.length===32&&active==='{current}'&&"
                     "$('prompt').value==='未发送的意见'", "scope, results, or pending draft changed")
            keypress(b,0xff54)
            b.expect("document.activeElement===next&&next.getBoundingClientRect().bottom<=list.getBoundingClientRect().bottom+1&&"
                     "next.getBoundingClientRect().top>=list.getBoundingClientRect().top-1",
                     "intentional keyboard navigation no longer reveals the exact next row")
        self.assertFalse([c for c in calls if c[0]=='POST'])
        # Conversely the now-visible keyboard target should stay visible if
        # several newer matches arrive above it.
        for i in range(18):
            self.create(f"项目记录 新到 {i:02d}")
        with self.observe(calls):
            self.poll()
            b.expect("list.children.length===50&&document.activeElement===next&&"
                     "next.getBoundingClientRect().top>=list.getBoundingClientRect().top-1&&"
                     "next.getBoundingClientRect().bottom<=list.getBoundingClientRect().bottom+1",
                     "refresh hid a previously visible keyboard target")
        self.assertFalse([c for c in calls if c[0]=='POST'])
        self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    main(defaultTest="ThreadReaderFocus",verbosity=2)
