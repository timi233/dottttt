// Source-only, explicitly mounted direct enrolled trial. The controller
// keeps exact one-turn state; a native separately approved permit is required.
import {createEnrolledTextTurn} from './mobile_enrolled_text_turn.mjs';

const MAX=8192,TTL=120000;
const tick=()=>({w:Date.now(),m:performance.now()});
function deadline(observed,started){
  const stamp=observed?.date;
  const at=typeof stamp==='string'&&stamp.length===29?Date.parse(stamp):NaN;
  const expires=observed?.body?.expires_at;
  if(!Number.isFinite(at)||new Date(at).toUTCString()!==stamp||!Number.isSafeInteger(expires))return null;
  const span=expires*1000-at;
  if(!(span>1000&&span<=TTL))return null;
  return {w:started.w+span-1000,m:started.m+span-1000,floor:started};
}
async function receive(command,signal){
  const r=await fetch(command.url,{...command.options,signal,referrerPolicy:'strict-origin'});
  const len=r.headers.get('Content-Length')??'';
  if(r.status!==200||r.type!=='basic'||r.url!==command.url||
      r.headers.get('Cache-Control')!=='no-store'||r.headers.get('Content-Type')!=='application/json'||
      !/^[1-9][0-9]{0,3}$/.test(len)||Number(len)>MAX)return null;
  const bytes=await r.arrayBuffer();
  if(bytes.byteLength!==Number(len))return null;
  return {url:r.url,status:r.status,date:r.headers.get('Date'),
    body:JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes))};
}

