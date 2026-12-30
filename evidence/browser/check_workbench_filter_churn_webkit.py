"""Narrow a full real Workbench history without detaching its 99 surviving rows."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from test_server import live


class WorkbenchFilterChurn(TestCase):
    def test_kept_rows_stay_attached_when_only_leading_task_is_filtered(self):
        private_display()
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / 'leaf.pem'
            subprocess.run(['openssl','req','-new','-x509','-newkey','rsa:2048','-nodes',
                            '-days','1','-subj','/CN=Disposable Workbench fixture','-keyout',
                            str(folder/'key'),'-out',str(cert)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=True, timeout=15)
            model = stack.enter_context(patch('server.ask_model',side_effect=AssertionError('no inference')))
            port = stack.enter_context(live(folder/'fixture.sqlite'))
            api = LocalAPI(port)
            for n in range(99):
                api.create(f'共同项目 {n:03d}',1)
            excluded = api.create('独立示例',1)['batch_id']
            ids = [row['batch_id'] for row in api.tasks()]
            self.assertEqual((len(ids),ids[0]),(100,excluded))
            browser = Browser(stack,cert)
            browser.navigate(f'http://127.0.0.1:{port}/')
            browser.expect("document.querySelectorAll('#list button').length===100",'load full history')
            browser.act("""(()=>{
                const list=el('list'),field=el('taskFind'),draft=el('prompt');
                draft.value='保留我还没提交的任务';draft.dispatchEvent(new Event('input',{bubbles:true}));
                draft.setSelectionRange(1,5);
                list.children[38].firstElementChild.click();
                const selectedBefore=selected,chosen=list.children[38],children=[...list.children],
                    label=chosen.firstElementChild.textContent,survivors=children.slice(1),
                    req=[],fetchOriginal=window.fetch;
                window.fetch=(...a)=>{req.push(a[0]);return fetchOriginal(...a)};
                const obs=new MutationObserver(()=>{});obs.observe(list,{childList:true});
                field.focus();
                const samples=[],restores=[];
                let ok=true;
                try{
                    for(let i=0;i<5;i++){
                        for(const term of ['共','']){
                            field.value=term;const start=performance.now();
                            field.dispatchEvent(new Event('input',{bubbles:true}));
                            const ms=performance.now()-start,records=obs.takeRecords(),
                                plus=records.reduce((k,r)=>k+r.addedNodes.length,0),
                                minus=records.reduce((k,r)=>k+r.removedNodes.length,0);
                            (term?samples:restores).push([plus,minus,ms]);
                            const after=[...list.children],kept=term?after:after.slice(1);
                            ok=ok&&kept.length===99&&survivors.every((node,n)=>node===kept[n])
                              &&after.every(row=>row.firstElementChild.getAttribute('aria-current')===String(row===chosen))
                              &&selected===selectedBefore&&chosen.firstElementChild.textContent===label
                              &&(!term?after[0].dataset.taskId===children[0].dataset.taskId:true)
                              &&document.activeElement===field&&draft.selectionStart===1&&draft.selectionEnd===5
                              &&draft.value==='保留我还没提交的任务';
                        }
                    }
                }finally{obs.disconnect();window.fetch=fetchOriginal}
                document.title='churn:'+JSON.stringify({samples,restores,ok,requests:req.length});
            })()""")
            end=monotonic()+12
            while monotonic()<end:
                browser.spin(.04)
                title=browser._title(browser.view) or b''
                if title.startswith(b'churn:'):
                    break
            else:
                self.fail('no browser measurement')
            result=json.loads(title[6:])
            print('WebKit task list [insertions,removals,ms]:',result,flush=True)
            self.assertTrue(result['ok'])
            self.assertEqual(result['requests'],0)
            self.assertEqual([row['batch_id'] for row in api.tasks()],ids)
            model.assert_not_called()
            self.assertEqual([s[:2] for s in result['samples']],[[0,1]]*5)
            self.assertEqual([s[:2] for s in result['restores']],[[1,0]]*5)


if __name__=='__main__':
    main(verbosity=2)
