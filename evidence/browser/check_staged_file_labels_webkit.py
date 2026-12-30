"""Synthetic pre-send metadata for otherwise indistinguishable staged files."""
from ctypes import CDLL, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.check_mixed_field_composer_webkit import MixedFieldComposer
from evidence.browser.measure_offline_first_turn_webkit import private_display
from test_attachment_typed_field import src
from evidence.mobile.run_webkit_relay_draft import bind
from evidence.browser.check_workbench_result_keyboard_webkit import keypress


class StagedFileLabels(TestCase):
    setUp = Harness.setUp
    choose = Harness.choose
    poll = Harness.poll
    observe = Harness.observe
    pick = MixedFieldComposer.pick

    def test_reorder_exact_draft_then_submit_the_displayed_slot_order_once(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a, b = [self.api.request(BASE+"/threads", {"title":"验收文件"})["id"] for _ in range(2)]
        items = [src("同名.txt", ("批次："+v).encode()) for v in ("甲","乙","丙")]
        self.poll(); self.choose(a)
        with self.observe() as traffic:
            self.b.act("window.reads=0;for(const k of ['text','arrayBuffer','stream','slice']){"
                       "const f=Blob.prototype[k];if(f)Blob.prototype[k]=function(...a){window.reads++;return f.apply(this,a)}};"
                       "$('prompt').value='这三份附件的「批次」是什么？';$('prompt').dispatchEvent(new Event('input'));"
                       "$('prompt').setSelectionRange(6,8);window.moveBtn=(i,key)=>$('chatFiles').children[i].querySelector('[data-step=\"'+key+'\"]')")
            self.pick(items)
            self.b.act("window.orig=chatFileDraft().files.slice()")
            self.b.expect("!!moveBtn(2,'up')", "cannot move a staged original without reselecting files")
            self.b.act("window.oldMove=moveBtn(2,'up');oldMove.focus()")
            keypress(self.b,0xff0d)
            self.b.expect("chatFileDraft().files[1]===orig[2]&&document.activeElement===moveBtn(1,'up')",
                          "third original not moved one place with keyboard focus")
            self.b.act("oldMove.click();moveBtn(0,'down').click()")
            self.b.expect("chatFileDraft().files.every((f,i)=>f===[orig[2],orig[0],orig[1]][i])&&reads===0"
                          "&&$('prompt').selectionStart===6&&$('prompt').selectionEnd===8","wrong documents moved or read")
            self.choose(b); self.choose(a)
            self.b.expect("chatFileDraft().files.every((f,i)=>f===[orig[2],orig[0],orig[1]][i])"
                          "&&$('prompt').value==='这三份附件的「批次」是什么？'&&reads===0",
                          "returning to the draft lost its new slot order")
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
            self.b.act("$('send').click()")
            self.b.expect("!sending&&document.querySelector('#linkedTaskList .inline-task-result')","no saved batch")
            links = self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"]
            self.assertEqual(len(links), 1)
            task=links[0]["task_id"]
            Harness.assert_single_batch(self,a,b,task,[items[2],items[0],items[1]])
            self.assertEqual([(p,s) for m,p,s in traffic if m=="POST"],
                             [(BASE+"/threads/"+a+"/attachment-batches",201)]+[("/api/tasks/"+task+"/files",200)]*3)
        model.assert_not_called()

    def test_distinguish_and_remove_the_larger_same_name_original_before_sending(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a = self.api.request(BASE+"/threads", {"title": "核对三份文件"})["id"]
        self.poll(); self.choose(a)
        # The first pair round to the same KiB. The third is a valid empty text file.
        items = [src("同名.txt", b"a"*2047), src("同名.txt", b"b"*2048), src("空白.txt", b"")]
        with self.observe() as traffic:
            self.b.act("window.reads=0;for(const k of ['text','arrayBuffer','stream','slice']){"
                       "const f=Blob.prototype[k];if(f)Blob.prototype[k]=function(...a){window.reads++;return f.apply(this,a)}};"
                       "$('prompt').value='我还在写';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.pick(items)
            self.b.expect("$('chatFiles').children.length===3", "three local originals were not staged")
            self.b.act("window.cards=()=>Array.from($('chatFiles').children);window.originals=chatFileDraft().files.slice()")
            self.b.expect("cards().every((el,i)=>el.innerText.includes('附件 '+(i+1)+' · '+[2047,2048,0][i]+' 字节')"
                          "&&el.innerText.includes(['同名.txt','同名.txt','空白.txt'][i]))",
                          "same-name staged files cannot be distinguished by their exact byte counts")
            self.b.expect("cards().every((el,i)=>document.getElementById(el.querySelector('button').getAttribute('aria-describedby'))"
                          "?.textContent==='附件 '+(i+1)+' · '+[2047,2048,0][i]+' 字节')",
                          "the remove control did not describe the corresponding file metadata")
            self.b.act("cards().find(el=>el.innerText.includes('2048 字节')).querySelector('button').click()")
            self.b.expect("cards().length===2&&cards()[0].innerText.includes('附件 1 · 2047 字节')"
                          "&&cards()[1].innerText.includes('附件 2 · 0 字节')"
                          "&&chatFileDraft().files[0]===originals[0]&&chatFileDraft().files[1]===originals[2]"
                          "&&$('prompt').value==='我还在写'&&document.activeElement===$('chatAddFiles')&&window.reads===0",
                          "removing by visible size altered the wrong original, draft, focus, or file contents")
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"], [])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()

    def test_long_identical_names_expose_metadata_and_remove_control_together(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("offline only")))
        a = self.api.request(BASE+"/threads", {"title": "窄屏核对长文件名"})["id"]
        self.poll(); self.choose(a)
        name = "原件_" + "交接核对材料"*34 + ".txt"
        self.assertLessEqual(len(name),255)
        items = [src(name, b"a"*2047), src(name, b"b"*2048)]
        with self.observe() as traffic:
            self.b.act("window.reads=0;for(const k of ['text','arrayBuffer','stream','slice']){"
                       "const f=Blob.prototype[k];if(f)Blob.prototype[k]=function(...a){window.reads++;return f.apply(this,a)}};"
                       "$('prompt').value='保持草稿';$('prompt').dispatchEvent(new Event('input',{bubbles:true}))")
            self.pick(items)
            self.b.expect("$('chatFiles').children.length===2","two actual files were not staged")
            self.b.act("window.longCards=()=>Array.from($('chatFiles').children);window.longOriginals=chatFileDraft().files.slice()")
            gtk=CDLL("libgtk-3.so.0")
            win=bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(self.b.view)
            resize=bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)
            for width in (320,390,1160):
                resize(win,width,740)
                self.b.expect(f"innerWidth==={width}","actual staged-file viewport not reached")
                self.b.expect("document.documentElement.scrollWidth<=innerWidth",
                              "long staged filename caused horizontal overflow")
                self.b.act("longCards()[1].scrollIntoView({block:'start'})")
                self.b.expect("(()=>{const row=longCards()[1],r=row.getBoundingClientRect(),"
                              "m=row.querySelector('small').getBoundingClientRect(),b=row.querySelector('button').getBoundingClientRect();"
                              "return m.top-r.top<24&&b.top-r.top<24&&m.bottom<=innerHeight&&b.bottom<=innerHeight"
                              "&&m.left>=0&&m.right<=innerWidth&&b.left>=0&&b.right<=innerWidth})()",
                              f"{width}px: byte count and corresponding remove control are buried below the long filename")
                self.b.expect("longCards().every((el,i)=>el.innerText.includes("
                              +json.dumps(name)+")&&el.querySelector('small').textContent==='附件 '+(i+1)+' · '+[2047,2048][i]+' 字节')",
                              "exact full long filename and byte metadata were not retained")
            self.b.act("longCards()[1].querySelector('button').focus()")
            keypress(self.b,0xff0d)
            self.b.expect("longCards().length===1&&chatFileDraft().files[0]===longOriginals[0]"
                          "&&$('prompt').value==='保持草稿'&&window.reads===0",
                          "keyboard remove changed wrong original, draft, or read file bytes")
            self.assertEqual(self.api.request(BASE+"/threads/"+a+"/task-links")["tasks"], [])
            self.assertFalse(any(m=="POST" for m,_,_ in traffic))
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(module=__name__, defaultTest="StagedFileLabels", verbosity=2)
