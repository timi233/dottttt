/* Desktop-origin reviewed enrolled presenter only: no coordinator JS, relay,
 * model context, attachments, SEND, URL credentials or browser persistence. */
const BOOT = '/api/mobile/enrolled/history/bootstrap';
const READ = '/api/mobile/enrolled/history/read';
const BOOT_HEADER = 'x-dot-enrolled-history-bootstrap';
const READ_HEADER = 'x-dot-enrolled-history-proof';
const THREAD = /^[a-f0-9]{32}$/, HEX = /^[a-f0-9]{64}$/;
const MAX_BOOT = 512, MAX_READ = 14 * 1024;
const MAX_TTL = 120000, LEASE = 5000, RECHECK = 1700;
const IDLE = '只读电脑单独批准时的最近文字，最多 6 条。不会发送消息或带入模型。';
const UNAVAILABLE = '未能确认阅读授权，记录已清除。请重新查看；仍失败再核对连接和电脑授权。';
const CHANGED = '阅读范围已变更或本次核验到期，记录已清除。请重新查看。';

const shape = (value, names) => value !== null && typeof value === 'object' &&
  Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value,name));
const string = (value,pattern) => typeof value === 'string' && pattern.test(value);
const clock = () => ({wall:Date.now(),mono:performance.now()});
function left(grant) {
  const now=clock();
  if (now.wall < grant.floorWall || now.mono < grant.floorMono) return 0;
  grant.floorWall=now.wall;grant.floorMono=now.mono;
  return Math.min(grant.untilWall-now.wall,grant.untilMono-now.mono);
}
function readGrant(value, serverDate, started) {
  if (!shape(value,['thread_id','history_scope','history_proof','expires_at'])
      || !string(value.thread_id,THREAD) || !string(value.history_scope,HEX)
      || !string(value.history_proof,HEX) || value.history_scope === value.history_proof
      || !Number.isSafeInteger(value.expires_at)) return null;
  // Exact Date from the reviewed desktop response; use the earlier of the
  // two local clocks and subtract second-resolution uncertainty, never renew.
  const ttl=value.expires_at*1000 - Date.parse(serverDate ?? '') - 1000;
  if (!(ttl > 0 && ttl <= MAX_TTL)) return null;
  const grant={thread:value.thread_id,scope:value.history_scope,proof:value.history_proof,
    stamp:value.expires_at,untilWall:started.wall+ttl,untilMono:started.mono+ttl,
    floorWall:started.wall,floorMono:started.mono};
  return left(grant) > 0 ? grant : null;
}
const same = (a,b) => a && b && a.thread === b.thread && a.scope === b.scope && a.stamp === b.stamp;
function exactRows(value,grant) {
  if (!shape(value,['thread_id','history_scope','expires_at','messages'])
      || value.thread_id !== grant.thread || value.history_scope !== grant.scope
      || value.expires_at !== grant.stamp || !Array.isArray(value.messages)
      || value.messages.length < 1 || value.messages.length > 6) return null;
  return value.messages.every(row => shape(row,['role','text']) && ['user','assistant'].includes(row.role)
    && typeof row.text === 'string' && !!row.text.trim() && [...row.text].length <= 512
    && new TextEncoder().encode(row.text).length <= 2048
    && !/[\p{Cc}\p{Cf}\p{Cs}]/u.test(row.text.replace(/[\n\t]/g,''))) ? value.messages : null;
}

async function request(origin,path,key,value,op,max,timeout) {
  if (op.signal.aborted) return null;
  const controller=new AbortController();
  const cancel=()=>controller.abort();
  op.signal.addEventListener('abort',cancel,{once:true});
  const timer=setTimeout(cancel,timeout);
  const started=clock();
  try {
    const url=origin+path;
    const response=await fetch(url,{method:'POST',mode:'same-origin',credentials:'same-origin',
      redirect:'error',cache:'no-store',referrerPolicy:'strict-origin',signal:controller.signal,
      headers:{'Content-Type':'application/json',[key]:value},body:'{}'});
    const length=response.headers.get('Content-Length');
    if (response.status !== 200 || response.type !== 'basic' || response.url !== url
        || response.headers.get('Content-Type') !== 'application/json'
        || response.headers.get('Cache-Control') !== 'no-store'
        || !/^[1-9][0-9]{0,4}$/.test(length || '') || Number(length)>max) return null;
    const bytes=await response.arrayBuffer();
    if (bytes.byteLength !== Number(length)) return null;
    const json=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
    return {json,date:response.headers.get('Date'),started};
  } catch {return null;}
  finally {clearTimeout(timer);op.signal.removeEventListener('abort',cancel);}
}

