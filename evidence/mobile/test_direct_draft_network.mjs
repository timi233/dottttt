// Deterministic DOM/transport fixture for the shipped phone module and real composer
// state machine. No server, browser, credentials or persistent storage are used.
// node --experimental-vm-modules --test evidence/mobile/test_direct_draft_network.mjs
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {createContext, SourceTextModule, SyntheticModule} from 'node:vm';
import {createMobileComposerState, SEND_NOT_STARTED} from '../../mobile_conversation_composer.mjs';

const source = readFileSync(new URL('../../mobile_first_party_phone.mjs', import.meta.url), 'utf8');
const boot = '/api/mobile/chat/bootstrap', send = '/api/mobile/chat/send', reply = '/api/mobile/chat/reply';
const original = '第一份草稿', edited = '编辑后的草稿';

async function mount({coordinated=false} = {}) {
  const events = new EventTarget(), doc = new EventTarget(), nodes = new Map();
  doc.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, Object.assign(new EventTarget(), {
      closest: () => ({dataset: coordinated ? {chatMode:"coordinator"} : {}}), setAttribute() {}, removeAttribute() {},
    }));
    return nodes.get(id);
  };
  const navigator = {onLine: true}, requests = [], now = 1700000000000;
  let generation = 'd'.repeat(32);
  let thread = 'a'.repeat(32), available = true, denied = false, loseReceipt = false;
  let op = 0;
  const id = () => '12345678-1234-4123-8123-' + String(++op).padStart(12,'0');
  const composer = createMobileComposerState({newId: id});
  const fetch = async (path, opts) => {
    assert.equal(opts.mode,'same-origin'); assert.equal(opts.redirect,'error');
    assert.equal(opts.referrerPolicy,'strict-origin');
    const data = JSON.parse(opts.body);
    requests.push({path, data});
    if (!available || (loseReceipt && path === send)) throw new Error('synthetic transport interruption');
    const body = path === boot ? {thread_id: thread, expires_at: now/1000+55,
      send_csrf:'a'.repeat(66), reply_csrf:'b'.repeat(66),
      ...(coordinated ? {generation,ack_csrf:'c'.repeat(66)} : {})}
      : path === send ? {state: coordinated ? 'waiting' : 'complete'} : {text:'合成回复'};
    return {status:denied ? 403 : 200, type:'basic', headers:new Headers({
      'Content-Type':'application/json', Date:new Date(now).toUTCString()}), json:async () => body};
  };
  const context = createContext({window:events, document:doc, location:{protocol:'https:'},
    isSecureContext:true, crypto:{randomUUID:id}, navigator, performance:{now:()=>100}, AbortController,
    fetch, TextEncoder, clearTimeout, setTimeout});
  const adapter = new SyntheticModule(['mountMobileConversationComposer','SEND_NOT_STARTED'], function() {
    // Replace DOM painting only. State, dispatch and body handling are the real product modules.
    this.setExport('mountMobileConversationComposer', () => ({...composer,setContinuationNotice(){}}));
    this.setExport('SEND_NOT_STARTED', SEND_NOT_STARTED);
  }, {context});
  const page = new SourceTextModule(source, {context});
  await page.link(name => {assert.equal(name, './mobile_conversation_composer.mjs');return adapter;});
  await page.evaluate();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(composer.getView().phase,'ready');
  return {composer, requests, routes:()=>requests.map(r=>r.path), navigator, events,
    visible:v=>{doc.hidden=!v;doc.dispatchEvent(new Event('visibilitychange'));},
    title:()=>doc.getElementById('connection-title').textContent,
    available:v=>{available=v;}, denied:v=>{denied=v;}, loseReceipt:v=>{loseReceipt=v;},
    newGrant:()=>{generation='e'.repeat(32);}, change:()=>{thread='b'.repeat(32);}};
}

test('known-offline first send with fresh connection stays editable; same page sends edited text only after explicit tap', async () => {
  const h=await mount(), {composer:c}=h;
  h.available(false); h.navigator.onLine=false; c.writeDraft(original);
  await c.send();
  assert.deepEqual(h.routes(),[boot,boot]); assert.deepEqual(h.requests[1].data,{});
  assert.equal(c.getView().phase,'unsent'); assert.equal(c.getView().draft,original);
  assert.equal(h.title(),'消息没有发出'); c.writeDraft(edited);
  h.available(true); h.navigator.onLine=true; h.events.dispatchEvent(new Event('online'));
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(h.routes(),[boot,boot]); assert.equal(c.getView().draft,edited);
  await c.send(); assert.deepEqual(h.routes(),[boot,boot,boot,send,reply]);
  assert.equal(c.getView().phase,'done'); assert.equal(h.requests[3].data.prompt,edited);
});

