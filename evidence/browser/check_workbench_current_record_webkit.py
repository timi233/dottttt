"""A filtered record that is already open isn't a task switch."""
import json
from contextlib import ExitStack
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from test_server import live


class CurrentRecord(TestCase):
    def test_reactivating_current_filtered_record_keeps_unsent_pick_but_switch_drops_it(self):
        with ExitStack() as stack:
            folder=Path(stack.enter_context(TemporaryDirectory()))
            cert=folder/"leaf.pem"
            subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=Disposable fixture","-keyout",str(folder/"leaf.key"),"-out",str(cert)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
            model=stack.enter_context(patch("server.ask_model",side_effect=AssertionError("no inference")))
            port=stack.enter_context(live(folder/"ordinary.sqlite"))
            api=LocalAPI(port)
            a,b=[api.create("同名工作台任务",None)["batch_id"] for _ in range(2)]
            w=Browser(stack,cert)
            w.navigate(f"http://127.0.0.1:{port}/")
            w.expect("el('list').querySelectorAll('button').length===2","two local records not shown")
            w.act("window.row=id=>el('list').querySelector('[data-task-id=\"'+id+'\"] button');"
                  "window.findId=id=>{el('taskFind').value=id;el('taskFind').dispatchEvent(new Event('input'))};"
                  "window.pick=()=>{const dt=new DataTransfer();for(const data of ['one','two!'])"
                  "dt.items.add(new File([data],'同名.txt'));el('picker').files=dt.files;"
                  "el('picker').dispatchEvent(new Event('change',{bubbles:true}))};"
                  "window.posts=0;const send=window.fetch;window.fetch=(...args)=>{"
                  "if(args[1]?.method==='POST')posts++;return send(...args)};"
                  "el('new').click();el('prompt').value='另一个未建任务';el('prompt').dispatchEvent(new Event('input'));"
                  f"row({json.dumps(a)}).click();pick();"
                  "window.originals=Array.from(el('picker').files);")
            w.expect("originals.length===2&&originals[0].size===3&&originals[1].size===4&&posts===0",
                     "synthetic local pick was not staged")
            w.act(f"findId({json.dumps(a)});row({json.dumps(a)}).focus()")
            press_return(w.view)
            w.expect(f"selected==={json.dumps(a)}&&document.activeElement===el('detailHeading')",
                     "reopening filtered record did not return to current detail")
            w.expect("el('picker').files.length===2&&originals.every((file,i)=>el('picker').files[i]===file)"
                     "&&posts===0","reopening the current record discarded the unsent originals")
            w.act(f"findId({json.dumps(b)});row({json.dumps(b)}).focus()")
            press_return(w.view)
            w.expect(f"selected==={json.dumps(b)}&&el('picker').files.length===0&&posts===0",
                     "switching to same-title sibling kept old originals")
            w.act(f"findId({json.dumps(a)});row({json.dumps(a)}).focus()")
            press_return(w.view)
            w.expect(f"selected==={json.dumps(a)}&&el('picker').files.length===0&&posts===0",
                     "returning to old task silently restored discarded originals")
            w.act("el('new').click()")
            w.expect("el('prompt').value==='另一个未建任务'&&posts===0","browsing records disturbed draft")
            self.assertEqual([(t["ready"],t["files"]) for t in api.tasks()],[(0,[]),(0,[])])
            model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2)
