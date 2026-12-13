/* Optional real UI proof: no external connections or provider. Run from repository root.
 * PYTHON=python3 PLAYWRIGHT_CHROMIUM_EXECUTABLE=... node test_literal_fields_web.cjs */
'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {readFileSync}=require('node:fs');
const readline=require('node:readline');
const {chromium}=require('playwright');
const files=[
  {name:'交接.txt',mimeType:'text/plain',buffer:Buffer.from('合成记录\r\n值班人：蕾娜\r\n状态:第一份')},
  {name:'交付.log',mimeType:'text/plain',buffer:Buffer.from('单号: H-145\n状态:第二份')},
  {name:'采购.md',mimeType:'text/plain',buffer:Buffer.from('仓位：B区\n金额：12.50 元')},
];
const fixture=[
 'from pathlib import Path','from tempfile import TemporaryDirectory','from unittest.mock import patch',
 'from test_task_alerts import running_service',
 'with TemporaryDirectory() as root, patch("server.ask_model", side_effect=AssertionError("unexpected model call")) as provider:',
 '    with running_service(Path(root)/"synthetic.sqlite",model="fixture") as port:',
 '        print(f"READY {port}", flush=True)','        input()','    provider.assert_not_called()',
].join('\n');
(async()=>{
 const python=spawn(process.env.PYTHON||'python',['-B','-u','-c',fixture],{cwd:__dirname});
 const exit=new Promise((resolve,reject)=>{python.on('error',reject);python.on('exit',resolve)});
 python.stderr.pipe(process.stderr);let browser;
 try{
  let port;
  for await(const line of readline.createInterface({input:python.stdout})){
    if(line.startsWith('READY ')){port=Number(line.split(' ')[1]);break}
  }
  assert(Number.isInteger(port)); const origin='http://127.0.0.1:'+port;
  browser=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined});
  const page=await browser.newPage({acceptDownloads:true,viewport:{width:390,height:760}});
  const req=[],errors=[];page.on('request',r=>req.push(r.url()));page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin);
  page.setDefaultTimeout(5000);
  page.on('response', async response=>{ if(response.status()>=400) console.warn(response.status(), response.url(), await response.text()); });
  for(const width of [320,390,430]){
    await page.setViewportSize({width,height:760});
    assert((await page.getByText('只想从附件里找原文字段？',{exact:true}).boundingBox()).height>=44,'summary tap height '+width);
  }
  await page.setViewportSize({width:390,height:760});
  await page.getByText('只想从附件里找原文字段？',{exact:true}).click();
  await page.getByText(/多处匹配不猜，不调用模型/).waitFor();
  const prompt=page.getByLabel('任务要求');
  const insert=page.getByRole('button',{name:'插入字段查询格式'});
  await page.getByLabel('纯文本任务',{exact:false}).check();
  await insert.click();
  assert.equal(await prompt.inputValue(),'查原文字段：');
  await page.getByRole('button',{name:'创建任务'}).click();
  await page.getByText('请在冒号后填写至少一个字段名。',{exact:true}).waitFor();
  await prompt.fill('值班人、单号、仓位、状态、折扣');
  await insert.click();await insert.click();
  assert.equal(await prompt.inputValue(),'查原文字段：值班人、单号、仓位、状态、折扣');
  assert(await prompt.evaluate(p=>document.activeElement===p));
  assert(!await page.getByLabel('纯文本任务',{exact:false}).isChecked());
  await page.getByLabel('预计文件数（可选）').fill('3');
  await page.getByRole('button',{name:'创建任务'}).click();
  await page.locator('#detail').waitFor();
  await page.locator('#picker:enabled').waitFor();
  const picker=page.getByLabel('选择一份或多份，可分几次添加');
  await picker.setInputFiles(files.slice(0,2));
  await page.getByRole('button',{name:'添加所选文件'}).click();
  try { await page.locator('#counts').filter({hasText:'已就绪 2 / 3'}).waitFor(); } catch(e) { console.warn(await page.locator('body').innerText()); throw e; }
  await picker.setInputFiles(files.slice(2));
  await page.getByRole('button',{name:'添加所选文件'}).click();
  await page.getByText('原文字段核对 · 未调用模型',{exact:true}).waitFor();
  const text=await page.locator('#result').textContent();
  for(const expected of ['值班人：蕾娜','交接.txt · 第 2 行','交付.log · 第 1 行','采购.md · 第 1 行','状态：有多处匹配','原文值不一致','交接.txt · 第 3 行','交付.log · 第 2 行','折扣：未找到精确匹配'])assert(text.includes(expected),expected);
  const download=page.waitForEvent('download');
  await page.getByRole('link',{name:'下载结果与来源（Markdown）'}).click();
  const item=await download;assert.equal(await item.failure(),null);
  assert(readFileSync(await item.path(),'utf8').includes(text));assert.equal(item.suggestedFilename(),'workbench-result.md');
  for(const width of [320,390,430,1280]){
    await page.setViewportSize({width,height:760});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'horizontal overflow at '+width);
  }
  // Direct question through the same composer. No template button or model.
  await page.getByRole('button',{name:'＋ 新任务'}).click();
  await prompt.fill('附件里的「值班人」、「状态」和「折扣」分别是什么？请注明出处。');
  await page.getByLabel('预计文件数（可选）').fill('3');
  await page.getByRole('button',{name:'创建任务'}).click();
  await page.locator('#picker:enabled').waitFor();
  await picker.setInputFiles([{...files[0],buffer:Buffer.from('值班人：伊凡\n状态：初稿')},...files.slice(1)]);
  await page.getByRole('button',{name:'添加所选文件'}).click();
  await page.locator('#result').filter({hasText:'值班人：伊凡'}).waitFor();
  const quoted=await page.locator('#result').textContent();
  for(const expected of ['状态：有多处匹配','原文值不一致','交接.txt · 第 2 行','交付.log · 第 2 行','折扣：未找到精确匹配'])assert(quoted.includes(expected),expected);
  assert(!quoted.includes('初稿')&&!quoted.includes('第二份'));
  assert(req.every(url=>url.startsWith(origin+'/')));assert.deepEqual(errors,[]);
  console.log('Chromium: literal command and direct question → split upload of 3 synthetic files → found/ambiguous/absent → exact downloadable citations; no external requests.');
 }finally{
  python.stdin.end('STOP\n');if(browser)await browser.close();
  assert.equal(await exit,0,'Python fixture failure');
 }
})().catch(error=>{console.error(error);process.exitCode=1});
