"""Measure mixed-direction line endings in the real local transcript, without sending."""
import json
from unittest import TestCase, main

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Fixture
from evidence.browser.measure_offline_first_turn_webkit import private_display


class ParagraphDirection(TestCase):
    setUp = Fixture.setUp
    observe = Fixture.observe
    poll = Fixture.poll

    def test_each_line_uses_its_own_reading_order_without_changing_text_or_draft(self):
        store, b = self.srv.assistant.store, self.b
        tid = self.api.request(BASE + '/threads', {'title': '双语校稿'})['id']
        source = ['核对原文!\nمرحبا!', 'مرحبا!\nReview!']
        for role, value in zip(('user', 'assistant'), source):
            store.append(tid, role, value)
        self.poll()
        b.act(f"document.querySelector('[data-thread-id=\"{tid}\"]').click()")
        b.expect(f"active==='{tid}'&&$('messages').querySelectorAll('.bubble p').length===2"
                 "&&document.activeElement===$('prompt')", 'initial chat did not settle')
        b.act("window.ed=$('prompt');ed.value='保持草稿';ed.dispatchEvent(new Event('input'));"
              "ed.setSelectionRange(1,3,'backward')")
        with self.observe() as traffic:
            b.act("window.transcriptGeometry=()=>[...$('messages').querySelectorAll('.bubble p')].map(p=>{"
                  "const raw=p.textContent,n=p.firstChild,center=i=>{const r=document.createRange();"
                  "r.setStart(n,i);r.setEnd(n,i+1);const box=r.getBoundingClientRect();"
                  "return [box.left+box.width/2,box.top,box.width]};let at=0;"
                  "return raw.split('\\n').map(line=>{const a=center(at),z=center(at+line.length-1);"
                  "at+=line.length+1;return a[2]>0&&z[2]>0&&Math.abs(z[1]-a[1])<2?"
                  "Math.sign(z[0]-a[0]):0})})")
            b.expect("typeof transcriptGeometry==='function'&&"
                     "JSON.stringify(transcriptGeometry())==='[[1,-1],[-1,1]]'",
                     'final punctuation belongs on the left of each RTL line, right of each LTR line')
            b.expect("JSON.stringify([...$('messages').querySelectorAll('.bubble p')].map(p=>"
                     "p.textContent))===" + json.dumps(json.dumps(source, ensure_ascii=False, separators=(',', ':'))) +
                     "&&document.activeElement===ed&&ed.value==='保持草稿'&&ed.selectionStart===1"
                     "&&ed.selectionEnd===3&&ed.selectionDirection==='backward'&&[...$('messages')"
                     ".querySelectorAll('.who')].every(e=>getComputedStyle(e).direction==='ltr')",
                     'text, sender label direction, focus or selected draft changed')
            self.assertFalse(traffic)
        self.assertEqual([m['text'] for m in store.history(tid)], source)
        self.assertFalse(self.turns)


if __name__ == '__main__':
    private_display()
    main(defaultTest='ParagraphDirection', verbosity=2)
