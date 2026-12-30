// Actual served composer JavaScript against a disposable HTTP/SQLite service.
// DOM/focus and response loss are controlled here; this is not browser QA.
'use strict';
const assert=require('node:assert/strict');
const {webcrypto}=require('node:crypto');
const vm=require('node:vm');
const [port,A,B]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port,base='/api/assistant';
const turns=id=>base+'/threads/'+id+'/turns';
const endpoint=path=>fetch(origin+path).then(res=>{assert(res.ok);return res.json()});
const users=async id=>(await endpoint(base+'/threads/'+id)).messages.filter(x=>x.role==='user').map(x=>x.text);
const releaseGate=()=>{
 let entered,release;
 const ready=new Promise(done=>{entered=done}),unblock=new Promise(done=>{release=done});
 return {ready,release,async hold(){entered();await unblock}};
};

(async()=>{
 const html=await (await fetch(origin+'/assistant')).text();
 const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
 new vm.Script(script);
 const segment=(a,b)=>{
  const start=script.indexOf(a),end=script.indexOf(b,start+a.length);
  assert(start>=0&&end>start);return script.slice(start,end);
 };
 const product=[
  // The composer input/selection path shares the actual proposal state
  // and preview-invalidation helpers; don't supply no-op invalidation.
  segment('const offsetKey=', 'let trackedRows='),
  segment('const currentZone=', 'function setZoneLabel('),
  segment('function chatOnlyMatches(', 'function proposalValid('),
  segment('const trackedPath=', 'const linkedTaskState='),
  segment('let unboundDraft=null;', 'const CHAT_FILES_MAX='),
  // Include the real transient selection feedback and draft lookup used by renderChatFiles.
  segment('let rejectedChatSelection=', 'const initialAttach'),
  segment('const trackedLabels=', 'const deciding='),
  // Include the actual paste-limit status helper and its input/paste listeners:
  // switching composer destinations retires that local warning.
  segment('function clearPromptPasteStatus(){', "$('prompt').addEventListener('compositionstart'"),
  segment('async function api(', 'let memoryLookupVersion'),
  segment('function paintEmptyHistory(', 'function msgList('),
  // This fixture starts with an ordinary selected conversation and no atomic
  // first-send witness. Extract the real shared declaration/guard.
  segment('let firstOfflinePending=null;', 'const firstRoute='),
  segment('function firstOfflineBlocked(){', 'function paintFirstOffline('),
  segment('function moveChatComposer(', 'function validResume('),
  segment('let failedHistory=null;', 'function drawThreads('),
  segment('function showSavedTurn(', 'const decision='),
  segment('function clearSeparateText(', "$('applyOffset').onclick"),
 ].join('\n');
 const document={activeElement:null};
 const nodes=new Map(),wire=[];
 const $=id=>{
  // Native EventTarget supplies real listener registration and dispatch for
  // the extracted composer. IDL handlers remain explicit fixture calls.
  if(!nodes.has(id))nodes.set(id,Object.assign(new EventTarget(),{value:'',textContent:'',disabled:false,readOnly:false,hidden:false,
   focus(){document.activeElement=this},setAttribute(k,v){this[k]=v},removeAttribute(k){delete this[k]},
   contains(element){return element===this||((element===$('chatSeparateText')||element===$('chatSeparateSend'))&&id==='chatSeparatePane')},
   replaceChildren(){},append(){}}));
  return nodes.get(id);
 };
 // msgList below records rows rather than mounting bubbles. Its DOM has no incoming bookmark.
 $('messages').querySelector=selector=>{assert.equal(selector,'[data-incoming-start]');return null};
 for(const id of ['chatSeparatePane','chatSeparateOpen','chatSeparateSend','chatSeparateClose','chatSeparateText'])
  assert(html.includes('id="'+id+'"'));
 const state=await endpoint(base),notes=[],go=releaseGate();
 let firstUpload=true,turnFault=null,heldStatus=null,loseStatus=false,history;
 const host={state:{ready:true,...state},document,$,say:s=>notes.push(s),AbortController,setTimeout,clearTimeout,
  base,idOf:r=>r.id,threadTitle:r=>r.title,active:A,sending:false,threadBusy:false,proposals:[],parkedComposer:new Map(),
  renderedFiles:'',separateEditor:null,resumeDraft:null,resumePicker:null,filePickerThread:null,fileWork:null,
  chatFileDrafts:new Map(),unacknowledgedTurns:new Map(),checkingTurnReceipt:null,historyVersion:0,
  promptComposing:false,attachBusy:false,deviceZone:'UTC',localStorage:{getItem:()=>null},uncheckedProposals:new Map(),
  CHAT_FILES_MAX:8,CHAT_FILE_BYTES:256*1024,crypto:{randomUUID:()=>webcrypto.randomUUID(),subtle:webcrypto.subtle},btoa,
  paintTracked(){},paintProposals(){},draw:()=>host.renderChatFiles(),loadLinkedTasks(){},loadTracked(){},loadProposals(){},
  confirm:()=>true,localActive(){},resetTracked(){},resetLinkedTasks(){},messageKey:'',renderKey:'',failedHistory:null,renderedHistory:null,
  // Each rendered element owns a dataset, including the per-file move buttons.
  tag:()=>({dataset:Object.create(null),append(){},setAttribute(){}}),msgList(rows){
   history=rows;
   host.renderedHistory={messages:rows,thread:host.active};
   host.messageKey='painted';
  },
  fetch:async(path,opts)=>{
   const method=opts?.method??'GET';
   const payload=opts?.body?JSON.parse(opts.body):null;
   wire.push({path,method,payload});
   const fault=method==='POST'&&path===turns(A)?turnFault:null;
   if(fault)turnFault=null;
   if(fault==='before')throw Error('controlled transport loss before typed request');
   const statusRoute=method==='GET'&&path.startsWith(turns(A)+'/');
   if(statusRoute&&loseStatus)throw Error('controlled status transport loss');
   const res=await fetch(origin+path,{...opts,headers:{...opts?.headers,Origin:origin}});
   if(method==='POST'&&path.endsWith('/files')&&payload.event_id.endsWith(':1')&&firstUpload){
    firstUpload=false;assert.equal(res.status,200);await go.hold();throw Error('second source was saved; response lost');
   }
   if(fault==='after'){assert.equal(res.status,200);throw Error('typed save succeeded; response lost')}
   if(fault?.hold){assert.equal(res.status,200);await fault.hold()}
   if(statusRoute&&heldStatus){
    const hold=heldStatus;heldStatus=null;await hold.hold();
   }
   return res;
  },
 };
 vm.createContext(host);vm.runInContext(product,host);host.resetProposals(A);
 const prompt=$('prompt'),plain=$('chatSeparateText'),open=$('chatSeparateOpen'),send=$('chatSeparateSend');
 const primary='每份附件的负责人是谁？';
 const chosen=['甲','乙','丙'].map(value=>{
  const bytes=Buffer.from('负责人：'+value+'\n');
  return {name:'same.txt',size:bytes.length,lastModified:0,arrayBuffer:async()=>Uint8Array.from(bytes).buffer};
 });
 host.chatFileDrafts.set(A,{thread:A,files:chosen,text:primary,note:'',attempt:null});
 prompt.value=primary;host.renderChatFiles();
 assert(open.hidden);open.onclick();assert.equal(host.separateEditor,null);
 const upload=host.submitChatFiles();
 await go.ready;
 assert(open.disabled);open.onclick();assert.equal(host.separateEditor,null);
 go.release();await upload;
 const draft=host.chatFileDrafts.get(A),attempt=draft.attempt;
 const before=await endpoint('/api/tasks/'+attempt.batch);
 assert.equal(before.ready,2);assert.equal(attempt.next,1);
 assert.equal(prompt.value,primary);assert(prompt.readOnly);assert(!open.disabled&&!open.hidden);
 const attachmentPosts=wire.filter(r=>r.method==='POST').length;
 function prepare(text){
  open.onclick();assert.equal(plain.value,'');assert.equal(document.activeElement,plain);
  plain.value=text;plain.oninput();assert(!send.disabled);
 }
 const unsent='  只留在原批次的独立文字\n保留换行  ';
 prepare(unsent);
 const field=$('chatRelationPlanEntity');field.setAttribute('aria-invalid','true');
 const pasteStatus=$('promptPasteStatus');pasteStatus.textContent='未粘贴：合成旧会话提示';
 await host.select(B);assert(!Object.hasOwn(field,'aria-invalid'),'old validation must retire on conversation switch');
 assert.equal(pasteStatus.textContent,'','old paste warning must retire on conversation switch');
 assert.equal(plain.value,'');assert(open.hidden);assert.equal(prompt.value,'');
 // Deliberately seed a valid, read-only preview in the other independent
 // composer, then exercise the exact served input listener. This controlled
 // fixture is not a scheduling API invocation or installed browser proof.
 const generation=()=>vm.runInContext('recurrenceDraftGeneration',host);
 prompt.value='每周五15:30提醒我核对清单';
 host.proposalHint('合成周期提醒预览，未安排', {thread:B,raw:prompt.value,zone:'UTC',
  epoch:state.memory_create_epoch,generation:generation()},
  {text:'核对清单',zone:'UTC',minute:'15:30',weekday:4});
 assert.equal($('recurringPrefill').hidden,false);
 assert.equal(vm.runInContext('recurringChatReview.spec.minute',host),'15:30');
 const beforeEdit=generation();
 pasteStatus.textContent='未粘贴：合成当前会话提示';
 prompt.value='同名 B 的独立主草稿';prompt.dispatchEvent(new Event('input'));
 assert.equal(pasteStatus.textContent,'','ordinary input must retire the paste warning');
 assert.equal(generation(),beforeEdit+1);
 assert.equal(vm.runInContext('recurringChatReview',host),null);
 assert.equal($('recurringPrefill').hidden,true);
 assert.equal(wire.filter(r=>r.method==='POST').length,attachmentPosts);
 await host.select(A);assert.equal(prompt.value,primary);
 assert.equal(host.separateEditor,null);assert.equal(plain.value,'');
 assert.equal(open.textContent,'继续写独立文字…');
 open.onclick();assert.equal(plain.value,unsent,'unsent independent draft must survive an A/B/A switch');
 assert.match($('chatSeparateStatus').textContent,/未发送/);
 assert.equal(prompt.value,primary);assert(!plain.readOnly&&!send.disabled);
 assert.equal(wire.filter(r=>r.method==='POST').length,attachmentPosts);
 assert.deepEqual(await users(A),[]);assert.deepEqual(await users(B),[]);
 assert.deepEqual(await endpoint('/api/tasks/'+attempt.batch),before);
 $('chatSeparateClose').onclick();
 await host.select(B);assert.equal(prompt.value,'同名 B 的独立主草稿');
 await host.select(A);
 prepare('取消这条另发的文字');
 $('chatSeparateClose').onclick();assert.equal(plain.value,'');
 assert.equal(wire.filter(r=>r.method==='POST').length,attachmentPosts);
 assert.equal(prompt.value,primary);

 prepare(primary);
 const paused=releaseGate();turnFault=paused;
 const writing=send.onclick();await paused.ready;
 assert(send.disabled&&$('chatRetryFiles').disabled&&$('chatDiscardFiles').disabled);
 await host.submitChatFiles(true);
 await host.select(B);assert.equal(host.active,A);
 paused.release();await writing;assert.equal(prompt.value,primary);
 assert(notes.some(s=>s.includes('独立文字已保存。本次没有补传附件。')));
 assert.deepEqual(await users(A),[primary]);assert.deepEqual(await users(B),[]);
 assert.equal(history.filter(x=>x.text===primary).length,1);

 prepare('已保存但未收到这一次回执');
 turnFault='after';
 loseStatus=true;await send.onclick();loseStatus=false;
 const unresolved=host.unacknowledgedTurns.get(A);
 assert(unresolved?.separate&&unresolved?.unverified);
 const stale=releaseGate();heldStatus=stale;
 const lookup=$('checkTurnReceipt').onclick();await stale.ready;
 assert(open.disabled);
 await host.select(B);prompt.value='另外一个同名会话的草稿';prompt.dispatchEvent(new Event('input'));
 assert.equal(plain.value,'');
 await host.select(A);stale.release();await lookup;
 assert.equal(host.unacknowledgedTurns.get(A),unresolved);
 assert.equal(prompt.value,primary);assert(prompt.readOnly);
 await $('checkTurnReceipt').onclick();
 assert(notes.some(s=>s.includes('独立文字已经保存，无需重发。本次没有补传附件。')));
 assert.equal(host.unacknowledgedTurns.get(A),undefined);
 assert.equal(prompt.value,primary);

 prepare('先读失败，再明确重试同一条');
 turnFault='before';await send.onclick();
 const missed=host.unacknowledgedTurns.get(A);
 assert(missed?.separate&&missed.unverified);
 open.onclick();assert(plain.readOnly);assert.equal(plain.value,missed.raw);
 plain.value='不得换成其他消息';
 await send.onclick();assert.equal(host.unacknowledgedTurns.get(A),missed);
 plain.value=missed.raw;
 await send.onclick();assert.equal(host.unacknowledgedTurns.get(A),undefined);
 const sent=wire.filter(r=>r.method==='POST').slice(attachmentPosts);
 assert.deepEqual(sent.map(x=>x.path),Array(4).fill(turns(A)));
 assert.deepEqual(sent.slice(-2).map(x=>x.payload),Array(2).fill({id:missed.id,text:missed.text}));
 assert.equal(new Set(sent.map(x=>x.payload.id)).size,3);
 assert.deepEqual(await users(A),[primary,unresolved.text,missed.text]);
 assert.deepEqual(await users(B),[]);
 assert.equal(host.chatFileDrafts.get(A),draft);assert.equal(draft.attempt,attempt);
 assert.equal(attempt.next,1);assert.equal(prompt.value,primary);
 assert.deepEqual(await endpoint('/api/tasks/'+attempt.batch),before);
 assert.equal((await endpoint('/api/tasks')).tasks.length,1);
 assert.deepEqual((await endpoint(base+'/threads/'+B+'/task-links')).tasks,[]);
 await host.select(B);assert.equal(prompt.value,'另外一个同名会话的草稿');
 await host.select(A);host.state.turn_resume_enabled=false;host.renderChatFiles();
 assert(open.disabled&&open.hidden);open.onclick();assert.equal(host.separateEditor,null);
 // Discard a parked draft with its batch. Same files, instruction and title
 // for a new real batch must not restore text from the first attempt.
 host.state.turn_resume_enabled=true;host.renderChatFiles();
 prepare('不能跟随重建的批次');await host.select(B);await host.select(A);
 assert.equal(open.textContent,'继续写独立文字…');
 $('chatDiscardFiles').onclick();assert.equal(host.chatFileDrafts.get(A),undefined);
 host.chatFileDrafts.set(A,{thread:A,files:chosen,text:primary,note:'',attempt:null});
 firstUpload=true;prompt.value=primary;await host.submitChatFiles();
 const next=host.chatFileDrafts.get(A).attempt;
 assert.notEqual(next.batch,attempt.batch);assert.notEqual(next.manifest.request_id,attempt.manifest.request_id);
 assert.equal((await endpoint('/api/tasks/'+next.batch)).ready,2);
 assert.equal(open.textContent,'另发文字…');open.onclick();assert.equal(plain.value,'');
 assert.deepEqual(await users(A),[primary,unresolved.text,missed.text]);assert.deepEqual(await users(B),[]);
 console.log('4 text attempts: 3 saved turns; original 2/3 sources, manifest, thread and draft unchanged; stale read refused.');
})().catch(e=>{console.error(e);process.exitCode=1});
