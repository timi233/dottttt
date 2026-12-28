"""Explicit local clipboard handoff of only current validated transient evidence.

Real WebKit DOM/HTTP/SQLite with a controlled clipboard boundary, never the
user's OS clipboard. Clipboard callbacks are observed without reading it back.
"""
import json
from unittest import TestCase, main

from evidence.browser.check_relation_followup_webkit import RelationFollowupWebKit as Harness, OPEN, ENTITY, SEND, RESULT, STATUS, PANE, CLOSE
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display

COPY="document.querySelector('[data-followup-copy]')"
COPY_STATUS="document.querySelector('[data-followup-copy-status]')"
REFS=PANE+".querySelector('details')"


class FollowupCopyWebKit(TestCase):
    setUp=Harness.setUp
    setup=Harness.setup
    choose=Harness.choose
    poll=Harness.poll
    observe=Harness.observe
    pick=Harness.pick
    held=Harness.held
    assert_single_batch=Harness.assert_single_batch

    def ready(self):
        a,b,items,task,path,old,model=self.setup()
        self.b.act("window.clipWrites=[];window.clipReads=0;window.clipMode='success';window.finishClipboard=null;Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText(text){clipWrites.push(text);if(clipMode==='reject')return Promise.reject(Error('controlled clipboard refusal'));if(clipMode==='hold')return new Promise(resolve=>window.finishClipboard=resolve);return Promise.resolve()},readText(){clipReads++;throw Error('must not read clipboard')}}});"+
                   OPEN+".click();"+ENTITY+".value='Port.22';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
        self.b.expect("!"+RESULT+".hidden&&"+RESULT+".textContent.includes('甲-09')","fresh real followup not complete")
        return a,b,items,task,path,old,model

    def test_explicit_copy_uses_only_current_visible_verified_report_and_sources(self):
        a,b,items,task,path,old,model=self.ready()
        with self.observe() as traffic:
            self.b.expect(COPY+"&&!"+COPY+".hidden&&!"+COPY+".disabled&&window.clipWrites.length===0",
                          "verified temporary followup lacks explicit copy handoff or copied automatically")
            self.b.act("window.expectedCopy=["+RESULT+".textContent,'',"+REFS+".querySelector('summary').textContent,..."+
                       "Array.from("+REFS+".lastElementChild.children).filter((_,i)=>i%2===0).map(node=>node.textContent+'\\n'+node.nextElementSibling.textContent)].join('\\n');"+COPY+".focus()")
            keypress(self.b,0xff0d)
            self.b.expect("window.clipWrites.length===1&&window.clipWrites[0]===window.expectedCopy&&window.clipReads===0&&"+
                          REFS+".open&&"+COPY_STATUS+".textContent.includes('已复制本次临时核对')&&"+
                          COPY_STATUS+".textContent.includes('未保存到会话')&&!window.clipWrites[0].includes('SHA-256')",
                          "copy was not exactly the visible report and revealed physical source context")
            self.b.act("clipMode='reject';"+COPY+".focus()");keypress(self.b,0xff0d)
            self.b.expect("window.clipWrites.length===2&&window.clipReads===0&&"+COPY_STATUS+".textContent.includes('未能访问剪贴板')&&"+
                          "!"+COPY_STATUS+".textContent.includes('已复制')&&"+REFS+".open",
                          "clipboard refusal falsely claimed success or hid manual copy content")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        self.assertEqual(self.api.request(path)["result"],old["result"])
        self.assert_single_batch(a,b,task,items);model.assert_not_called()

    def test_inflight_platform_copy_does_not_automatically_retry_or_cross_new_panel(self):
        a,b,items,task,path,old,model=self.ready()
        with self.observe() as traffic:
            self.b.act("clipMode='hold';window.oldCopy="+COPY+".onclick;"+COPY+".click()")
            self.b.expect("window.clipWrites.length===1&&"+COPY+".disabled&&"+COPY_STATUS+".textContent.includes('正在复制')",
                          "explicit first clipboard write was not held exactly once")
            self.b.act(ENTITY+".value='Port-77';"+ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));window.oldCopy()")
            self.b.expect(COPY+".hidden&&"+COPY+".disabled&&window.clipWrites.length===1",
                          "changed query retained old verified copy action")
            self.b.act(CLOSE+".click();"+OPEN+".click();"+ENTITY+".value='Port.22';"+
                       ENTITY+".dispatchEvent(new Event('input',{bubbles:true}));"+SEND+".click()")
            self.b.expect("!"+RESULT+".hidden&&!"+COPY+".hidden&&"+COPY+".disabled&&"+
                          COPY_STATUS+".textContent.includes('上一次复制尚未确认')&&window.clipWrites.length===1",
                          "new valid panel attempted overlapping platform write")
            self.b.act("clipMode='success';window.finishClipboard()")
            self.b.expect("!"+COPY+".disabled&&window.clipWrites.length===1&&"+
                          "!"+COPY_STATUS+".textContent.includes('已复制')",
                          "late old clipboard completion claimed new panel copied or retried")
            self.b.act("window.oldCopy();"+COPY+".click()")
            self.b.expect("window.clipWrites.length===2&&window.clipReads===0&&"+COPY_STATUS+".textContent.includes('已复制')",
                          "new explicit verified copy did not recover or old closure wrote")
            self.choose(b);self.choose(a)
            self.b.act("window.oldCopy()")
            self.b.expect("!"+PANE+"&&window.clipWrites.length===2",
                          "retired cross-conversation copy callback retained private transient output")
            calls=[p for m,p,_ in traffic if m=="POST"]
            self.assertEqual(len(calls),1);self.assertTrue(calls[0].endswith('/relation-followup'))
        self.assertEqual(self.api.request(path)["result"],old["result"])
        self.assert_single_batch(a,b,task,items);model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(module=__name__,defaultTest="FollowupCopyWebKit",verbosity=2)
