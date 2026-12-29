"""Similar-looking names must not hide the source slot at the actual reading control."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_void_p
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live
from test_word_check_reuse import wait_complete


class WorkbenchSourceSlotLabels(TestCase):
    def test_visually_colliding_originals_keep_distinct_keyboard_targets(self):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl","req","-new","-x509","-newkey","rsa:2048","-nodes","-days","1",
                            "-subj","/CN=Disposable fixture","-keyout",str(folder/"leaf.key"),"-out",str(cert)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=15)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "tasks.sqlite"))
            api = LocalAPI(port)
            key = api.create("每份附件的「负责人」是什么？", 3)["batch_id"]
            lead = "会议复盘-" * 4
            names = [lead+"现场 记录.txt", lead+"现场  记录.txt", lead+"补录.txt"]
            for i,name in enumerate(names):
                file = folder / name
                file.write_text(f"负责人：第{i+1}位合成负责人\n", encoding="utf-8")
                api.upload(key,file)
            saved = wait_complete(api,key)
            self.assertEqual((saved["state"],saved["result"]["mode"]),("complete","literal-fields"))
            self.assertEqual([f["filename"] for f in saved["result"]["files"]],names)
            b = Browser(stack,cert)
            gtk = CDLL("libgtk-3.so.0")
            window = bind(gtk,"gtk_widget_get_toplevel",c_void_p,c_void_p)(b.view)
            bind(gtk,"gtk_window_resize",None,c_void_p,c_int,c_int)(window,320,600)
            b.navigate(f"http://127.0.0.1:{port}/#task={key}")
            b.expect("innerWidth===320&&!el('result').hidden&&el('sources').children.length===3","stock result not ready")
            b.act("""window.seen=[];const old=window.fetch;window.fetch=(...a)=>{
                seen.push([String(a[0]),a[1]?.method||'GET']);return old(...a)};
                el('sourceHeading').focus();""")
            keypress(b,0xff0d)
            b.expect("el('hashes').open","keyboard source manifest not open")
            b.act("""window.rows=Array.from(el('sources').children);
                window.buttons=rows.map(row=>row.querySelector('button'));
                window.captions=rows.map(row=>row.querySelector('span').innerText.split(' · ')[0]);
                document.title=JSON.stringify([captions,buttons.map(b=>b.innerText)]);""")
            b.spin(.1)
            observed=b._title(b.view).decode()
            self.assertIn("现场 记录.txt",observed)
            b.expect("captions[0]===captions[1]", "fixture filenames did not collapse identically")
            b.expect("buttons.every((btn,i)=>btn.innerText==='查看原文：附件 '+(i+1)"
                     "&&btn.getAttribute('aria-label').startsWith('查看原文：附件 '+(i+1)+' · '))",
                     "visible and keyboard labels lost exact attachment slots: "+observed)
            b.expect("seen.every(x=>x[0]==='/api/tasks'&&x[1]==='GET')","opening manifest read original implicitly")
            b.act("buttons[1].focus()")
            keypress(b,0xff0d)
            exact = "附件 2 · " + names[1]
            b.expect("el('sourceName').textContent==="+json.dumps(exact)+"&&document.activeElement===el('sourceBody')"
                     "&&el('sourceBody').textContent==='负责人：第2位合成负责人\\n'&&"
                     "document.documentElement.scrollWidth<=innerWidth","second exact original unreadable")
            keypress(b,0xff1b)
            b.expect("el('sourcePreview').hidden&&document.activeElement===buttons[1]",
                     "closing did not return to the exact original chosen")
            b.expect("seen.filter(x=>x[1]==='POST').length===1&&"
                     "seen.every(([p,m])=>(m==='GET'&&p==='/api/tasks')||(m==='POST'&&p==="+
                     json.dumps(f"/api/tasks/{key}/sources/1")+"))","unexpected source read or write")
            self.assertEqual(api.tasks()[0]["result"],saved["result"])
            model.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2)
