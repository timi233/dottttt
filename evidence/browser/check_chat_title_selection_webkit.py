"""Copy an exact piece of the visible conversation title through a background refresh."""
from ctypes import CDLL, c_char_p, c_void_p
from unittest import TestCase, main

from evidence.browser.check_thread_exact_title_webkit import ExactThreadTitle as Fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class TitleSelection(TestCase):
    setUp = Fixture.setUp
    create = Fixture.create
    poll = Fixture.poll
    observe = Fixture.observe

    def test_session_names_keep_their_own_punctuation_order_in_list_and_heading(self):
        rtl, ltr = self.create('مرحبا!'), self.create('Review!')
        self.poll()
        b = self.b
        b.act("window.nameButton=id=>document.querySelector('#threads [data-thread-id=\"'+id+'\"]');"
              "window.nameOrder=e=>{const n=e.firstChild,r=document.createRange(),x=i=>{"
              "r.setStart(n,i);r.setEnd(n,i+1);const g=r.getBoundingClientRect();return g.left+g.width/2};"
              "return Math.sign(x(n.length-1)-x(0))}")
        for tid, title, direction in ((rtl, 'مرحبا!', -1), (ltr, 'Review!', 1)):
            b.act(f"nameButton('{tid}').click()")
            b.expect(f"active==='{tid}'&&document.activeElement===$('prompt')", 'selected conversation not ready')
            b.expect(f"nameButton('{tid}').textContent==='{title}'&&$('chatTitle').textContent==='{title}'&&"
                     f"nameOrder(nameButton('{tid}'))==={direction}&&nameOrder($('chatTitle'))==={direction}",
                     'the final punctuation sits on the wrong side of the session name')
            b.expect(f"getComputedStyle(nameButton('{tid}').nextElementSibling).direction==='ltr'&&"
                     "getComputedStyle($('modeInfo')).direction==='ltr'", 'direction leaked into local UI labels')
        self.assertFalse(self.turns)

    def test_passive_overview_keeps_title_range_for_copy_but_never_moves_it_between_threads(self):
        title = '春季项目 · 𠮷部门联席 · 甲版'
        a = self.create(title)
        same = self.create(title)
        self.poll()
        b = self.b
        def choose(t):
            b.act(f"document.querySelector('#threads [data-thread-id=\"{t}\"]').click()")
            b.expect(f"active==='{t}'&&$('prompt')===document.activeElement", 'chosen conversation not open')
        choose(a)
        b.act("$('prompt').value='尚未发送的意见';$('prompt').setSelectionRange(1,4,'backward');"
              "window.titleRange=()=>{const el=$('chatTitle').firstChild, pos=el.data.indexOf('𠮷部门联席');"
              "getSelection().setBaseAndExtent(el,pos+6,el,pos)};titleRange()")
        b.expect("getSelection().toString()==='𠮷部门联席'", 'exact title suffix not selected before refresh')
        self.create('另一个新建会话')  # The catalogue really changes, independently of this page.
        calls = []
        with self.observe(calls):
            self.poll()
            b.expect("getSelection().toString()==='𠮷部门联席'&&getSelection().anchorOffset>getSelection().focusOffset",
                     'an unrelated catalogue refresh erased the selected conversation name')
            edit = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_execute_editing_command",
                        None, c_void_p, c_char_p)
            edit(b.view,b"Copy")
            b.act("$('threadFilter').focus()")
            edit(b.view,b"Paste")
            b.expect("$('threadFilter').value==='𠮷部门联席'&&document.querySelectorAll('#threads button').length===2",
                     'real copy/paste did not find both same-name conversations by their literal suffix')
            b.expect(f"active==='{a}'&&$('prompt').value==='尚未发送的意见'&&$('prompt').selectionStart===1&&"
                     "$('prompt').selectionEnd===4&&$('prompt').selectionDirection==='backward'",
                     'copying or filtering altered the destination or pending draft')
            self.assertFalse([c for c in calls if c[0]=='POST'])
            b.act("titleRange();window.oldTitleNode=$('chatTitle').firstChild")
            choose(same)
            b.expect("getSelection().toString()!== '𠮷部门联席'&&!oldTitleNode.isConnected&&$('prompt').value===''",
                     'same display title from another thread kept the previous reading selection or draft')
        self.assertFalse([c for c in calls if c[0]=='POST'])
        self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    main(defaultTest="TitleSelection", verbosity=2)
