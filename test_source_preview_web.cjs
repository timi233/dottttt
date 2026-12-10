/* Opt-in: real browser, same-origin fetch and synthetic loopback Workbench. */
'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const readline=require('node:readline');
const {chromium}=require('playwright');

const literal="# synthetic literal\r\n<img src='https://fixture.invalid/render'>\n[link](https://fixture.invalid/nav)";
const first=Buffer.from(literal).toString('base64');
const second=Buffer.from('old preview response, should never replace the new task').toString('base64');
const fresh=Buffer.from('new selected task original').toString('base64');
const setup=[
 'import json',
 'from pathlib import Path',
 'from tempfile import TemporaryDirectory',
 'from test_source_preview import SourcePreviewTests',
 'from test_task_alerts import running_service',
 'case = SourcePreviewTests()',
 'with TemporaryDirectory() as tmp, running_service(Path(tmp) / "synthetic.sqlite") as port:',
 '    def task(label, count):',
 '        return case.request(port, "/api/tasks", {"instruction":label,"expected":count}, status=201)[0]["batch_id"]',
 '    def upload(key, slot, name, data):',
 '        case.request(port, f"/api/tasks/{key}/files", {"event_id":str(slot), "filename":name, "data":data})',
 '    a, b, pending = task("合成甲", 2), task("合成乙", 1), task("合成收集中", 1)',
 '    upload(a, 0, "甲原文.md", '+JSON.stringify(first)+')',
 '    upload(a, 1, "甲第二份.txt", '+JSON.stringify(second)+')',
 '    upload(b, 0, "乙原文.txt", '+JSON.stringify(fresh)+')',
 '    case.terminal(port, a); case.terminal(port, b)',
 '    print("READY " + json.dumps([port, a, b]), flush=True)',
 '    input()',
].join('\n');

(async()=>{
 const service=spawn(process.env.PYTHON||'python',['-u','-c',setup],{cwd:__dirname});
 service.stderr.pipe(process.stderr);
 const lines=readline.createInterface({input:service.stdout})[Symbol.asyncIterator]();
 let browser;
 try{
  let ready;
  for(;;){
   const line=await lines.next();
   if(line.done)throw Error('local browser fixture failed to start');
   if(line.value.startsWith('READY ')){ready=JSON.parse(line.value.slice(6));break;}
  }
  const [port,a,b]=ready,origin='http://127.0.0.1:'+port;
  const oldPath='/api/tasks/'+a+'/sources/1',newPath='/api/tasks/'+b+'/sources/0';
  browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,args:['--no-sandbox']});
  const page=await browser.newPage({viewport:{width:390,height:760}});
  const requests=[],errors=[];
  page.on('request',r=>requests.push(r.url()));
  page.on('pageerror',e=>errors.push(String(e)));
  await page.goto(origin);
  const hashes=page.locator('#hashes'),panel=page.locator('#sourcePreview'),body=page.locator('#sourceBody');
  await page.getByRole('button',{name:'收集中 · 合成收集中',exact:true}).click();
  await hashes.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'已完成 · 合成甲',exact:true}).click();
  await hashes.locator('summary').click();
  const previewA=page.getByRole('button',{name:'查看原文：甲原文.md',exact:true});
  await previewA.waitFor();
  assert.equal(requests.filter(url=>url.includes('/sources/')).length,0,'task selection or manifest opening must not fetch content');
  await panel.waitFor({state:'hidden'});
  const firstRes=page.waitForResponse(res=>res.url()===origin+'/api/tasks/'+a+'/sources/0');
  await previewA.click();
  assert.equal((await firstRes).status(),200);
  await body.waitFor();
  assert.equal(await body.textContent(),literal);
  assert.equal(await body.locator('img, a, script').count(),0);
  assert.equal(await page.getByText('已核对原始字节的 SHA-256。',{exact:true}).count(),1);
  await page.getByRole('button',{name:'关闭原文',exact:true}).click();
  await panel.waitFor({state:'hidden'});
  assert.equal(await body.textContent(),'');

  // Hold a real old response; ignore its AbortSignal only in this test so a
  // previously completed transport can still be delivered after a task switch.
  await page.evaluate(path=>{
   const original=window.fetch.bind(window);
   window.fetch=(url,opts)=>{
    if(url!==path)return original(url,opts);
    const network=original(url,{...opts,signal:undefined});
    return Promise.all([network,new Promise(resolve=>{window.releaseOldPreview=resolve;})]).then(([response])=>response);
   };
  },oldPath);
  const delayed=page.waitForResponse(res=>res.url()===origin+oldPath);
  await page.getByRole('button',{name:'查看原文：甲第二份.txt',exact:true}).click();
  assert.equal((await delayed).status(),200);
  await page.getByRole('button',{name:'已完成 · 合成乙',exact:true}).click();
  await panel.waitFor({state:'hidden'});
  assert.equal(await body.textContent(),'');
  await hashes.locator('summary').click();
  assert.equal(requests.filter(url=>url.endsWith(newPath)).length,0);
  await page.getByRole('button',{name:'查看原文：乙原文.txt',exact:true}).click();
  await page.waitForFunction(()=>document.getElementById('sourceBody').textContent==='new selected task original');
  await page.evaluate(async()=>{
   window.releaseOldPreview();
   await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  });
  assert.equal(await body.textContent(),'new selected task original');
  assert.deepEqual(errors,[]);
  assert.equal(requests.filter(url=>url.includes('/sources/')).length,3);
  assert(requests.every(url=>url.startsWith(origin+'/')),'must not request off loopback');
  console.log('Chromium: explicit verified original, literal text only, no preload/egress, stale source response ignored.');
 }finally{
  service.stdin.end('STOP\n');
  if(browser)await browser.close();
 }
})().catch(error=>{console.error(error);process.exitCode=1});
