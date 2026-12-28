import test from 'node:test';
import assert from 'node:assert/strict';
import {createEnrolledTextTurn as create} from './mobile_enrolled_text_turn.mjs';

const origin = 'https://phone.test.invalid:9443';
const settings = {enabled:true, confirmed:true, secure:true, trustedOrigin:origin, observedOrigin:origin};
const SEND = '/api/mobile/enrolled/chat/send', REPLY = '/api/mobile/enrolled/chat/reply';
const op = '11111111-2222-4333-8444-555555555555';
const other = '55555555-4444-4333-8222-111111111111';
const grant = 'a'.repeat(32), replacement = 'b'.repeat(32);
const inquiry = '整理一下这条消息。', result = '这是一条合成回复。';
const base = 1_797_420_000_000;
const authorize = {state:'send_ready', grant, expires_at:base / 1000 + 30};
const question = {operation_id:op, text:inquiry, grant};
const pending = {state:'pending', operation_id:op};
const complete = {state:'complete', operation_id:op, text:result};
const receipt = (cmd, body, changes) => ({url:cmd.url, status:200, body, ...changes});
const settle = (owner, cmd, body, changes) => owner.complete(cmd.ref, receipt(cmd, body, changes));
const probe = (owner) => owner.probe({requested:true});
const send = (owner) => owner.send({requested:true});
const read = (owner) => owner.read({requested:true});

function fixture(config = {}, id = () => op) {
  let time = base;
  let mono = 50;
  const client = create({...settings, ...config}, {newId:id, wall:() => time, monotonic:() => mono});
  return {client, advance(ms) { time += ms; mono += ms; }};
}

function connect(client, boot = true) {
  const scope = client.scope, pairing = scope.pairing;
  const claim = pairing.begin('i'.repeat(43));
  settle(pairing, claim, {claim:'c'.repeat(43), code:'071321', attempt:grant});
  const redeem = pairing.redeem();
  const confirm = settle(pairing, redeem, {state:'provisional', attempt:grant});
  settle(pairing, confirm, {state:'paired', attempt:grant});
  if (boot) {
    const check = scope.check({requested:true});
    settle(scope, check, {state:'scope_ready', thread_id:'d'.repeat(32), expires_at:base / 1000 + 60});
  }
  return client;
}

function wire(command, path, packet) {
  assert.equal(command.url, origin + path);
  assert.equal(command.timeoutMs, 6000);
  assert.deepEqual(command.options, {
    method:'POST', mode:'same-origin', credentials:'same-origin', cache:'no-store', redirect:'error',
    headers:{'Content-Type':'application/json', 'x-dot-mobile-enrolled-text':'v1'}, body:JSON.stringify(packet),
  });
}

function open(client) {
  connect(client);
  const check = probe(client);
  wire(check, REPLY, {});
  settle(client, check, authorize);
  assert.equal(client.view().showComposer, true);
  assert.equal(client.view().canSend, false);
  assert.equal(client.writeDraft(inquiry), true);
  return client;
}

// Mock only. Actual fresh mTLS, DB scope, cookie, generation fence and once
// admission are independent server requirements, not claimed by these tests.
function mockWorker() {
  let task = null;
  let active = grant;
  let answer = false;
  const calls = [];
  return {
    calls,
    rotate() { active = replacement; },
    finish() { answer = true; },
    admitted() { return task; },
    reply(command, {lose = false} = {}) {
      const path = new URL(command.url).pathname;
      const body = JSON.parse(command.options.body);
      calls.push(path);
      if (path === REPLY && Object.keys(body).length === 0) {
        const outcome = !task ? {...authorize, grant:active} :
          {state:answer ? 'complete' : 'pending', operation_id:task};
        return receipt(command, outcome);
      }
      if (path === SEND && !task && body.grant === active && body.operation_id === op) {
        task = body.operation_id;
        return lose ? null : receipt(command, pending);
      }
      if (path === REPLY && task && body.operation_id === task)
        return lose ? null : receipt(command, answer ? complete : pending);
      return null; // same as silent close; no facts about why or whether it ran
    },
  };
}

test('default inert and scope/pair confirmation alone never unlock an editor or take wire actions', () => {
  assert.equal(create(), null);
  assert.equal(fixture({observedOrigin:'https://other.test.invalid:9443'}).client, null);
  const cold = fixture({paired:true, send_ready:true, grant}).client;
  assert.equal(probe(cold), null);
  assert.equal(cold.writeDraft(inquiry), false);
  assert.equal(send(cold), null);
  assert.equal(read(cold), null);
  const pairedOnly = connect(fixture().client, false);
  assert.equal(probe(pairedOnly), null);
  const scopeReady = connect(fixture().client);
  assert.equal(scopeReady.view().showComposer, false);
  assert.equal(scopeReady.probe(), null);
  assert.equal(scopeReady.probe({requested:1}), null);
  assert.equal(scopeReady.view().canProbe, true);
});