export function createEnrolledTextPanel(config){
  const origin=config?.trustedOrigin;
  if(!window.isSecureContext||location.href!==origin+'/mobile/enrolled/pair/'||
      document.documentElement.dataset.enrolledText!=='on')return null;
  const turn=createEnrolledTextTurn(config);
  if(!turn)return null;
  const scope=turn.scope,$=id=>document.getElementById(id);
  const box=$('enrolled-text'), permit=$('text-permit'), compose=$('text-composer');
  let input=$('text-draft');
  const send=$('text-send'),read=$('text-read'),status=$('text-status'),answer=$('text-answer'),reply=$('text-reply');
  let job=null, timer=0,limit=null,retired=false,sent=false,invalid=false,composing=false;
  let repaintScope,again=false,unsentExpired=false,editorGrant=null,unsentCleared=false,editorActive=false;
  // Keep only local selector fences, never draft/answer text. A bounded
  // lifetime cannot resurrect any expired unsubmitted editor's selector.
  const expiredEditors=new Set(),MAX_EXPIRED_EDITORS=32;
  const next=$('text-next');
  const eligible=()=>scope.pairing.view().paired&&!document.hidden;
  function left(){
    if(!limit)return 0;
    const now=tick();
    if(now.w<limit.floor.w||now.m<limit.floor.m)return 0;
    limit.floor=now;
    return Math.min(limit.w-now.w,limit.m-now.m);
  }
  function cancel(){
    const task=job;job=null;
    if(task){clearTimeout(task.timer);task.abort.abort();}
    clearTimeout(timer);if(!sent&&input.value)unsentCleared=true;
    input.value='';invalid=composing=false;
    if(!sent)limit=null;
    turn.suspend();
  }
  function closeExpired(){
    if(!sent&&editorGrant){
      expiredEditors.add(editorGrant);editorGrant=null;
      unsentExpired=true;
    }
    retired=sent||expiredEditors.size>=MAX_EXPIRED_EDITORS;
    cancel();limit=null;
    // The parent draws only local scope metadata, not a network probe.
    if(!retired&&repaintScope)queueMicrotask(repaintScope);
  }
  function paint(){
    clearTimeout(timer);
    if(limit&&left()<=0)closeExpired();
    const sv=scope.view(),v=turn.view(),shown=eligible();
    const live=limit&&left()>0&&!retired;
    const blocked=!!job||sv.state==='checking'||!shown||retired;
    box.hidden=!shown;
    if(shown)$('paired-explain').textContent='配对本身不会共享会话、历史或文件。手机发一条文字须在电脑另行批准。';
    permit.hidden=retired||!(v.canProbe||v.phase==='permission_check');
    permit.disabled=blocked||!v.canProbe;
    compose.hidden=!shown||!live||!v.showComposer;
    const editing=!compose.hidden;
    if(editing!==editorActive)replaceInput(editing);
    input.disabled=!editing;
    if(!editing){input.value='';invalid=composing=false;}
    else if(!invalid&&!composing&&input.value!==v.draft)input.value=v.draft;
    send.disabled=blocked||compose.hidden||invalid||composing||!v.canSend||input.value!==v.draft;
    read.hidden=!live||!(v.canRead||v.phase==='checking');
    read.disabled=blocked||!v.canRead;
    next.hidden=!shown||!v.canNext;
    next.disabled=next.hidden||!!job||sv.state==='checking';
    answer.hidden=!shown||!live||!v.reply;
    reply.textContent=answer.hidden?'':v.reply;
    const msg=retired?'本次文字许可已到期。原文与回复已清除，请在电脑核对。'
      :v.canNext&&!v.reply?'上一条回复此前已收到。原文与回复已清除；可结束这条，待电脑单独允许后继续。'
      :unsentExpired&&['locked','permission_unknown'].includes(v.phase)?
        '本次文字许可已到期，原稿已清除且未提交。请在电脑重新批准，再检查电脑分享。'
      :unsentCleared&&['locked','permission_unknown'].includes(v.phase)?
        '本次草稿未提交，已清除。请重新核对电脑分享和文字许可，再输入要发送的文字。'
      :again&&v.phase==='locked'?'上一条已结束。请在电脑撤回上一条的许可、允许下一条，再点「检查电脑分享」。'
      :invalid?'文字过长或包含无效字符，请调整后再发送。':v.message;
    if(status.textContent!==msg)status.textContent=msg;
    const ms=Math.min(live?left():Infinity,v.validForMs>0?v.validForMs:Infinity);
    if(shown&&Number.isFinite(ms))timer=setTimeout(paint,Math.max(1,Math.ceil(ms)));
  }
  async function take(command,task,kind){
    const got=await receive(command,task.abort.signal);
    const body=got?.body;
    if(kind!=='read'||body?.state!=='complete'||typeof body.text!=='string')return got;
    const id=JSON.parse(command.options.body).operation_id;
    if(body.operation_id!==id||Object.keys(body).length!==3||
        job!==task||task.abort.signal.aborted||!eligible()||left()<=0)return null;
    // One explicit read owns this bounded final metadata check. No polling,
    // SEND, new permit or TTL renewal; a changed/withdrawn scope wins.
    const verify=await receive({url:command.url,options:{...command.options,body:'{}'}},task.abort.signal);
    const state=verify?.body;
    return state?.state==='complete'&&state.operation_id===id&&Object.keys(state).length===2?got:null;
  }
  function run(command,kind){
    if(!command)return paint();
    const task={abort:new AbortController(),timer:0};
    job=task;
    const started=tick();
    if(kind==='send')sent=true;
    paint();
    const done=got=>{
      if(job!==task)return;
      clearTimeout(task.timer);job=null;
      if(!eligible()){cancel();paint();return;}
      if(kind==='permit'){
        // The reviewed server Date supplies an additional conservative
        // display/dispatch cutoff; it cannot create native send authority.
        if(expiredEditors.has(got?.body?.grant))got=null;
        const next=got?.body?.state==='send_ready'?deadline(got,started):null;
        limit=next;
        if(got?.body?.state==='send_ready'&&(!next||left()<=0))got=null;
      }else if(!limit||left()<=0){closeExpired();paint();return;}
      turn.complete(command.ref,got);
      if(kind==='permit'){
        if(turn.view().showComposer){editorGrant=got.body.grant;unsentExpired=unsentCleared=false;}
        else {limit=null;editorGrant=null;}
      }
      paint();
    };
    task.timer=setTimeout(()=>{task.abort.abort();done(null);},command.timeoutMs);
    Promise.resolve().then(()=>job===task&&eligible()?take(command,task,kind):null).then(done,()=>done(null));
  }
  function ready(event){
    return event.isTrusted&&!job&&!retired&&eligible()&&scope.view().state!=='checking';
  }
  next.addEventListener('click',event=>{
    if(!event.isTrusted||job||!eligible()||scope.view().state==='checking'||!turn.next({requested:true}))return;
    sent=retired=false;limit=editorGrant=null;again=true;
    repaintScope();
    $('check-scope').focus();
  });
  permit.addEventListener('click',event=>{
    if(ready(event))run(turn.probe({requested:true}),'permit');
  });
  function bindInput(node){
    const current=()=>{if(node===input&&editorActive&&!compose.hidden)return true;node.value='';return false;};
    node.addEventListener('compositionstart',()=>{if(current()){composing=true;paint();}});
    node.addEventListener('compositionend',()=>{
      if(!current())return;
      composing=false;invalid=!turn.writeDraft(node.value);paint();
    });
    node.addEventListener('input',()=>{
      if(!current())return;
      if(!composing)invalid=!turn.writeDraft(node.value);
      paint();
    });
  }
  function replaceInput(editing){
    // Each permission's visible editor owns a separate native DOM lifetime.
    // A delayed IME event targeting a retired node cannot write or unblock
    // the current editor. Keep no prior text, including uncommitted preedit.
    const old=input;
    if(!editing&&!sent&&old.value)unsentCleared=true;
    old.value='';old.disabled=true;
    input=old.cloneNode(false);input.value='';input.disabled=!editing;
    editorActive=editing;invalid=composing=false;
    old.replaceWith(input);bindInput(input);
  }
  bindInput(input);
  send.addEventListener('click',event=>{
    if(ready(event)&&limit&&left()>0&&!invalid&&!composing&&input.value===turn.view().draft)
      run(turn.send({requested:true}),'send');
    else paint();
  });
  read.addEventListener('click',event=>{
    if(ready(event)&&limit&&left()>0)run(turn.read({requested:true}),'read');
    else paint();
  });
  paint();
  return {scope,paint,cancel,busy:()=>!!job,onPrepare:f=>{repaintScope=f;}};
}
