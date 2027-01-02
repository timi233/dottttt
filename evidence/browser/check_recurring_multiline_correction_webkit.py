"""A real multiline paste cannot silently activate a flattened recurring rule."""
from ctypes import CDLL, c_void_p, c_char_p, c_int
import json
import unittest

from assistant_desktop import BASE
from evidence.browser import check_recurring_workspace_webkit as fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind


class RecurringMultilineCorrection(unittest.TestCase):
    setUp = fixture.RecurringWorkspaceWebKit.setUp
    traffic = fixture.RecurringWorkspaceWebKit.traffic

    def test_invisible_input_does_not_enable_an_empty_recurring_notification(self):
        b = self.b
        raw = "\u3164 \ufe0f"
        corrected = "下班前联系同事 ✈️"
        with self.traffic() as (posts, _):
            b.act("$('rcTime').value='17:30';$('rcZone').value='UTC';$('rcRepeat').value='4';"
                  "$('prompt').value='独立未发消息';")
            def edit(text):
                b.act("$('rcText').focus();$('rcText').value=" + json.dumps(text) +
                      ";$('rcText').dispatchEvent(new Event('input',{bubbles:true}))")
            edit(raw)
            b.act("$('rcCreate').click()")
            b.expect("$('rcText').getAttribute('aria-invalid')==='true'||!!$('rcRules').querySelector('[data-rc-id]')",
                     "neither a correction cue nor an active rule")
            self.assertEqual(posts, [], 'a blank-looking weekly reminder was sent and enabled')
            self.assertEqual(self.api.request(BASE+'/recurring')['rules'], [])
            b.expect("$('rcText').value===" + json.dumps(raw) +
                     "&&document.activeElement===$('rcText')&&!$('rcTextError').hidden&&"
                     "$('rcTextError').textContent.includes('可见')&&$('rcTime').value==='17:30'&&"
                     "$('rcZone').value==='UTC'&&$('rcRepeat').value==='4'&&"
                     "!sessionStorage.getItem('dottttt.recurring-review.v1')", "cannot correct exact schedule")
            edit(corrected)
            b.expect("!$('rcText').hasAttribute('aria-invalid')&&$('rcTextError').hidden", "stale invalid state")
            self.assertEqual(posts, [])
            b.act("$('rcCreate').click()")
            b.expect("$('rcStatus').textContent.includes('保存并启用')&&$('prompt').value==='独立未发消息'",
                     "corrected rule or separate chat draft lost")
            rule, = self.api.request(BASE+'/recurring')['rules']
            self.assertEqual((rule['text'], rule['weekday'], rule['minute'], rule['zone'], rule['active']),
                             (corrected, 4, '17:30', 'UTC', True))
            self.assertEqual(posts, [200])
            self.assertFalse(self.turns)

    def test_keep_multiline_draft_until_explicit_single_line_correction(self):
        b = self.b
        gtk, gdk = CDLL('libgtk-3.so.0'), CDLL('libgdk-3.so.0')
        atom = bind(gdk, 'gdk_atom_intern_static_string', c_void_p, c_char_p)(b'CLIPBOARD')
        clipboard = bind(gtk, 'gtk_clipboard_get', c_void_p, c_void_p)(atom)
        put = bind(gtk, 'gtk_clipboard_set_text', None, c_void_p, c_char_p, c_int)
        paste = bind(CDLL('libwebkit2gtk-4.1.so.0'), 'webkit_web_view_execute_editing_command',
                     None, c_void_p, c_char_p)
        def enter(value, count):
            b.act("$('rcText').focus();$('rcText').select()")
            put(clipboard, value.encode(), -1); paste(b.view, b'Paste')
            b.expect(f"window.pastes==={count}", "real WebKit paste not observed")

        checklist = '复核周报草稿\n例外：数据未齐时只记录缺项'
        corrected = '复核周报草稿；数据未齐时只记录缺项'
        with self.traffic() as (posts, _):
            b.act("$('prompt').value='不发送的独立草稿';$('rcRepeat').value='4';"
                  "$('rcTime').value='16:35';$('rcZone').value='UTC';window.pastes=0;"
                  "$('rcText').addEventListener('paste',()=>window.pastes++)")
            enter(checklist, 1)
            self.assertEqual(posts, [])
            b.act("$('rcCreate').click()")
            b.expect("!!document.querySelector('#rcRules [data-rc-id]')||$('rcText').getAttribute('aria-invalid')==='true'",
                     "neither a correction cue nor a rule appeared")
            self.assertEqual([r['text'] for r in self.api.request(BASE+'/recurring')['rules']], [],
                             'a silently flattened instruction was enabled')
            self.assertEqual(posts, [])
            b.expect("$('rcText').value===" + json.dumps(checklist) +
                     "&&document.activeElement===$('rcText')&&!$('rcTextError').hidden&&"
                     "$('rcTextError').textContent.includes('单行')&&$('rcRepeat').value==='4'&&"
                     "$('rcTime').value==='16:35'&&$('rcZone').value==='UTC'&&"
                     "!sessionStorage.getItem('dottttt.recurring-review.v1')","original draft not correctable")
            enter(corrected, 2)
            b.expect("$('rcText').getAttribute('aria-invalid')!=='true'","stale correction cue")
            self.assertEqual(posts, [])
            b.act("$('rcCreate').click()")
            b.expect("$('rcStatus').textContent.includes('规则已保存并启用')&&$('rcText').value===''&&"
                     "$('prompt').value==='不发送的独立草稿'","no exact create receipt")
            rule, = self.api.request(BASE+'/recurring')['rules']
            self.assertEqual((rule['text'], rule['weekday'], rule['minute'], rule['zone'], rule['active']),
                             (corrected, 4, '16:35', 'UTC', True))
            self.assertEqual(posts, [200])
            self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display(); unittest.main(verbosity=2)
