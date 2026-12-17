/* Optional browser check: real bundled page, synthetic loopback JSON service only.
 * Run with installed Playwright: node test_chat_proposals_web.cjs
 * Set PLAYWRIGHT_CHROMIUM_EXECUTABLE if using an existing Chromium binary. */
'use strict';
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {createServer} = require('node:http');
const {join} = require('node:path');
const {chromium} = require('playwright');

const html = readFileSync(join(__dirname, 'assistant_web.html'), 'utf8');
const hash = tag => createHash('sha256').update(html.match(new RegExp('<'+tag+'>([\\s\\S]*?)</'+tag+'>'))[1]).digest('base64');
const base = '/api/assistant';
const threads = [{id:'alpha',title:'合成会话 A'},{id:'beta',title:'合成会话 B'}];
const conversations = {alpha:[],beta:[]}, ledger = {alpha:[],beta:[]};
const approvals=[], chat=[], probes=[];
let enabled = true, serial = 0, slowThread = '';
const A = '核对三个合成附件', B = '检查本机验收结果';

const send = (response,data,status=200) => {
  response.writeHead(status, {'Content-Type':'application/json'});
  response.end(JSON.stringify(data));
};
const service = createServer(async (req,res) => {
  try {
    if (req.method==='GET'&&req.url==='/assistant') {
      res.writeHead(200,{
        'Content-Type':'text/html; charset=utf-8',
        'Content-Security-Policy':"default-src 'none'; connect-src 'self'; script-src 'sha256-"+hash('script')+"'; style-src 'sha256-"+hash('style')+"'; form-action 'none'"
      });return res.end(html);
    }
    if(req.method==='GET'&&req.url===base) {
      return send(res,{threads,model_enabled:false,chat_proposals_enabled:enabled});
    }
    const route=/^\/api\/assistant\/threads\/(alpha|beta)(\/proposals)?$/.exec(req.url);
    if(!route)return send(res,{error:'fixture route missing'},404);
    const id=route[1], isProposal=Boolean(route[2]);
    if(req.method==='GET'){
      if(isProposal&&slowThread===id)await new Promise(resolve=>setTimeout(resolve,350));
      return send(res,isProposal?{proposals:ledger[id]}:{messages:conversations[id]});
    }
    const chunks=[];for await(const part of req)chunks.push(part);
    const payload=JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!isProposal) {
      chat.push({id,...payload});
      conversations[id].push({role:'user',text:payload.text},{role:'assistant',text:'合成对话回复'});
      return send(res,{messages:conversations[id]});
    }
    if(payload.decision){
      const row=ledger[id].find(item=>item.id===payload.id);
      if(!row||row.state!=='pending')return send(res,{error:'不可决定此提议'},400);
      approvals.push({thread:id,...payload});
      const approved=payload.decision==='approve';
      const target=approved?createHash('sha256').update('target:'+row.id).digest('hex').slice(0,32):null;
      row.state=approved?'approved':'rejected';
      row.receipt={id:createHash('sha256').update('receipt:'+row.id).digest('base64url'),
        state:row.state,decided_at:'2027-01-12T04:00:00+00:00',
        target_kind:approved?row.kind:null,target_id:target,
        reminder_id:approved&&row.kind==='reminder'?target:null};
      return send(res,{status:'decided',proposal:row});
    }
    probes.push({id,...payload});
    if(payload.text==='明天提醒我看结果'){
      return send(res,{status:'clarify',reason:'date_time_required',message:'请说一下具体几点。'});
    }
    if(payload.text.includes(A)&&payload.timezone!=='+08:00'){
      return send(res,{status:'clarify',reason:'invalid_timezone',message:'本机不能读取这个设备时区，请明确填写偏移。'});
    }
    if(!payload.text.includes(A)&&!payload.text.includes(B))return send(res,{status:'abstain'});
    const follow=payload.text.includes(B);
    const item={id:'fixture-'+ ++serial, state:'pending',kind:follow?'followup':'reminder',
      thread_id:id,message_id:serial.toString(16).padStart(32,'0'),
      created_at:'2027-01-12T03:00:00+00:00',expires_at:'2027-01-12T07:00:00+00:00',receipt:null,
      payload:follow?{text:'个人助理验收',next_step:B}:{text:A,due_at:'2027-01-12T07:00:00+00:00'},
      preview_local_time:follow?null:'2027-01-12T15:00:00+08:00'};
    conversations[id].push({role:'user',text:payload.text});
    ledger[id].push(item);
    return send(res,{status:'proposal',proposal:item});
  }catch(error){send(res,{error:'fixture failure'},500)}
});

