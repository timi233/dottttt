"""Before opening a batch, inspect all filename matches with a real keyboard."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_void_p
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser import check_inline_evidence_refresh_webkit as harness
from test_docx_evidence import item
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live
from test_word_check_reuse import wait_complete


class MatchedNames(TestCase):
    def test_distinctive_suffix_of_second_match_without_opening_task(self):
        private_display()
        with ExitStack() as stack:
            base = Path(stack.enter_context(TemporaryDirectory()))
            cert = base/'test.pem'
            subprocess.run(['openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-days', '1', '-subj', '/CN=Local fixture', '-keyout', str(base/'test.key'),
                            '-out', str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, check=True)
            model = stack.enter_context(patch('server.ask_model', side_effect=AssertionError('no inference')))
            port = stack.enter_context(live(base/'fixture.sqlite'))
            api = LocalAPI(port)
            prefix = '审阅资料-' + 'Exhibit' * 8 + '-校订-'
            chosen, other = [prefix + suffix for suffix in ('东区.txt', '西区.txt')]
            ids = []
            for name in (other, chosen):
                task = api.create('整理本季度资料', 3)['batch_id']
                ids.append(task)
                for fn in ('审阅资料-目录.txt', name, '另一本清单.txt'):
                    path = base/fn
                    path.write_text('合成段落', encoding='utf-8')
                    api.upload(task, path)
                self.assertEqual(wait_complete(api, task)['result']['mode'], 'offline')
            baseline = api.tasks()
            browser = Browser(stack, cert)
            browser.navigate(f'http://127.0.0.1:{port}/')
            browser.expect("document.querySelectorAll('#list [data-task-id]').length===2", 'batches not loaded')
            gtk = CDLL('libgtk-3.so.0')
            window = bind(gtk, 'gtk_widget_get_toplevel', c_void_p, c_void_p)(browser.view)
            resize = bind(gtk, 'gtk_window_resize', None, c_void_p, c_int, c_int)
            browser.act("""window.by=id=>document.getElementById(id);
                window.search=q=>{let f=by('taskFind');f.focus();f.value=q;
                  f.dispatchEvent(new Event('input',{bubbles:true}));};
                window.requests=[];const real=window.fetch;window.fetch=(p,...a)=>{
                  requests.push([String(p),a[0]?.method||'GET']);return real(p,...a);};
                by('new').click();by('prompt').value='尚未发送的新任务';
                by('prompt').dispatchEvent(new Event('input',{bubbles:true}));by('prompt').setSelectionRange(1,4);""")
            browser.act("window.targetRow=()=>document.querySelector('[data-task-id='+CSS.escape("
                        +json.dumps(ids[1])+")+']');")
            for width in (320, 1160):
                with self.subTest(width=width):
                    resize(window, width, 660)
                    browser.expect(f'innerWidth==={width}', 'viewport not applied')
                    browser.act("search('审阅资料');window.initialBatch=selected;")
                    browser.expect("targetRow().textContent.includes("+json.dumps(chosen)+")",
                                   'second matching filename unavailable before opening the task')
                    browser.expect("!targetRow().textContent.includes("+json.dumps(other)+")",
                                   'another task’s match appears in this record')
                    browser.act("targetRow().querySelector('button').focus()")
                    keypress(browser, 0xff09)  # Tab: do not open the task.
                    browser.expect("document.activeElement===targetRow().querySelector('summary')",
                                   'cannot reach matching files by keyboard')
                    keypress(browser, 0xff0d)  # Enter on disclosure.
                    browser.expect("targetRow().querySelector('details').open&&selected===initialBatch",
                                   'inspecting matches switched tasks')
                    browser.act("window.visibleMatchRows=()=>Array.from(targetRow().querySelectorAll('details li'));")
                    browser.expect("visibleMatchRows().length===2&&visibleMatchRows()[1].innerText==="+json.dumps(chosen)+
                                   "&&visibleMatchRows()[1].clientWidth>=visibleMatchRows()[1].scrollWidth-1&&"
                                   "visibleMatchRows()[1].getBoundingClientRect().right<=innerWidth&&"
                                   "visibleMatchRows()[1].getBoundingClientRect().left>=0",
                                   'matching suffix clipped, or unmatched names shown')
                    browser.act("""window.suffixFits=()=>{const cell=visibleMatchRows()[1],t=cell.firstChild,
                      rg=document.createRange();rg.setStart(t,t.length-6);rg.setEnd(t,t.length);
                      const rects=Array.from(rg.getClientRects()),box=cell.getBoundingClientRect();
                      return rects.length>0&&rects.every(r=>r.width>0&&r.height>0&&r.left>=box.left-1&&
                        r.right<=box.right+1&&r.top>=box.top-1&&r.bottom<=box.bottom+1);};""")
                    browser.expect("suffixFits()", 'distinguishing suffix not fully rendered inside its row')
                    browser.act("window.summary=targetRow().querySelector('summary');drawTaskList()")
                    browser.expect("targetRow().querySelector('details').open&&document.activeElement===summary",
                                   'passive repaint closed list or moved keyboard focus')
                    browser.act("by('taskFindClear').focus()")
                    keypress(browser, 0xff0d)
                    browser.expect("!by('taskFind').value&&document.activeElement===by('taskFind')&&"
                                   "document.querySelectorAll('#list [data-task-id]').length===2&&"
                                   "!targetRow().querySelector('details')&&selected===initialBatch&&"
                                   "by('prompt').value==='尚未发送的新任务'&&by('prompt').selectionStart===1&&"
                                   "by('prompt').selectionEnd===4", 'clear changed draft, selection or focus')
            browser.expect("requests.every(([p,m])=>p==='/api/tasks'&&m==='GET')",
                           'inspecting already-loaded names read another source or wrote a task')
            self.assertEqual(api.tasks(), baseline)
            model.assert_not_called()



class MatchedNameReceipt(TestCase):
    setUp = harness.InlineEvidenceRefresh.setUp
    observe = harness.InlineEvidenceRefresh.observe

    def test_matching_receipt_keeps_expanded_exact_task_and_backward_selection(self):
        private_display()
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        api = LocalAPI(self.srv.server_port)
        # Two collecting tasks intentionally share titles and both original
        # filenames. Only A will receive additional independently posted files.
        keys = [api.create("本季度项目文书", 8)["batch_id"] for _ in range(2)]
        for k in keys:
            for idx, name in enumerate(["审阅资料-索引.txt", "审阅资料-项目交接终审.txt"], 1):
                api.request(api.path(k)+"/files", item(name, str(idx).encode(), idx))
        b = self.b
        b.navigate(f"http://127.0.0.1:{self.srv.server_port}/")
        b.expect("document.querySelectorAll('#list [data-task-id]').length===2", "two matching batches loaded")
        b.act("""el('new').click();el('prompt').value='尚未发送的新任务';
            el('prompt').dispatchEvent(new Event('input',{bubbles:true}));el('prompt').setSelectionRange(2,5);
            el('taskFind').value='审阅资料';el('taskFind').dispatchEvent(new Event('input',{bubbles:true}));
            window.panelFor=id=>Array.from(el('list').children).find(r=>r.dataset.taskId===id).querySelector('details');
            window.expectDraft=()=>el('prompt').value==='尚未发送的新任务'&&el('prompt').selectionStart===2&&
                el('prompt').selectionEnd===5&&selected===null;""")
        b.act("window.p=panelFor("+json.dumps(keys[0])+");window.neighbor=panelFor("+json.dumps(keys[1])+");"
              "p.querySelector('summary').focus()")
        keypress(b,0xff0d)
        b.expect("p.open&&!neighbor.open&&expectDraft()", "selected disclosure only, unsent draft intact")
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(b.view)
        resize = bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)
        for number, width in enumerate((320,1160),3):
            resize(window,width,680)
            b.expect(f"innerWidth==={width}", "requested viewport")
            b.act("""window.original=p.querySelectorAll('li')[1].firstChild;
                getSelection().setBaseAndExtent(original,10,original,2);
                window.sameSelection=()=>original===p.querySelectorAll('li')[1].firstChild&&
                    getSelection().anchorNode===original&&getSelection().anchorOffset===10&&
                    getSelection().focusNode===original&&getSelection().focusOffset===2&&
                    getSelection().toString()===original.data.slice(2,10);""")
            b.expect("sameSelection()", "backwards text selection on second match")
            name=f"审阅资料-新增{number}.txt"
            with self.observe() as traffic:
                api.request(api.path(keys[0])+"/files", item(name, str(number).encode(), number))
                b.act("window.pollDone=false;refresh().then(()=>window.pollDone=true)")
                b.expect(f"pollDone&&p.querySelectorAll('li').length==={number}", "new server-received filename visible")
                b.expect("p.open&&sameSelection()", "new matching receipt closed the open task disclosure or erased the copy selection")
                b.expect(f"p.querySelector('summary').textContent==='查看 {number} 个匹配文件名'&&"
                         "p.querySelector('li:last-child').textContent==="+json.dumps(name)+
                         "&&!neighbor.open&&neighbor.querySelectorAll('li').length===2&&"
                         "document.activeElement===p.querySelector('summary')&&expectDraft()",
                         "other batch, focus, or unsent draft changed")
            self.assertIn(("GET","/api/tasks",200),traffic)
            self.assertTrue(all(t==("GET","/api/tasks",200) for t in traffic),traffic)
        self.assertEqual([(api.task(k)["state"],api.task(k)["ready"]) for k in keys],
                         [("collecting",4),("collecting",2)])
        model.assert_not_called()


if __name__ == '__main__':
    main(verbosity=2)
