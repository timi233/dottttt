import test from 'node:test';
import assert from 'node:assert/strict';
import {createEnrolledConversationReadiness as create} from './mobile_enrolled_conversation_readiness.mjs';

const origin = 'https://phone.test.invalid:9443';
const config = {enabled:true, confirmed:true, secure:true, trustedOrigin:origin, observedOrigin:origin};
const path = '/api/mobile/enrolled/chat/bootstrap';
const first = 'd'.repeat(32);
const second = 'e'.repeat(32);
const attempt = 'f'.repeat(32);
const startMs = 1_797_420_000_000;

function fixture(extra = {}, clocks = {}) {
  let w = startMs;
  let m = 500;
  const client = create({...config, ...extra}, {wall:() => w, monotonic:() => m, ...clocks});
  return {
    client,
    receipt: (id = first, delta = 30) => ({state:'scope_ready', thread_id:id, expires_at:w / 1000 + delta}),
    move(dw, dm = dw) { w += dw; m += dm; },
  };
}

const observed = (request, body, tail) => ({url:request.url, status:200, body, ...tail});
const apply = (client, request, body, tail) => client.complete(request.ref, observed(request, body, tail));

function prepare(client) {
  const pairing = client.pairing;
  const claim = pairing.begin('a'.repeat(43));
  apply(pairing, claim, {claim:'b'.repeat(43), code:'012345', attempt});
  const redeem = pairing.redeem();
  return apply(pairing, redeem, {state:'provisional', attempt});
}

function paired(client) {
  const confirmation = prepare(client);
  apply(client.pairing, confirmation, {state:'paired', attempt});
  assert.equal(client.pairing.view().paired, true);
  return client;
}

function explicit(client) {
  return client.check({requested:true});
}

test('source-only, default off and no caller-supplied fake paired state or wrong context', () => {
  assert.equal(create(), null);
  assert.equal(fixture({enabled:false}).client, null);
  assert.equal(fixture({confirmed:false}).client, null);
  assert.equal(fixture({secure:false}).client, null);
  assert.equal(fixture({observedOrigin:'https://wrong.test.invalid:9443'}).client, null);
  const {client} = fixture({paired:true, pairing:{view:() => ({paired:true})}});
  assert.equal(client.view().state, 'unpaired');
  assert.equal(explicit(client), null);
  assert.match(client.view().message, /配对本身不会分享/);
});

test('provisional CONFIRM and confirmed pairing are not scope actions or chat authorization', () => {
  const {client} = fixture();
  const confirmation = prepare(client);
  assert.equal(client.view().state, 'unpaired');
  assert.equal(explicit(client), null);
  apply(client.pairing, confirmation, {state:'paired', attempt});
  // Settling pairing returns no new request or navigation, only a manual entry.
  assert.equal(client.view().state, 'idle');
  assert.equal(client.view().checkLabel, '检查电脑分享');
  assert.equal(client.check(), null);
  assert.equal(client.check({requested:1}), null);
  assert.equal(client.view().state, 'idle');
});

test('one explicit gesture makes only the exact enrolled read-only BOOT command', () => {
  const {client} = fixture();
  paired(client);
  const request = explicit(client);
  assert.equal(request.url, origin + path);
  assert.equal(request.timeoutMs, 6000);
  assert.deepEqual(request.options, {
    method:'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store',
    redirect:'error', headers:{'Content-Type':'application/json', 'x-dot-mobile-enrolled-bootstrap':'v1'},
    body:'{}',
  });
  assert.equal(Object.isFrozen(request.options.headers), true);
  assert.equal(client.view().canCheck, false);
  assert.equal(explicit(client), null);
  assert.equal(client.view().state, 'checking');
});

test('exact boot response reports this check only and discards every identifier before render', () => {
  const {client, receipt} = fixture();
  paired(client);
  const request = explicit(client);
  assert.equal(apply(client, request, receipt()), undefined);
  assert.deepEqual(client.view(), {
    state:'ready', message:'本次检查确认了电脑选定的会话。这里不能查看会话内容或发送消息。',
    canCheck:true, checkLabel:'检查电脑分享', validForMs:30000,
  });
  assert.equal(JSON.stringify(client.view()).includes(first), false);
  assert.equal(client.check(), null); // no polling after a positive result
  const next = explicit(client);
  assert.notEqual(next.ref, request.ref);
  assert.equal(next.options.body, '{}'); // next check cannot select a thread
  assert.equal(client.view().state, 'checking'); // do not display stale ready while checking
});

