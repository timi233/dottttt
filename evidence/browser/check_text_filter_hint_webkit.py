"""Read-only help for the counted equality grammar; do not identify file contents from metadata."""
from unittest import TestCase, main

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer as Picker
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import txt, src


class TextFilterHint(TestCase):
    setUp, observe, choose, poll = Harness.setUp, Harness.observe, Harness.choose, Harness.poll
    pick = Picker.pick

    def test_local_conditional_example_tracks_batch_without_opening_or_modifying_it(self):
        a,b = [self.api.request(BASE+'/threads', {'title':'附件核对'})['id'] for _ in range(2)]
        self.poll(); self.choose(a)
        self.b.act("window.reads=0;for(const [p,ns] of [[Blob.prototype,['arrayBuffer','text','stream','slice','bytes']],"
                   "[FileReader.prototype,['readAsText','readAsArrayBuffer','readAsDataURL','readAsBinaryString']]])"
                   "for(const n of ns){if(p[n]){const old=p[n];p[n]=function(...a){reads++;return old.apply(this,a)}}}"
                   "$('prompt').value='原草稿：请勿覆盖';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
        with self.observe() as traffic:
            self.pick((txt('验收状态：通过',name='交接.txt'),txt('验收状态：未通过',name='交接.txt'),
                       txt('验收状态：待定',name='另一份.txt')))
            for count,word in ((3,'三'),(2,'两')):
                self.b.expect(f"$('chatFiles').children.length==={count}&&"
                              "$('chatFileStatus').textContent.includes('如果原件都是 UTF-8 纯文本')&&"
                              f"$('chatFileStatus').textContent.includes('这{word}份附件中，「验收状态」等于「通过」的是哪些？')&&"
                              "$('prompt').value==='原草稿：请勿覆盖'&&reads===0",
                              'missing clearly conditional, scoped exact-filter example on unchanged original draft')
                if count==3:self.b.act("document.querySelector('#chatFiles li:last-child button').click()")
            # File type is deliberately unknown: misleading extension must not be reported as verified content.
            self.pick((src('同后缀.txt',bytes([255,0,1,2])),))
            self.b.expect("$('chatFileStatus').textContent.includes('如果原件都是 UTF-8 纯文本')&&"
                          "$('chatFileStatus').textContent.includes('这三份附件中')&&reads===0",
                          'filename treated as verified text or sniffed')
            self.pick((src('混合.docx',b'PK'),))
            self.b.expect("!$('chatFileStatus').textContent.includes('等于「通过」')","mixed batch given pure-text hint")
            self.choose(b)
            self.b.expect("!$('prompt').value&&!$('chatFileStatus').textContent.includes('等于「通过」')","leaked to sibling")
            self.choose(a)
            self.b.expect("$('prompt').value==='原草稿：请勿覆盖'&&$('chatFiles').children.length===4&&reads===0","lost local context")
            self.assertFalse(any(m=='POST' for m,_,_ in traffic),traffic)
            for thread in (a,b):
                self.assertEqual(self.api.request(BASE+'/threads/'+thread+'/task-links')['tasks'],[])


if __name__=='__main__':
    private_display()
    main(module=__name__,defaultTest='TextFilterHint',verbosity=2)
