"""A long paste must not silently activate a different daily/weekly rule."""
from ctypes import CDLL, c_void_p, c_char_p, c_int
import json
import unittest

from assistant_desktop import BASE
from evidence.browser import check_recurring_workspace_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class ExactRecurringText(unittest.TestCase):
    setUp = fixture.RecurringWorkspaceWebKit.setUp
    traffic = fixture.RecurringWorkspaceWebKit.traffic

    def test_pasted_exception_is_kept_until_owner_corrects_and_enables_exact_rule(self):
        # A common prefix is allowed on its own but is not what was pasted.
        prefix = '每周核对' + '甲' * 150 + '并发周报草稿'
        self.assertEqual(len(prefix),160)
        over = prefix + '；若未复核则仅存草稿。'
        exact = '每周核对' + '甲' * 148 + '𠮷：暂不外发周报'
        self.assertEqual(len(exact),160)
        b = self.b
        gtk,gdk=CDLL('libgtk-3.so.0'),CDLL('libgdk-3.so.0')
        atom=bind(gdk,'gdk_atom_intern_static_string',c_void_p,c_char_p)(b'CLIPBOARD')
        clip=bind(gtk,'gtk_clipboard_get',c_void_p,c_void_p)(atom)
        put=bind(gtk,'gtk_clipboard_set_text',None,c_void_p,c_char_p,c_int)
        paste=bind(CDLL('libwebkit2gtk-4.1.so.0'),'webkit_web_view_execute_editing_command',
                   None,c_void_p,c_char_p)
        def enter(value):
            b.act("$('rcText').focus();$('rcText').select()")
            put(clip,value.encode(),-1);paste(b.view,b'Paste')
            b.spin(.08)
        with self.traffic() as (posts,_):
            b.act("$('prompt').value='另一个未发草稿';$('rcRepeat').value='2';"
                  "$('rcTime').value='18:42';$('rcZone').value='UTC';window._pasteCount=0;"
                  "$('rcText').addEventListener('paste',()=>window._pasteCount++);")
            enter(over)
            b.expect("window._pasteCount===1","no native paste event")
            b.act("$('rcCreate').click()")
            b.expect("!!document.querySelector('#rcRules [data-rc-id]') || $('rcText').getAttribute('aria-invalid')==='true'",
                     "neither a visible rejected draft nor an active rule")
            rules=self.api.request(BASE+'/recurring')['rules']
            self.assertEqual([(r['text'],r['active']) for r in rules],[],
                             'an incomplete pasted instruction was actually activated')
            self.assertEqual(posts,[])
            b.expect("$('rcText').value==="+json.dumps(over)+"&&document.activeElement===$('rcText')&&"
                     "$('rcText').getAttribute('aria-describedby').split(' ').some(k=>$(k)?.textContent.includes('160'))&&"
                     "$('rcRepeat').value==='2'&&$('rcTime').value==='18:42'&&$('rcZone').value==='UTC'&&"
                     "!sessionStorage.getItem('dottttt.recurring-review.v1')","wrong correction state")
            enter(exact)
            b.expect("window._pasteCount===2&&$('rcText').value==="+json.dumps(exact)+"&&"
                     "$('rcText').getAttribute('aria-invalid')!=='true'","corrected draft not retained")
            self.assertEqual(posts,[])
            b.act("$('rcCreate').click()")
            b.expect("$('rcStatus').textContent.includes('规则已保存并启用')&&$('rcText').value===''&&"
                     "$('prompt').value==='另一个未发草稿'","corrected rule not acknowledged")
            rules=self.api.request(BASE+'/recurring')['rules']
            self.assertEqual([(r['text'],r['weekday'],r['minute'],r['zone'],r['active']) for r in rules],
                             [(exact,2,'18:42','UTC',True)])
            self.assertEqual(posts,[200])


if __name__=='__main__':
    private_display();unittest.main(verbosity=2)
