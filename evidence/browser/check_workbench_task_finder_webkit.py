"""Find equally named results using only the records already on the Workbench."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from test_server import live
from test_word_check_reuse import wait_complete


class WorkbenchTaskFinder(TestCase):
    def test_find_in_loaded_titles_and_distinguish_identical_completed_rows(self):
        private_display()
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "leaf.key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "ordinary.sqlite"))
            api = LocalAPI(port)
            prefix = "整理工作台合成示例附件并按文件核对说明" * 3
            result = []
            for number, title in enumerate((prefix + " ALPHA", prefix + " ALPHA", prefix + " BETA")):
                key = api.create(title, 1)["batch_id"]
                file = folder / f"样本{number}.txt"
                file.write_text(f"独立合成结果：{number}", encoding="utf-8")
                api.upload(key, file)
                row = wait_complete(api, key)
                self.assertEqual((row["state"], row["result"]["mode"]), ("complete", "offline"))
                result.append((key, row["result"]["text"]))
            for n in range(12):
                api.create(f"无关普通任务 {n}", None)
            (first, one), (second, two), (third, _) = result
            ids = [r["batch_id"] for r in api.tasks()]
            browser = Browser(stack, cert)
            browser.navigate(f"http://127.0.0.1:{port}/#task={third}")
            browser.expect("document.querySelectorAll('#list li[data-task-id]').length===15", "recent records not shown")
            browser.act("window.row=id=>document.querySelector('#list li[data-task-id=\"'+id+'\"] button');")
            browser.expect(f"row({json.dumps(first)}).innerText!==row({json.dumps(second)}).innerText",
                           "same-name completed records are indistinguishable before opening")
            browser.act("""window.findTask=term=>{const field=document.querySelector('#taskFind');field.focus();
                field.value=term;field.dispatchEvent(new Event('input',{bubbles:true}));};
                window.seen=[];const oldFetch=window.fetch;window.fetch=(...args)=>{
                seen.push([String(args[0]),args[1]?.method||'GET']);return oldFetch(...args)}""")
            # Simulate the two native IME key signals in the real browser. An
            # IME Escape is for the candidate, not a request to clear the search.
            browser.act("document.querySelector('#new').click();window.promptBox=document.querySelector('#prompt');"
                        "promptBox.value='保留的任务草稿';promptBox.dispatchEvent(new Event('input',{bubbles:true}));"
                        "promptBox.setSelectionRange(1,3);row("+json.dumps(third)+").click();findTask('整理');"
                        "window.searchBox=document.querySelector('#taskFind');searchBox.setSelectionRange(0,1);"
                        "window.esc=(code,composing,consumed=false)=>{const e=new KeyboardEvent('keydown',"
                        "{key:'Escape',keyCode:code,isComposing:composing,cancelable:true,bubbles:true});"
                        "if(consumed)e.preventDefault();searchBox.dispatchEvent(e);"
                        "return [e.keyCode,e.isComposing,e.defaultPrevented]};")
            for code, composing, consumed in ((229, False, False), (27, True, False), (27, False, True)):
                args=','.join(json.dumps(v) for v in (code,composing,consumed))
                browser.act(f"window.observed=esc({args})")
                browser.expect("JSON.stringify(observed)==="+json.dumps(json.dumps([code,composing,consumed],separators=(',',':')))+
                               "&&searchBox.value==='整理'&&searchBox.selectionStart===0&&searchBox.selectionEnd===1&&"
                               "document.activeElement===searchBox&&document.querySelectorAll('#list li[data-task-id]').length===3",
                               f"IME/already-handled Escape must not clear the query or consume another handler's key ({args})")
            browser.act("window.observed=esc(27,false)")
            browser.expect("observed[2]&&searchBox.value===''&&document.activeElement===searchBox&&"
                           "document.querySelectorAll('#list li[data-task-id]').length===15&&"
                           "document.querySelector('#instruction').textContent.endsWith(' BETA')&&"
                           "promptBox.value==='保留的任务草稿'&&promptBox.selectionStart===1&&promptBox.selectionEnd===3",
                           "intentional Escape clears only filter, without changing selected result or unsent task")
            browser.act("findTask('ａｌｐｈａ')")
            browser.expect(f"document.querySelectorAll('#list li[data-task-id]').length===2&&row({json.dumps(first)})&&row({json.dumps(second)})&&!row({json.dumps(third)})",
                           "query must find both full titles beyond their common 36-character preview")
            browser.expect("document.querySelector('#instruction').textContent.endsWith(' BETA')", "filter changed the selected task")
            browser.spin(2.8)  # A normal passive poll must not clear the query or move focus.
            browser.expect("document.activeElement.id==='taskFind'&&document.querySelectorAll('#list li[data-task-id]').length===2", "normal refresh discarded the active query")
            browser.act(f"findTask({json.dumps('#' + second[-8:])})")
            browser.expect(f"document.querySelectorAll('#list li[data-task-id]').length===1&&row({json.dumps(second)})", "cannot select exact result by identifier")
            browser.act(f"row({json.dumps(second)}).click()")
            browser.expect(f"document.querySelector('#result').textContent==={json.dumps(two)}&&document.querySelector('#result').textContent!=={json.dumps(one)}",
                           "did not open the exact completed result")
            browser.act("findTask('no synthetic match')")
            browser.expect("document.querySelector('#taskFindStatus').textContent.includes('0')&&!document.querySelector('#list [data-task-id]')","empty match reported as empty workspace")
            browser.act("document.querySelector('#taskFindClear').click()")
            browser.expect("document.querySelectorAll('#list li[data-task-id]').length===15&&document.activeElement.id==='taskFind'", "clearing filter failed to restore list and focus")
            browser.expect("seen.every(([path,method])=>method==='GET'&&path==='/api/tasks')","finding a loaded task requested another source or mutated a task")
            self.assertEqual([r["batch_id"] for r in api.tasks()], ids)
            model.assert_not_called()


if __name__ == "__main__":
    main(verbosity=2)