(async()=>{
  await new Promise(resolve=>service.listen(0,'127.0.0.1',resolve));
  const url='http://127.0.0.1:'+service.address().port+'/assistant';
  let browser;
  try{
    browser=await chromium.launch({
      executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,
      args:['--no-sandbox'],
    });
    const context=await browser.newContext({timezoneId:'Asia/Shanghai',viewport:{width:390,height:760}});
    const page=await context.newPage(), errors=[];
    page.on('pageerror',e=>errors.push(String(e)));
    await page.goto(url);
    const prompt=page.getByRole('textbox',{name:'发消息'}), tray=page.locator('#proposalTray');
    const form=page.locator('#send');
    const submit=async text=>{await prompt.fill(text);await form.click()};
    await submit('普通合成问候');
    await page.getByText('合成对话回复',{exact:true}).waitFor();
    assert.deepEqual(probes[0],{id:'alpha',text:'普通合成问候',timezone:'Asia/Shanghai'});
    assert.equal(chat.length,1);

    await submit('明天提醒我看结果');
    await page.getByText('请说一下具体几点。',{exact:true}).waitFor();
    assert.equal(await prompt.inputValue(),'明天提醒我看结果');
    assert.equal(chat.length,1);
    await page.getByRole('button',{name:'仅发为对话'}).click();
    await page.waitForFunction(()=>document.getElementById('prompt').value==='');
    assert.equal(chat.length,2);
    assert.equal(probes.length,2);

    const reminder='明天下午三点提醒我'+A;
    await submit(reminder);
    await page.getByText('本机不能读取这个设备时区，请明确填写偏移。',{exact:true}).waitFor();
    assert.equal(await prompt.inputValue(),reminder);
    assert.equal(await page.locator('#proposalZone').getAttribute('open'),'');
    const offset=page.getByRole('textbox',{name:'固定时区偏移'});
    await offset.fill('+25:00');await page.getByRole('button',{name:'使用此偏移'}).click();
    await page.getByText('请输入 ±HH:MM，例如 +08:00。',{exact:true}).waitFor();
    assert.equal(probes.length,3);
    await offset.fill('+08:00');await page.getByRole('button',{name:'使用此偏移'}).click();
    await page.getByText('本机提议时区 · 固定 +08:00',{exact:true}).waitFor();
    assert.equal(probes.length,3,'applying timezone must not submit the proposal');
    await form.click();
    await tray.getByText(A,{exact:true}).waitFor();
    await tray.getByText('2027-01-12 15:00:00+08:00',{exact:true}).waitFor();
    await tray.getByText('2027-01-12 07:00:00 UTC',{exact:true}).waitFor();
    assert.equal(probes[3].timezone,'+08:00');
    assert.equal(approvals.length,0,'no decision is implied by preparing or displaying');
    assert.equal(chat.length,2,'proposal did not become a normal model request');

    await page.reload();
    await tray.getByText(A,{exact:true}).waitFor();
    await page.getByText('本机提议时区 · 固定 +08:00',{exact:true}).waitFor();
    await page.getByRole('button',{name:'合成会话 B'}).click();
    await tray.waitFor({state:'hidden'});
    await submit('记个跟进：个人助理验收；下一步：'+B);
    await tray.getByText(B,{exact:true}).waitFor();
    assert.equal(probes[4].timezone,'+08:00','the explicitly chosen fixed offset should survive reload');
    assert.equal(await tray.getByText(A,{exact:true}).count(),0);
    await tray.getByText('不设置提醒',{exact:true}).waitFor();
    await tray.getByRole('button',{name:'拒绝提议'}).click();
    await tray.getByText('已拒绝',{exact:true}).waitFor();
    assert.equal(approvals[0].thread,'beta');
    assert.equal(approvals[0].decision,'reject');

    // Return a stale response after switching away; it must never repopulate B.
    slowThread='alpha';
    const stale=page.waitForResponse(r=>r.request().method()==='GET'&&r.url().endsWith('/alpha/proposals'));
    await page.getByRole('button',{name:'合成会话 A'}).click();
    await page.getByRole('button',{name:'合成会话 B'}).click();
    await stale;
    assert.equal(await tray.getByText(A,{exact:true}).count(),0);
    slowThread='';
    await page.getByRole('button',{name:'合成会话 A'}).click();
    await tray.getByText(A,{exact:true}).waitFor();
    await tray.getByRole('button',{name:'确认创建提醒'}).click();
    await tray.getByText('已创建提醒 · 回执已保存',{exact:true}).waitFor();
    assert.deepEqual(approvals.map(r=>[r.thread,r.decision]),[['beta','reject'],['alpha','approve']]);
    assert.equal(await tray.getByRole('button',{name:'确认创建提醒'}).count(),0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);

    await page.locator('#proposalZone summary').click();
    await page.getByRole('button',{name:'恢复设备时区'}).click();
    await page.getByText('本机提议时区 · Asia/Shanghai',{exact:true}).waitFor();
    const offsetKey='dottttt.assistant.proposal.fixed-offset.v1';
    assert.equal(await page.evaluate(k=>localStorage.getItem(k),offsetKey),null);
    await page.evaluate(k=>localStorage.setItem(k,'+25:00'),offsetKey);
    await page.reload();
    await page.getByText('本机提议时区 · Asia/Shanghai',{exact:true}).waitFor();

    // Old backend: the feature flag is off; no proposal preflight at all.
    enabled=false;
    await page.reload();
    await submit('旧版普通对话');
    await page.getByText('旧版普通对话',{exact:true}).waitFor();
    assert.equal(probes.length,5);
    assert.equal(chat.length,3);
    await tray.waitFor({state:'hidden'});
    assert.deepEqual(errors,[]);
    console.log('Browser checks passed: abstain, clarify, time-zone override persistence and validation, exact preview, reload, thread isolation, explicit decisions, old-backend compatibility.');
  }finally{
    if(browser)await browser.close();
    await new Promise(resolve=>service.close(resolve));
  }
})().catch(error=>{console.error(error);process.exitCode=1});