test('stock, nested, incomplete, extended or invalid schema cannot suggest readiness', () => {
  for (const change of [
    () => ({state:'paired', attempt}), () => null, () => [], () => ({state:'scope_ready'}),
    (r) => ({...r, state:'ready'}), (r) => ({...r, csrf:'fake'}), (r) => ({...r, title:'fake'}),
    (r) => ({...r, thread_id:first.toUpperCase()}), (r) => ({...r, thread_id:first + '\n'}),
    (r) => ({...r, expires_at:String(r.expires_at)}), (r) => ({...r, expires_at:r.expires_at + 0.1}),
    (r) => ({...r, expires_at:startMs / 1000}), (r) => ({...r, expires_at:r.expires_at + 121}),
    (r) => ({...r, expires_at:2 ** 53}), (r) => ({...r, thread_id:{id:first}}),
  ]) {
    const {client, receipt} = fixture();
    paired(client);
    apply(client, explicit(client), change(receipt()));
    assert.equal(client.view().state, 'unavailable');
    assert.equal(client.view().validForMs, 0);
  }
});

test('wrong URL/origin or status, denied, redirect and silent close are not positives', () => {
  for (const tail of [
    {url:origin + '/api/mobile/chat/bootstrap'}, {url:'https://old.test.invalid:9443' + path},
    {url:origin + path + '?v1'}, {url:origin + path + '#v1'}, {status:403}, {status:302}, {status:201},
  ]) {
    const {client, receipt} = fixture();
    paired(client);
    apply(client, explicit(client), receipt(), tail);
    assert.equal(client.view().state, 'unavailable');
    assert.equal(client.view().checkLabel, '检查电脑分享');
  }
  const {client} = fixture();
  paired(client);
  const request = explicit(client);
  client.complete(request.ref, null);
  assert.equal(client.view().state, 'unavailable');
  assert.equal(client.check(), null);
});

test('previous check, previous same-origin tab and discarded view receipts do not change current view', () => {
  const f = fixture();
  const foreign = fixture();
  paired(f.client);
  paired(foreign.client);
  const old = explicit(f.client);
  f.client.invalidate();
  assert.equal(f.client.view().state, 'idle');
  const current = explicit(f.client);
  f.client.complete(old.ref, observed(old, f.receipt(first)));
  f.client.complete(explicit(foreign.client).ref, observed(current, f.receipt(first)));
  assert.equal(f.client.view().state, 'checking');
  apply(f.client, current, f.receipt(second));
  assert.equal(f.client.view().state, 'ready');
  f.client.invalidate();
  apply(f.client, current, f.receipt(second));
  assert.equal(f.client.view().state, 'idle');
});

test('logout/revoke and windows switching remove a success or pending result; no reload request', () => {
  for (const end of ['invalidate', 'close', 'pairing-close']) {
    for (const settled of [true,false]) {
      const {client, receipt} = fixture();
      paired(client);
      const request = explicit(client);
      if (settled) apply(client, request, receipt());
      if (end === 'pairing-close') client.pairing.close();
      else client[end]();
      apply(client, request, receipt());
      assert.equal(client.view().state, end === 'invalidate' ? 'idle' : 'closed');
      assert.equal(client.view().validForMs, 0);
      assert.equal(client.check(), null);
    }
  }
});

test('expired grants, 6s timeouts, local clock rollback and late receipts cannot resurrect a positive view', () => {
  for (const drift of [[0,30000], [30000,0], [-1000,1000], [1000,-1]]) {
    const {client, receipt, move} = fixture();
    paired(client);
    apply(client, explicit(client), receipt());
    move(...drift);
    assert.equal(client.view().state, 'expired');
    move(30000,30000);
    assert.equal(client.view().state, 'expired');
  }
  for (const drift of [[0,6000], [6000,0]]) {
    const {client, receipt, move} = fixture();
    paired(client);
    const request = explicit(client);
    move(...drift);
    apply(client, request, receipt());
    assert.equal(client.view().state, 'unavailable');
    assert.equal(client.view().validForMs, 0);
    assert.equal(client.check(), null);
  }
});

test('metadata display uses only exact desktop Date, never extends for late delivery or over-limit TTL', () => {
  const server = startMs - 180000;
  const date = new Date(server).toUTCString();
  const {client, move} = fixture({}, {desktopDisplayClock:true});
  paired(client);
  const body = {state:'scope_ready', thread_id:first, expires_at:server/1000+5};
  const probe = (date, fields={}) => apply(client, explicit(client), {...body,...fields}, {date});
  for (const invalid of [undefined, null, 1, '', new Date(server).toISOString(), date + ' ']) {
    probe(invalid);
    assert.equal(client.view().state, 'unavailable');
  }
  probe(date, {expires_at:server/1000+121});
  assert.equal(client.view().state, 'unavailable');
  const slow = explicit(client); move(4000);
  apply(client, slow, body, {date});
  assert.equal(client.view().state, 'expired'); // late genuine receipt, never flashes ready
  const timely = explicit(client); move(400,800);
  apply(client, timely, body, {date});
  assert.equal(client.view().validForMs, 3200); // 5s minus precision and transit
  move(0,3199); assert.equal(client.view().state,'ready');
  move(0,1); assert.equal(client.view().state,'expired');
});