test('only exact fresh send_ready with dedicated grant, expiry, URL/status/schema shows the editor', () => {
  for (const [body, observed] of [
    [{state:'send_ready', expires_at:authorize.expires_at}], [{...authorize, state:'scope_ready'}],
    [{...authorize, grant:grant + '\n'}], [{...authorize, grant:grant.toUpperCase()}],
    [{...authorize, expires_at:base / 1000}], [{...authorize, expires_at:base / 1000 + 121}],
    [{...authorize, expires_at:String(authorize.expires_at)}], [{...authorize, thread_id:grant}],
    [authorize, {url:origin + SEND}], [authorize, {status:403}], [null],
  ]) {
    const client = connect(fixture().client);
    settle(client, probe(client), body, observed);
    assert.equal(client.view().showComposer, false);
    assert.equal(client.writeDraft(inquiry), false);
    assert.equal(send(client), null);
  }
  const client = open(fixture().client);
  assert.ok(client.view().validForMs > 0);
  assert.equal(JSON.stringify(client.view()).includes(grant), false);
});

test('send makes one explicit, grant-bound request and displays only an exact named reply', () => {
  const client = open(fixture().client);
  const worker = mockWorker();
  assert.equal(client.send(), null);
  const request = send(client);
  wire(request, SEND, question);
  assert.equal(client.view().draft, '');
  assert.equal(client.view().showComposer, false);
  assert.equal(send(client), null);
  assert.equal(read(client), null);
  client.complete(request.ref, worker.reply(request));
  assert.equal(client.view().phase, 'pending');
  assert.equal(client.view().reply, '');
  assert.equal(client.read(), null);
  const later = read(client);
  wire(later, REPLY, {operation_id:op});
  assert.equal(read(client), null);
  worker.finish();
  client.complete(later.ref, worker.reply(later));
  assert.equal(client.view().phase, 'received');
  assert.equal(client.view().reply, result);
  assert.deepEqual(worker.calls, [SEND, REPLY]);
  assert.equal(send(client), null);
  assert.equal(probe(client), null);
  assert.equal(JSON.stringify(client.view()).includes(op), false);
});

test('permission rotation cannot reroute an old editor message to the new conversation in the mock', () => {
  const client = open(fixture().client);
  const worker = mockWorker();
  worker.rotate();
  const request = send(client);
  wire(request, SEND, question);
  client.complete(request.ref, worker.reply(request));
  assert.equal(worker.admitted(), null);
  assert.equal(client.view().phase, 'send_unknown');
  assert.equal(client.view().showComposer, false);
  const same = read(client);
  wire(same, REPLY, {operation_id:op});
  client.complete(same.ref, worker.reply(same));
  assert.equal(send(client), null);
  assert.deepEqual(worker.calls, [SEND, REPLY]);
});

test('lost SEND response and lost READ response recover only the same operation without another send', () => {
  const client = open(fixture().client);
  const worker = mockWorker();
  const request = send(client);
  client.complete(request.ref, worker.reply(request, {lose:true}));
  assert.equal(client.view().phase, 'send_unknown');
  assert.equal(worker.admitted(), op);
  assert.equal(send(client), null);
  assert.equal(probe(client), null);
  worker.finish();
  const first = read(client);
  client.complete(first.ref, worker.reply(first, {lose:true}));
  assert.equal(client.view().phase, 'read_unknown');
  const second = read(client);
  wire(second, REPLY, {operation_id:op});
  client.complete(first.ref, receipt(first, complete));
  assert.equal(client.view().phase, 'checking');
  client.complete(second.ref, worker.reply(second));
  assert.equal(client.view().reply, result);
  assert.deepEqual(worker.calls, [SEND, REPLY, REPLY]);
});

test('permission probe ignores other-tab task metadata and never fetches/displays its text', () => {
  for (const body of [
    {state:'complete',operation_id:other}, {state:'pending',operation_id:other},
    {state:'complete',operation_id:other,text:result},
  ]) {
    const client = connect(fixture().client);
    settle(client, probe(client), body);
    assert.equal(client.view().reply, '');
    assert.equal(client.view().showComposer, false);
    assert.equal(client.view().canRead, false);
    assert.equal(read(client), null);
    assert.equal(send(client), null);
    assert.equal(JSON.stringify(client.view()).includes(other), false);
  }
});

