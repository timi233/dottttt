/* Optional: real loopback app with a synthetic local model and Playwright.
 * Set PLAYWRIGHT_CHROMIUM_EXECUTABLE to use an existing Chromium binary. */
'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {createHash}=require('node:crypto');
const {readFileSync}=require('node:fs');
const readline=require('node:readline');
const {chromium}=require('playwright');

const files=[
  {name:'合成附件一.txt',mimeType:'text/plain',buffer:Buffer.from('synthetic fixture 1\n')},
  {name:'合成附件二.csv',mimeType:'text/csv',buffer:Buffer.from('')},
  {name:'合成附件三.md',mimeType:'text/markdown',buffer:Buffer.from('# synthetic fixture 3\n')},
];
const fixture=[
  'from pathlib import Path',
  'from tempfile import TemporaryDirectory',
  'from test_result_export import fixture_model',
  'from test_task_alerts import running_service',
  'calls = []',
  'with TemporaryDirectory() as root, fixture_model(calls) as model_url:',
  '    with running_service(Path(root) / "synthetic.sqlite", model="fixture", model_url=model_url) as port:',
  '        print(f"READY {port}", flush=True)',
  '        input()',
  'assert not calls, "withheld attachment question reached model"',
].join('\n');

(async()=>{
  const python=spawn(process.env.PYTHON||'python',['-u','-c',fixture],{cwd:__dirname});
  python.stderr.pipe(process.stderr);
  const exited=once(python,'exit');
  const lines=readline.createInterface({input:python.stdout})[Symbol.asyncIterator]();
  let browser;
  try{
    let port;
    for(;;){
      const line=await lines.next();
      if(line.done)throw Error('local fixture could not start');
      if(line.value.startsWith('READY ')){port=line.value.split(' ')[1];break}
    }
    const origin='http://127.0.0.1:'+port;
    browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
                                  args:['--no-sandbox']});
    const page=await browser.newPage({acceptDownloads:true,viewport:{width:390,height:760}});
    const errors=[],requests=[];
    page.on('pageerror',error=>errors.push(String(error)));
    page.on('request',request=>requests.push(request.url()));
    await page.goto(origin);
    const link=page.getByRole('link',{name:'下载结果与来源（Markdown）'});
    await page.getByLabel('任务要求').fill('核对三份浏览器合成附件');
    await page.getByLabel('预计文件数（可选）').fill('3');
    await page.getByRole('button',{name:'创建任务'}).click();
    await page.getByText('已就绪 0 / 3',{exact:true}).waitFor();
    const picker=page.getByLabel('选择一份或多份，可分几次添加');
    await picker.setInputFiles(files.slice(0,2));
    await page.getByRole('button',{name:'添加所选文件'}).click();
    await page.getByText('已就绪 2 / 3',{exact:true}).waitFor();
    await link.waitFor({state:'hidden'});
    await picker.setInputFiles([files[2]]);
    await page.getByRole('button',{name:'添加所选文件'}).click();
    await link.waitFor();
    assert.equal(requests.filter(url=>url.endsWith('/result.md')).length,0,'no automatic export');
    await page.goto(origin+'/assistant');
    await page.getByRole('link',{name:'查看结果',exact:true}).click();
    await link.waitFor();
    assert.match(await link.getAttribute('href'),/^\/api\/tasks\/[a-f0-9]{32}\/result\.md$/);
    await page.getByText('附件问答 · 未给出结论',{exact:true}).waitFor();
    assert.equal(await page.locator('#result').textContent(),'');
    assert.equal(await page.locator('#withheldNote').isVisible(),true);
    assert.equal(await page.locator('#hashes').getAttribute('open'),'');
    assert.equal(requests.filter(url=>url.includes('/sources/')).length,0,'source panel must not fetch original bytes');
    await page.getByText('清单显示处理时留存的 SHA-256。点「查看原文」会再核对文件。',{exact:true}).waitFor();
    assert(!(await page.locator('#sources').textContent()).includes('虚构来源.txt'));
    assert.equal(await page.locator('#sources li').count(),3);
    const saved=page.waitForEvent('download');
    await link.click();
    const file=await saved;
    assert.equal(file.suggestedFilename(),'workbench-result.md');
    assert.equal(await file.failure(),null);
    const body=readFileSync(await file.path(),'utf8');
    for(const item of files)assert(body.includes(item.name+'\t'+item.buffer.length+'\t'+createHash('sha256').update(item.buffer).digest('hex')));
    const parts=body.split('## 原始附件（留存 SHA-256）');
    assert.equal(parts.length,2);
    assert(parts[0].includes('附件问答 · 未给出结论')&&parts[0].includes('尚不能核实附件能否支持这个问题'));
    assert(parts[1].includes('此处展示留存值，未重新校验文件')&&!body.includes('虚构来源.txt'));
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    assert.deepEqual(errors,[]);
    assert(requests.every(url=>url.startsWith(origin+'/')),'browser must not retrieve anything off loopback');
    console.log('Chromium: split upload, terminal notification, withheld answer, explicit Markdown with unchanged provenance.');
  }finally{
    python.stdin.end('STOP\n');
    if(browser)await browser.close();
    assert.equal((await exited)[0],0,'mock provider must receive no attachment requests');
  }
})().catch(error=>{console.error(error);process.exitCode=1});
