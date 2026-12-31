"""A pasted lookup key must never select a real but different prefix row."""
from ctypes import CDLL, c_char_p, c_int, c_void_p
import json
from unittest import TestCase, main
from unittest.mock import patch

from assistant_desktop import BASE
from evidence.browser.check_manual_relation_entry_webkit import ManualRelationEntry as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_attachment_typed_field import txt, src, book_xml, cols
from test_word_table_offline_field import stock_table


class ExactManualKeys(TestCase):
    setUp, observe, choose, poll, pick = Harness.setUp, Harness.observe, Harness.choose, Harness.poll, Harness.pick

    def test_overlong_and_multiline_pastes_never_choose_a_different_row(self):
        private_display()
        model = self.enterContext(patch('server.ask_model', side_effect=AssertionError('offline')))
        owner, other = [self.api.request(BASE+'/threads', {'title':'交接核单'})['id'] for _ in range(2)]
        head = 'L' * 63
        decoy, right = head+'A', head+'B'
        headers = ('货位编码','复核签')
        def rows(value):
            return (headers,(decoy,'旧区'),(right,value))
        originals = (txt('\r\n'.join('\t'.join(r) for r in rows('青签')),name='转运.txt'),
                     src('登记.docx',stock_table(rows('橙签'))),
                     book_xml(''.join(cols(i,*r) for i,r in zip((1,4,7),rows('灰签')))))
        self.poll();self.choose(owner);self.pick(originals)
        b=self.b
        gtk,gdk=CDLL('libgtk-3.so.0'),CDLL('libgdk-3.so.0')
        clip=bind(gtk,'gtk_clipboard_get',c_void_p,c_void_p)(
            bind(gdk,'gdk_atom_intern_static_string',c_void_p,c_char_p)(b'CLIPBOARD'))
        put=bind(gtk,'gtk_clipboard_set_text',None,c_void_p,c_char_p,c_int)
        paste=bind(CDLL('libwebkit2gtk-4.1.so.0'),'webkit_web_view_execute_editing_command',None,c_void_p,c_char_p)
        with self.observe() as traffic:
            b.act("window.reads=0;const old=File.prototype.arrayBuffer;File.prototype.arrayBuffer=function(){reads++;return old.apply(this,arguments)};"
                  "$('chatRelationPlanOpen').click();$('chatRelationPlanCompareMode').click();"
                  "window.fs=relationFieldIds.map($);window.pasteCount=0;for(const e of fs)e.addEventListener('paste',()=>pasteCount++);"
                  "window.fill=(i,x)=>{fs[i].value=x;fs[i].dispatchEvent(new Event('input',{bubbles:true}))};"
                  "window.adopt=$('chatRelationPlanAdopt');window.preview=$('chatRelationPlanQuestion');"
                  "fill(0,'货位编码');fill(1,'临时值');fill(2,'复核签');")
            counter=0
            def paste_field(i,value):
                nonlocal counter
                b.act(f"fs[{i}].focus();fs[{i}].select()")
                put(clip,value.encode(),-1);paste(b.view,b'Paste');counter+=1
                b.expect(f"pasteCount==={counter}",'real paste missing')
            # The 64-character prefix is itself a valid, different stock location in every original.
            for i,bad,clue in ((1,decoy+'X','64'), (0,'货位\n编码','换行'), (2,'复核\n签','换行')):
                paste_field(i,bad)
                b.act("adopt.click()")
                b.expect(f"!$('chatRelationPlanPane').hidden&&fs[{i}].value==="+json.dumps(bad)+
                         f"&&fs[{i}].getAttribute('aria-invalid')==='true'&&$(fs[{i}].id+'Hint').textContent.includes("+
                         json.dumps(clue)+")&&adopt.disabled&&!preview.textContent&&!$('prompt').value&&reads===0",
                         'incorrectly offered or adopted the real prefix/collapsed key instead of the pasted key')
                paste_field(i,('货位编码',right,'复核签')[i])
            query=f'逐份比较这3份附件中「货位编码」为「{right}」的「复核签」原文字面及原始类型'
            b.expect("!adopt.disabled&&preview.textContent==="+json.dumps(query),'corrected exact preview unavailable')
            b.act("adopt.click()")
            b.expect("$('prompt').value==="+json.dumps(query)+"&&reads===0",'adoption read or changed originals')
            self.assertEqual([p for m,p,_ in traffic if m=='POST'],[])
            b.act("$('send').click()")
            b.expect("!sending&&document.querySelector('.inline-task-result')",'actual result missing')
            link,=self.api.request(BASE+'/threads/'+owner+'/task-links')['tasks']
            path='/api/tasks/'+link['task_id'];detail=self.api.request(path)
            self.assertEqual(detail['instruction'],query)
            report=detail['result']['text']
            for witness in ('青签','橙签','灰签','TXT 第 3 行','实体 A7 / 值 B7'):
                self.assertIn(witness,report)
            self.assertNotIn('旧区',report)
            self.assertEqual([(p,s) for m,p,s in traffic if m=='POST'],
                             [(BASE+'/threads/'+owner+'/attachment-batches',201)]+[(path+'/files',200)]*3)
            self.assertEqual(self.api.request(BASE+'/threads/'+other+'/task-links')['tasks'],[])
        b.navigate(f'http://127.0.0.1:{self.srv.server_port}/assistant')
        b.expect("document.querySelector('.inline-task-result')?.textContent==="+json.dumps(report),
                 'reopening did not preserve the exact completed report')
        model.assert_not_called()


if __name__=='__main__':
    private_display()
    main(defaultTest='ExactManualKeys',verbosity=2)