test('SEND ACK claimed complete is not a reply and raw text is accepted only on exact named READ', () => {
  const client = open(fixture().client);
  const request = send(client);
  settle(client, request, {state:'complete', operation_id:op});
  assert.equal(client.view().phase, 'result_waiting');
  assert.equal(client.view().reply, '');
  for (const [body, changes] of [
    [{...complete, operation_id:other}], [{...complete, title:'extra'}], [{text:result}],
    [{...complete, text:''}], [{...complete, text:'坏\u0000'}], [{...complete, text:'很'.repeat(3000)}],
    [complete, {url:origin + '/api/mobile/chat/reply'}], [complete, {status:201}],
  ]) {
    const request = read(client);
    settle(client, request, body, changes);
    assert.equal(client.view().reply, '');
    assert.equal(client.view().canRead, true);
  }
  settle(client, read(client), complete);
  assert.equal(client.view().reply, result);
});

test('different server dispositions are explicit and terminal outcomes cannot open another composer', () => {
  for (const state of ['pending','running','failed','unknown','superseded','expired','unavailable']) {
    const client = open(fixture().client);
    settle(client, send(client), pending);
    settle(client, read(client), {state, operation_id:op});
    assert.equal(client.view().phase, state);
    assert.equal(client.view().reply, '');
    assert.equal(send(client), null);
    if (['failed','superseded','expired'].includes(state)) {
      client.suspend();
      assert.equal(read(client), null);
      assert.equal(client.view().phase, state);
    } else assert.equal(client.view().canRead, true);
  }
});

test('timeout and denied/silent reply never claim withdrawal, delivery or success', () => {
  const f = fixture(), client = open(f.client);
  const original = send(client);
  f.advance(6000);
  settle(client, original, pending);
  assert.equal(client.view().phase, 'send_unknown');
  const request = read(client);
  settle(client, request, null, {status:403});
  assert.equal(client.view().phase, 'read_unknown');
  assert.equal(client.view().reply, '');
  f.advance(24000);
  assert.equal(client.view().phase, 'expired');
  assert.equal(read(client), null);
  assert.equal(send(client), null);
});

test('local suspend wipes text but can check the same ID; revoke closes and retires late callbacks', () => {
  const client = open(fixture().client);
  const old = send(client);
  client.suspend();
  assert.equal(client.view().phase, 'send_unknown');
  assert.equal(client.view().draft, '');
  settle(client, old, pending);
  assert.equal(client.view().phase, 'send_unknown');
  const next = read(client);
  wire(next, REPLY, {operation_id:op});
  client.close({revoked:true});
  settle(client, next, complete);
  assert.equal(client.view().phase, 'revoked');
  assert.equal(client.view().reply, '');
  assert.equal(read(client), null);
  assert.equal(send(client), null);
  assert.equal(probe(client), null);
});

test('interrupted operation supplies its own local repaint deadline after the scope view is cleared', () => {
  const f = fixture(), client = open(f.client);
  settle(client, send(client), pending);
  f.advance(1000);
  client.suspend();
  assert.equal(client.scope.view().validForMs, 0);
  assert.equal(client.view().canRead, true);
  assert.equal(client.view().validForMs, 29000);
  f.advance(29000);
  assert.equal(client.view().phase, 'expired');
  assert.equal(client.view().validForMs, 0);
  assert.equal(read(client), null);
  assert.equal(send(client), null);
});

test('scope invalidation and known permission expiry discard editor and its in-memory draft', () => {
  for (const invalidate of [true,false]) {
    const f = fixture(), client = open(f.client);
    if (invalidate) client.scope.invalidate();
    else f.advance(30000);
    assert.equal(client.view().showComposer, false);
    assert.equal(client.view().draft, '');
    assert.equal(send(client), null);
  }
});

test('a newer explicit scope check removes an earlier in-flight permit receipt, even after new metadata arrives', () => {
  const client = connect(fixture().client);
  const old = probe(client);
  const newScope = client.scope.check({requested:true});
  settle(client.scope, newScope, {
    state:'scope_ready', thread_id:'1'.repeat(32), expires_at:base / 1000 + 60,
  });
  settle(client, old, authorize);
  assert.equal(client.view().showComposer, false);
  assert.equal(client.view().canProbe, true);
  const recent = probe(client);
  settle(client, recent, {...authorize, grant:replacement});
  assert.equal(client.writeDraft(inquiry), true);
  wire(send(client), SEND, {...question, grant:replacement});
});

