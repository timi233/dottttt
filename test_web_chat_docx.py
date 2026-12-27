"""Exercise the shipped chat picker's bytes/manifest code, then the real local API.
Node supplies Web Crypto and File; this is not a browser or a device test.
"""
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_chat_task_links as links
from test_docx_evidence import document
from test_task_alerts import running_service


_JS = r"""
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const web=fs.readFileSync('assistant_web.html','utf8'), script=web.match(/<script>([\s\S]+?)<\/script>/)[1];
new vm.Script(script); // check the entire shipped script as well
for(const picker of ['chatFilePicker','chatResumePicker']){
  const input=web.match(new RegExp('<input id="'+picker+'"[^>]+>'))[0];
  assert.match(input,/ multiple /);
  assert.deepEqual(input.match(/accept="([^"]+)"/)[1].split(','),
    ['.txt','.md','.csv','.tsv','.json','.log','.xlsx','.docx']);
}
function range(first,last){
  const a=script.indexOf(first), b=script.indexOf(last,a);
  assert(a>=0 && b>a); return script.slice(a,b);
}
const ctx=vm.createContext({crypto:require('node:crypto').webcrypto, btoa,
  isTaskId:s=>typeof s==='string' && /^[a-f0-9]{32}$/.test(s)});
vm.runInContext(range('const validDigest=', 'const initialAttach=')+
                range('async function freezeChatFile(', 'async function submitChatFiles(')+
                range('function validResume(', 'async function getChatResumes('),ctx);
(async()=>{
  const hint=vm.runInContext(range('function chatFileHelp(', 'function renderChatFiles(')+';chatFileHelp',ctx);
  for(const [names, text] of [[['a.docx','b.docx'],'普通 Word 正文'], [['a.DOCX','a.MD'],'按版本比较'],
                              [['a.docx','b.csv'],'暂不支持'], [['a.docx','b.xlsx'],'同一文字字段'],
                              [['a.DOCX','b.TxT','c.XLSX'],'不调用模型'], [['a.docx','b.xlsx','c.json'],'暂不支持']])
    assert(hint(names.map(name=>({name}))).includes(text));
  // Both stock routes support mixed Word + TXT originals. Do not hide
  // the already-supported version comparison when advertising field checks.
  const dual=hint(['甲.docx','变更.TXT','乙.DOCX'].map(name=>({name})));
  assert(dual.includes('同一文字字段'));
  assert(dual.includes('按版本比较'));
  assert(!hint(['a.docx','b.xlsx'].map(name=>({name}))).includes('按版本比较'));

  const File=require('node:buffer').File;
  const input=JSON.parse(fs.readFileSync(0,'utf8'));
  const files=input.sources.map(([n,b])=>new File([Buffer.from(b,'base64')],n));
  for(const file of files) Object.defineProperty(file,'webkitRelativePath',{value:'private-folder/'+file.name});
  const freeze=vm.runInContext('freezeChatFile',ctx);
  for(const name of ['legacy.doc','macro.docm','archive.zip','private/f.docx']){
    await assert.rejects(freeze({name,size:13,arrayBuffer(){assert.fail('read before validation')}}), /文件名或大小/);
  }
  await assert.rejects(freeze({name:'large.docx',size:262145,arrayBuffer(){assert.fail('read before cap')}}), /256 KiB/);
  const {manifest,parts}=await ctx.freezeChatFiles({files},input.instruction);
  assert(Object.isFrozen(manifest) && Object.isFrozen(manifest.files) && Object.isFrozen(parts));
  const receipt=ctx.validResume({...manifest,task_id:'a'.repeat(32),received:1});
  assert(receipt); assert.deepEqual(receipt.files,manifest.files);
  assert.equal(ctx.validResume({...receipt,files:[{...manifest.files[0],filename:'macro.docm'}],received:0}),null);
  process.stdout.write(JSON.stringify({manifest,parts}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""


@skipUnless(shutil.which('node'), 'Node with Web File and Crypto required for shipped JS')
class ChatWordWire(TestCase):
    def test_mixed_selection_and_exact_missing_word_after_restart(self):
        harness = links.ChatTaskLinkTests()
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        instruction = '按版本比较这些附件的「负责人」'
        sources = [('同名.docx', document('版本：1.0', '负责人：甲')),
                   ('变更.txt', '版本：1.1\n负责人：乙'.encode()),
                   ('同名.docx', document('版本：1.2', '负责人：丙'))]
        encoded = [(n, b64encode(raw).decode()) for n, raw in sources]
        wire = subprocess.run(['node', '-e', _JS], cwd=Path(__file__).resolve().parent,
                              input=json.dumps({'instruction': instruction, 'sources': encoded}), encoding='utf-8',
                              capture_output=True, timeout=15)
        self.assertEqual(wire.returncode, 0, wire.stderr)
        frozen = json.loads(wire.stdout)
        manifest, parts = frozen['manifest'], frozen['parts']
        expected = [{'filename': n, 'sha256': sha256(raw).hexdigest()} for n, raw in sources]
        self.assertEqual(manifest['files'], expected)
        self.assertEqual(parts, [dict(row, data=data) for row, (_, data) in zip(expected, encoded)])
        self.assertNotIn('private-folder', wire.stdout)
        rid = manifest['request_id']

        def upload(port, slot, part):
            return harness.request(port, '/api/tasks/' + batch + '/files', {
                'event_id': f'{rid}:{slot}', 'filename': part['filename'], 'data': part['data']
            }, harness.same_origin(port))

        with patch('server.ask_model', side_effect=AssertionError('no model')) as model:
            with running_service(harness.db, model=None) as port:
                owner = harness.thread(port, '浏览器合成验收')
                other = harness.thread(port, '浏览器合成验收')
                route = f'/api/assistant/threads/{owner}/attachment-batches'
                status, ack = harness.request(port, route, manifest, harness.same_origin(port))
                self.assertEqual(status, 201, ack)
                batch = ack['batch_id']
                self.assertEqual(upload(port, 0, parts[0])[1]['ready'], 1)
            with running_service(harness.db, model=None) as port:
                self.assertEqual(upload(port, 2, parts[2])[0], 409)
                self.assertEqual(upload(port, 1, parts[1])[1]['ready'], 2)
                self.assertEqual(upload(port, 2, parts[0])[0], 409)
                self.assertEqual(upload(port, 2, parts[2])[1]['ready'], 3)
                task = harness.fixture.outcome(port, batch, 'complete')
                self.assertEqual(task['result']['files'], expected)
                for i, row in enumerate(expected, 1):
                    self.assertIn(f'附件 {i} · {row["filename"]}', task['result']['text'])
                for token in ('甲', '乙', '丙'):
                    self.assertIn(token, task['result']['text'])
                self.assertEqual(len(harness.links(port, owner)[1]['tasks']), 1)
                self.assertEqual(harness.links(port, other), (200, {'tasks': []}))
            model.assert_not_called()
