"""Search received original names without opening another task or its files."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_void_p
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live
from test_word_check_reuse import wait_complete


class OriginalNameFinder(TestCase):
    def test_find_same_question_by_received_name_without_side_effects(self):
        private_display()
        with ExitStack() as stack:
            base = Path(stack.enter_context(TemporaryDirectory()))
            cert = base / 'test.pem'
            subprocess.run(['openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-days', '1', '-subj', '/CN=Local fixture', '-keyout', str(base/'test.key'),
                            '-out', str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, check=True)
            model = stack.enter_context(patch('server.ask_model', side_effect=AssertionError('no inference')))
            port = stack.enter_context(live(base/'fixture.sqlite'))
            api = LocalAPI(port)
            same = [api.create('合成季度整理', 2)['batch_id'] for _ in range(2)]
            for task, code in zip(same, ('Wing-A', 'Wing-B')):
                for name in ('概览.txt', f'{code}-东区结算.txt'):
                    file = base/name
                    file.write_text('不可搜索的正文样本', encoding='utf-8')
                    api.upload(task, file)
                self.assertEqual(wait_complete(api, task)['result']['mode'], 'offline')
            for n in range(12):
                api.create(f'其它合成任务{n}', 1)
            baseline = api.tasks()
            browser = Browser(stack, cert)
            browser.navigate(f'http://127.0.0.1:{port}/')
            browser.expect("document.querySelectorAll('#list [data-task-id]').length===14", 'list did not load')
            gtk = CDLL('libgtk-3.so.0')
            window = bind(gtk, 'gtk_widget_get_toplevel', c_void_p, c_void_p)(browser.view)
            resize = bind(gtk, 'gtk_window_resize', None, c_void_p, c_int, c_int)
            browser.act("""window.by=id=>document.getElementById(id);
                window.row=id=>document.querySelector('#list [data-task-id="'+id+'"] button');
                window.search=q=>{const f=by('taskFind');f.focus();f.value=q;
                  const before=requests.length;f.dispatchEvent(new Event('input',{bubbles:true}));
                  if(requests.length!==before)window.queryFetched=true;};
                window.requests=[];const real=window.fetch;window.fetch=(path,...args)=>{
                  requests.push([String(path),args[0]?.method||'GET']);return real(path,...args);};""")
            browser.act("""by('new').click();by('prompt').value='未发送的新任务草稿';
                by('prompt').dispatchEvent(new Event('input',{bubbles:true}));by('prompt').setSelectionRange(1,4)""")
            for width in (320, 1160):
                with self.subTest(width=width):
                    resize(window, width, 660)
                    browser.expect(f'innerWidth==={width}', 'viewport not applied')
                    browser.act(f"search('');row('{same[0]}').click();search('季度 ＷＩＮＧ－Ｂ 东区');")
                    browser.expect(f"document.querySelectorAll('#list [data-task-id]').length===1&&row('{same[1]}')",
                                   'second original filename did not find the intended same-question batch')
                    browser.expect(f"row('{same[1]}').textContent.includes('Wing-B-东区结算.txt')",
                                   'result does not identify the matching second original before opening')
                    browser.expect(f"selected==='{same[0]}'&&document.activeElement===by('taskFind')&&"
                                   "by('prompt').value==='未发送的新任务草稿'&&by('prompt').selectionStart===1&&"
                                   "by('prompt').selectionEnd===4", 'finding changed task, focus, or unsent draft')
                    browser.expect("by('taskFind').placeholder.includes('文件名')", 'filename search undiscoverable')
                    browser.act(f"row('{same[1]}').click();")
                    browser.expect(f"selected==='{same[1]}'&&by('files').textContent.includes('Wing-B-东区结算.txt')",
                                   'explicit selection did not show matching original')
                    browser.act("search('不可搜索的正文样本')")
                    browser.expect("!document.querySelector('#list [data-task-id]')", 'searched original body')
                    browser.act("search('季度 ＷＩＮＧ－Ａ ＷＩＮＧ－Ｂ')")
                    browser.expect("!document.querySelector('#list [data-task-id]')", 'mixed two tasks')
            browser.expect("!window.queryFetched&&requests.every(([p,m])=>m==='GET'&&p==='/api/tasks')",
                           'interaction made a non-list read or write')
            self.assertEqual(api.tasks(), baseline)
            model.assert_not_called()


if __name__ == '__main__':
    main(verbosity=2)