test('input is current plain UTF-8 within 2048 bytes and an exact v4 UUID is mandatory', () => {
  const f = fixture(), client = open(f.client);
  assert.equal(client.writeDraft('雨'.repeat(683)), false);
  assert.equal(client.writeDraft('🫧'.repeat(513)), false);
  assert.equal(client.writeDraft('\ud800'), false);
  assert.equal(client.writeDraft('a\u0000b'), false);
  assert.equal(client.writeDraft('\u0085'), true);
  assert.equal(send(client), null);
  assert.equal(client.writeDraft('🫧'.repeat(512)), true);
  wire(send(client), SEND, {...question, text:'🫧'.repeat(512)});
  const broken = open(fixture({}, () => op + '\n').client);
  assert.equal(send(broken), null);
  assert.equal(broken.view().showComposer, true);
});

test('next is local only after verified named READ, rejects old grants, IDs and late receipts',()=>{
  const ids=[op,op,other], c=open(fixture({},()=>ids.shift()).client);
  const r=send(c);settle(c,r,pending);
  assert.equal(c.next({requested:true}),false);
  const first=read(c);settle(c,first,complete);
  assert.equal(c.next(),false);
  assert.equal(c.view().reply,result);
  assert.equal(c.next({requested:true}),true);
  assert.equal(c.view().reply,'');
  assert.equal(c.view().draft,'');
  assert.equal(c.scope.view().state,'idle');
  assert.equal(probe(c),null);assert.equal(read(c),null);assert.equal(send(c),null);
  const check=c.scope.check({requested:true});
  settle(c.scope,check,{state:'scope_ready',thread_id:'d'.repeat(32),expires_at:base/1000+60});
  settle(c,probe(c),{state:'complete',operation_id:op});
  assert.equal(c.view().canProbe,true);
  settle(c,probe(c),authorize);
  assert.equal(c.view().showComposer,false);
  const fresh=probe(c);
  settle(c,first,complete);
  assert.equal(c.view().reply,'');
  settle(c,fresh,{...authorize,grant:replacement});
  assert.equal(c.view().canSend,false);
  assert.equal(c.writeDraft(inquiry),true);
  assert.equal(send(c),null);
  const second=send(c);
  wire(second,SEND,{operation_id:other,text:inquiry,grant:replacement});
  assert.equal(c.next({requested:true}),false);
  settle(c,second,{state:'pending',operation_id:other});
  settle(c,read(c),complete);
  assert.equal(c.view().reply,'');
  assert.equal(c.next({requested:true}),false);
});

test('expiry never rearms by itself; after unknown receipt local next remains forbidden',()=>{
  for (const received of [false,true]) {
    const f=fixture(),c=open(f.client),cmd=send(c);
    settle(c,cmd,null);
    assert.equal(c.next({requested:true}),false);
    if(received)settle(c,read(c),complete);
    f.advance(30000);
    assert.equal(c.view().phase,'expired');assert.equal(c.view().reply,'');
    assert.equal(probe(c),null);assert.equal(send(c),null);
    assert.equal(c.next({requested:true}),received);
    assert.equal(probe(c),null);
  }
});

test('background scrub preserves only confirmed completion, not an unknown or pending read',()=>{
  for (const verified of [true,false]) {
    const freshIds=[op,other], c=open(fixture({},()=>freshIds.shift()).client);
    settle(c,send(c),{state:'complete',operation_id:op});
    if (verified) settle(c,read(c),complete);
    c.suspend();
    assert.equal(c.view().reply,'');assert.equal(c.view().draft,'');
    assert.equal(c.view().canNext,verified);
    const pendingRead=read(c);
    assert.equal(c.view().canNext,false);
    assert.equal(c.next({requested:true}),false);
    settle(c,pendingRead,null,{status:403});
    assert.equal(c.view().canNext,verified);
    assert.equal(c.next({requested:true}),verified);
    assert.equal(send(c),null);
    assert.equal(probe(c),null);
    if (!verified) {
      assert.equal(c.view().canRead,true);
      continue;
    }
    assert.equal(c.scope.view().state,'idle');
    const scope=c.scope.check({requested:true});
    settle(c.scope,scope,{state:'scope_ready',thread_id:'d'.repeat(32),expires_at:base/1000+60});
    settle(c,probe(c),authorize);
    assert.equal(c.view().showComposer,false); // same old selector
    const approval=probe(c);
    settle(c,pendingRead,complete); // stale original callback
    assert.equal(c.view().reply,'');
    settle(c,approval,{...authorize,grant:replacement});
    assert.equal(c.view().showComposer,true);assert.equal(c.view().draft,'');
    assert.equal(send(c),null);
    assert.equal(c.writeDraft('新的独立文字'),true);
    wire(send(c),SEND,{operation_id:other,text:'新的独立文字',grant:replacement});
  }
});