test('offline signal does not block reachable private LAN; a successful same-thread probe permits one explicit send', async () => {
  const h=await mount(), {composer:c}=h;
  h.navigator.onLine=false; c.writeDraft(original); await c.send();
  assert.deepEqual(h.routes(),[boot,boot,send,reply]); assert.equal(c.getView().phase,'done');
});

for (const condition of ['different thread','refused']) test('manual send after offline draft respects ' + condition, async () => {
  const h=await mount(), {composer:c}=h;
  h.navigator.onLine=false; h.available(false); c.writeDraft(original); await c.send();
  h.navigator.onLine=true; h.available(true);
  if(condition==='different thread') h.change(); else h.denied(true);
  await c.send(); assert.deepEqual(h.routes(),[boot,boot,boot]);
  assert.equal(c.getView().draft,''); assert.equal(c.getView().phase,'revoked');
});

test('a lost real send receipt never becomes an editable offline draft', async () => {
  const h=await mount(), {composer:c}=h;
  h.loseReceipt(true); c.writeDraft(original); await c.send();
  assert.deepEqual(h.routes(),[boot,send]); assert.equal(c.getView().phase,'offline');
  h.navigator.onLine=false; h.available(false); await c.retry();
  assert.deepEqual(h.routes(),[boot,send,send]); assert.equal(c.getView().draft,'');
  assert.equal(c.getView().question,original);
  assert.equal(h.requests[1].data.operation_id,h.requests[2].data.operation_id);
});

test('relay offline before the first send keeps a correctable draft; online does not submit it', async () => {
  const h=await mount({coordinated:true}), c=h.composer;
  h.available(false); h.navigator.onLine=false; c.writeDraft(original); await c.send();
  assert.deepEqual(h.routes(),[boot,boot]); assert.deepEqual(h.requests[1].data,{});
  assert.equal(c.getView().phase,'unsent'); assert.equal(c.getView().draft,original);
  c.writeDraft(edited);
  h.available(true); h.navigator.onLine=true; h.events.dispatchEvent(new Event('online'));
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(h.routes(),[boot,boot]); await c.send();
  assert.deepEqual(h.routes(),[boot,boot,boot,send]);
  assert.equal(h.requests[3].data.prompt,edited); assert.equal(c.getView().phase,'queued');
});

test('relay rechecks grant generation even for the same thread; old offline draft cannot transfer', async () => {
  const h=await mount({coordinated:true}), c=h.composer;
  h.available(false); h.navigator.onLine=false; c.writeDraft(original); await c.send();
  h.available(true); h.navigator.onLine=true; h.newGrant(); await c.send();
  assert.deepEqual(h.routes(),[boot,boot,boot]); assert.equal(c.getView().phase,'revoked');
  assert.equal(c.getView().draft,''); assert.equal(c.getView().question,'');
});

test('initial background return keeps a direct draft, checks exact old scope only on explicit send', async () => {
  const h=await mount(), c=h.composer;
  c.writeDraft(original);
  h.visible(false); h.visible(true);
  assert.deepEqual(h.routes(),[boot]);
  assert.equal(h.title(),'连接待重新核对');
  assert.equal(c.getView().phase,'scope_pending'); assert.equal(c.getView().draft,original);
  assert.equal(c.getView().canSend,true);
  await c.send();
  assert.deepEqual(h.routes(),[boot,boot,send,reply]);
  assert.deepEqual(h.requests[1].data,{}); assert.equal(h.requests[2].data.prompt,original);
  assert.equal(c.getView().phase,'done');
});

test('direct initial foreground return cannot transfer draft to a changed thread', async () => {
  const h=await mount(), c=h.composer;
  c.writeDraft(original); h.visible(false); h.change(); h.visible(true);
  assert.deepEqual(h.routes(),[boot]); assert.equal(c.getView().draft,original);
  await c.send();
  assert.deepEqual(h.routes(),[boot,boot]); assert.deepEqual(h.requests[1].data,{});
  assert.equal(c.getView().draft,''); assert.equal(c.getView().phase,'revoked');
  assert.equal(h.title(),'当前会话已变更');
});

test('coordinated foreground return still clears input and never reconnects or sends automatically', async () => {
  const h=await mount({coordinated:true}), c=h.composer;
  c.writeDraft(original); h.visible(false); h.visible(true);
  assert.deepEqual(h.routes(),[boot]); assert.equal(c.getView().draft,'');
  assert.equal(c.getView().phase,'locked'); assert.equal(h.title(),'本页已断开');
  assert.equal(await c.send(),false); assert.deepEqual(h.routes(),[boot]);
});