export function mountEnrolledHistory(origin,isPaired) {
  if (document.documentElement.dataset.enrolledHistory !== 'on'
      || !window.isSecureContext || location.href !== origin+'/mobile/enrolled/pair/'
      || location.origin !== origin || typeof isPaired !== 'function') return null;
  const $=id=>document.getElementById(id);
  const box=$('enrolled-history'), button=$('history-action'), status=$('history-status'), list=$('history-messages');
  let owner=null, timer=0, expiry=0;
  const eligible=()=>isPaired() === true && !document.hidden;
  const active=op=>owner === op && !op.signal.aborted && eligible();

  function close(message=IDLE,restoreFocus=true) {
    // A revoke/expiry scrubs this region even during keyboard reading.
    // Return only its own focus to the remaining explicit check action.
    const follow=restoreFocus && !list.hidden && list.contains(document.activeElement)
      && eligible() && document.hasFocus() && !button.disabled;
    const old=owner;owner=null;old?.abort();
    clearTimeout(timer);clearTimeout(expiry);
    list.replaceChildren();list.hidden=true;
    button.textContent=message===IDLE?'查看最近对话':'重新查看';button.setAttribute('aria-expanded','false');
    status.textContent=message;
    if (follow) button.focus();
  }
  function paint() {
    const shown=eligible();
    box.hidden=!shown;
    button.disabled=!shown;
    if (!shown) close();
    if (shown) $('paired-explain').textContent='配对本身不会共享会话、历史或文件。本页不能发送消息。只有电脑单独授权的近期文字才可手动查看。';
  }
  async function inspect(op) {
    const got=await request(origin,BOOT,BOOT_HEADER,'v1',op,MAX_BOOT,3000);
    return got && readGrant(got.json,got.date,got.started);
  }
  function arm(op,grant) {
    if (!active(op)) return;
    clearTimeout(expiry);
    const ms=Math.min(left(grant),LEASE);
    if (ms <= 0) {close(CHANGED);return;}
    // Lease loss is not revocation.
    expiry=setTimeout(()=>{if(owner === op)close(left(grant)<=0?CHANGED:UNAVAILABLE);},Math.ceil(ms));
    timer=setTimeout(async ()=>{
      if (!active(op) || left(grant)<=0) return;
      const fresh=await inspect(op);
      if (!active(op)) return;
      if (!same(grant,fresh) || left(grant)<=0) {close(fresh ? CHANGED : UNAVAILABLE);return;}
      grant.untilWall=Math.min(grant.untilWall,fresh.untilWall);
      grant.untilMono=Math.min(grant.untilMono,fresh.untilMono);
      arm(op,grant);
    },RECHECK);
  }
  // Reveal only for the unchanged invoking action and viewport.
  function viewport() {
    const v=window.visualViewport;
    return [v?.pageLeft??scrollX,v?.pageTop??scrollY,v?.width??innerWidth,v?.height??innerHeight,v?.offsetTop??0];
  }
  function reveal(focus) {
    const range=document.createRange();
    range.selectNodeContents(list.querySelector('li p'));
    const bottom=()=>{const v=viewport();return v[4]+v[3];};
    const shift=()=>Math.ceil((range.getClientRects()[0]?.bottom??-Infinity)-bottom()+4);
    const dy=shift();
    if (dy<=0) return;
    if (focus===button && button.getBoundingClientRect().top-dy<viewport()[4]) {
      list.focus({preventScroll:true});
    }
    window.scrollBy(0,Math.max(0,shift()));
  }
  async function open() {
    if (owner || !eligible()) return;
    const op=new AbortController();owner=op;
    button.textContent='取消查看';status.textContent='正在核对电脑的阅读授权…';
    const focus=document.activeElement, start=viewport();
    try {
      const grant=await inspect(op);
      if (!active(op)) return;
      if (!grant) {close(UNAVAILABLE);return;}
      const got=await request(origin,READ,READ_HEADER,grant.proof,op,MAX_READ,4000);
      if (!active(op)) return;
      const rows=got && exactRows(got.json,grant);
      if (!rows || left(grant)<=0) {close(UNAVAILABLE);return;}
      // Check the exact scope after the approved body arrives. Revocation,
      // same-thread regrant or source mutation while old TLS bytes travel
      // must win *before* creating any text node.
      const fresh=await inspect(op);
      if (!active(op)) return;
      if (!same(grant,fresh) || left(grant)<=0) {close(fresh ? CHANGED : UNAVAILABLE);return;}
      grant.untilWall=Math.min(grant.untilWall,fresh.untilWall);
      grant.untilMono=Math.min(grant.untilMono,fresh.untilMono);
      if (left(grant)<=0) {close(CHANGED);return;}
      const nodes=rows.map(row=>{
        const item=document.createElement('li');
        item.appendChild(document.createElement('strong')).textContent=row.role==='user'?'你':'助手';
        item.appendChild(document.createElement('p')).textContent=row.text;
        return item;
      });
      const follow=document.hasFocus() && (focus===button || focus===document.body)
        && document.activeElement===focus && viewport().every((v,i)=>Math.abs(v-start[i])<=1);
      list.replaceChildren(...nodes);list.hidden=false;list.scrollTop=0;
      button.textContent='收起记录';button.setAttribute('aria-expanded','true');
      status.textContent='电脑授权的最近 '+rows.length+' 条文字。收起、后台切换或授权失效时清除。';
      delete grant.proof; // Neither opaque read proof nor reply body is retained by recheck.
      arm(op,grant);
      if (follow && active(op) && !list.hidden) reveal(focus);
    } catch {if(active(op))close(UNAVAILABLE);}
  }
  button.addEventListener('click',event=>{
    if (!event.isTrusted || !eligible()) return;
    if (owner) close(); else void open();
  });
  document.addEventListener('visibilitychange',()=>{if(document.hidden)close();paint();});
  window.addEventListener('pagehide',()=>close(IDLE,false));
  window.addEventListener('offline',()=>close(UNAVAILABLE));
  paint();
  return {paint};
}
