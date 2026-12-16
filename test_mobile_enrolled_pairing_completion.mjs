import test from 'node:test';
import assert from 'node:assert/strict';
import {createEnrolledPairingCompletion as create} from './mobile_enrolled_pairing_completion.mjs';

const origin = 'https://phone.test.invalid:9443';
const config = {enabled:true, confirmed:true, secure:true, trustedOrigin:origin, observedOrigin:origin};
const invite = 'I'.repeat(43);
const claim = 'C'.repeat(43);
const code = '010029';
const attempt = 'a'.repeat(32);
const other = 'b'.repeat(32);
const A = '/api/mobile/pair/claim';
const R = '/api/mobile/pair/redeem';
const C = '/api/mobile/pair/confirm';
const provisional = {state:'provisional', attempt};
const paired = {state:'paired', attempt};
const reply = (command, body, status = 200) => ({url:command.url, status, body});
const apply = (client, command, body) => client.complete(command.ref, reply(command, body));

function wire(command, path, payload) {
  assert.equal(command.url, origin + path);
  assert.equal(command.timeoutMs, 6000);
  assert.deepEqual(command.options, {
    method:'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store',
    redirect:'error', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload),
  });
  assert.ok(Object.isFrozen(command) && Object.isFrozen(command.options) &&
    Object.isFrozen(command.options.headers) && Object.isFrozen(command.ref));
}

function compare(client = create(config), id = attempt) {
  const start = client.begin(invite);
  wire(start, A, {invite});
  assert.equal(client.begin(invite), null);
  assert.equal(client.redeem(), null);
  assert.equal(apply(client, start, {claim, code, attempt:id}), null);
  assert.equal(client.view().code, code);
  assert.equal(client.view().canRedeem, true);
  assert.equal(client.view().paired, false);
  return client;
}

function redeem(client) {
  const request = client.redeem();
  wire(request, R, {claim});
  assert.equal(client.view().code, null);
  assert.equal(client.redeem(), null);
  assert.equal(client.confirmAgain(), null);
  return request;
}

// Mock wire only. In production, all handset, cookie, new TLS and SQL evidence
// comes from the independent listener; the controller never has these values.
function mockedHandset({prepared = true} = {}) {
  let pendingCookie = null;
  let active = false;
  let writes = 0;
  const calls = [];
  return {
    send(command, {handset = 'enrolled', fresh = true, lose = false, cookie = pendingCookie} = {}) {
      const path = new URL(command.url).pathname;
      const body = JSON.parse(command.options.body);
      calls.push(path);
      if (!fresh || handset !== 'enrolled') return null;
      if (path === A && body.invite === invite) return reply(command, {claim, code, attempt});
      if (path === R && body.claim === claim) {
        pendingCookie = attempt;
        return lose ? null : reply(command, provisional);
      }
      if (path !== C || body.attempt !== attempt || cookie !== attempt || !prepared) return null;
      if (!active) { active = true; writes++; }
      return lose ? null : reply(command, paired);
    },
    audit() { return {calls:[...calls], writes}; },
  };
}

test('inert unless explicit opt-in at the exact dedicated canonical HTTPS origin', () => {
  assert.equal(create(), null);
  for (const extra of [
    {enabled:1}, {confirmed:false}, {secure:false}, {observedOrigin:'https://phone.test.invalid:9444'},
    {observedOrigin:'https://old.test.invalid:9443'}, {observedOrigin:origin + '/'},
    ...['http://phone.test.invalid:9443', 'https://phone.test.invalid', 'https://phone.test.invalid:0',
      'https://127.0.0.1:9443', origin + '/page', 'https://user@phone.test.invalid:9443'].map(
      (value) => ({trustedOrigin:value, observedOrigin:value})),
  ]) assert.equal(create({...config, ...extra}), null);
});

test('only exact JSON claim/code/attempt enter comparison, no stock-compatible fallback', () => {
  for (const body of [
    {claim, code}, {claim, code, attempt, mode:'other'}, {claim, code, attempt:42},
    {claim, code, attempt:attempt.toUpperCase()}, {claim, code, attempt:attempt + '\n'},
    {claim:claim + '\n', code, attempt}, {claim, code:code + '\n', attempt},
    {claim, code:10029, attempt}, {claim, code, attempt:'x'.repeat(32)},
  ]) {
    const client = create(config);
    assert.equal(client.begin(invite + '\n'), null);
    const request = client.begin(invite);
    apply(client, request, body);
    assert.equal(client.view().canRedeem, false);
    assert.equal(client.view().notice, 'invite_unconfirmed');
  }
});

test('provisional is not paired: one exact confirm is automatic and requires a new observed receipt', () => {
  const client = create(config);
  const mock = mockedHandset();
  const start = client.begin(invite);
  client.complete(start.ref, mock.send(start));
  const req = redeem(client);
  const confirmation = client.complete(req.ref, mock.send(req));
  wire(confirmation, C, {attempt});
  assert.equal(client.view().state, 'confirming');
  assert.equal(client.view().paired, false);
  assert.equal(client.confirmAgain(), null);
  const receipt = mock.send(confirmation);
  assert.equal(client.complete(req.ref, receipt), null); // wrong opaque ref ignored
  assert.equal(client.view().paired, false);
  client.complete(confirmation.ref, receipt);
  assert.equal(client.view().paired, true);
  assert.equal(client.redeem(), null);
  assert.equal(client.confirmAgain(), null);
  assert.deepEqual(mock.audit(), {calls:[A,R,C], writes:1});
});

test('paired-looking REDEEM is never a success; missing or wrong attempt has no silent follow-through', () => {
  for (const body of [
    paired, {state:'paired'}, {state:'provisional'}, {state:'provisional', attempt:other},
    {...provisional, status:'extra'}, {state:'provisional', attempt:attempt + '\n'}, null,
  ]) {
    const client = compare();
    const req = redeem(client);
    assert.equal(apply(client, req, body), null);
    assert.equal(client.view().paired, false);
    assert.equal(client.view().notice, 'redeem_unconfirmed');
    assert.equal(client.redeem(), null);
    wire(client.confirmAgain(), C, {attempt});
  }
});

test('lost REDEEM response with cookie already set makes no automatic write and never redeems twice', () => {
  const client = create(config);
  const mock = mockedHandset();
  const start = client.begin(invite);
  client.complete(start.ref, mock.send(start));
  const req = redeem(client);
  assert.equal(client.complete(req.ref, mock.send(req, {lose:true})), null);
  assert.equal(client.view().canConfirmAgain, true);
  assert.equal(client.redeem(), null);
  assert.deepEqual(mock.audit(), {calls:[A,R], writes:0});
  const check = client.confirmAgain();
  wire(check, C, {attempt});
  client.complete(check.ref, mock.send(check));
  assert.equal(client.view().paired, true);
  assert.deepEqual(mock.audit(), {calls:[A,R,C], writes:1});
});

test('full provisional receipt with prepared commit failure cannot activate; show uncertain and only manually recheck', () => {
  const client = create(config);
  const mock = mockedHandset({prepared:false});
  const start = client.begin(invite);
  client.complete(start.ref, mock.send(start));
  const req = redeem(client);
  const check = client.complete(req.ref, mock.send(req));
  client.complete(check.ref, mock.send(check));
  assert.equal(client.view().notice, 'confirm_unconfirmed');
  assert.equal(client.view().paired, false);
  assert.equal(client.redeem(), null);
  const later = client.confirmAgain();
  client.complete(later.ref, mock.send(later));
  assert.equal(client.view().canConfirmAgain, true);
  assert.deepEqual(mock.audit(), {calls:[A,R,C,C], writes:0});
});

test('lost paired confirmation may be recovered only with a deliberate same-attempt check; no new session', () => {
  const client = create(config);
  const mock = mockedHandset();
  const start = client.begin(invite);
  client.complete(start.ref, mock.send(start));
  const req = redeem(client);
  const check = client.complete(req.ref, mock.send(req));
  assert.equal(client.complete(check.ref, mock.send(check, {lose:true})), null);
  assert.equal(client.view().paired, false);
  assert.equal(client.redeem(), null);
  const later = client.confirmAgain();
  wire(later, C, {attempt});
  assert.notEqual(later.ref, check.ref);
  assert.equal(client.confirmAgain(), null);
  client.complete(later.ref, mock.send(later));
  assert.equal(client.view().paired, true);
  assert.deepEqual(mock.audit(), {calls:[A,R,C,C], writes:1});
});

test('old cookie, wrong handset or reused TLS cannot advance without the matching fresh server receipt', () => {
  for (const negative of [{handset:'different'}, {cookie:other}, {fresh:false}]) {
    const client = create(config);
    const mock = mockedHandset();
    const start = client.begin(invite);
    client.complete(start.ref, mock.send(start));
    const req = redeem(client);
    const check = client.complete(req.ref, mock.send(req));
    client.complete(check.ref, mock.send(check, negative));
    assert.equal(client.view().paired, false);
    assert.equal(mock.audit().writes, 0);
    const later = client.confirmAgain();
    client.complete(later.ref, mock.send(later));
    assert.equal(client.view().paired, true);
    assert.equal(mock.audit().writes, 1);
  }
});

test('confirmation must be exact status, URL and schema, and never accepts stock or a different attempt', () => {
  for (const alter of [
    {body:{state:'paired'}}, {body:{...paired, csrf:'surprise'}}, {body:{state:'paired', attempt:other}},
    {body:provisional}, {status:403}, {status:201}, {url:origin + R},
    {url:'https://phone.test.invalid:9444' + C}, {url:origin + C + '?copy=1'},
  ]) {
    const client = compare();
    const req = redeem(client);
    const check = apply(client, req, provisional);
    client.complete(check.ref, {...reply(check, paired), ...alter});
    assert.equal(client.view().paired, false);
    assert.equal(client.view().canConfirmAgain, true);
    assert.equal(client.redeem(), null);
  }
});

test('same origin with two independent tabs cannot consume the other tab’s valid-looking callback', () => {
  const retiredTab = compare();
  const currentTab = compare(create(config), other);
  const r1 = redeem(retiredTab);
  const r2 = redeem(currentTab);
  const c1 = apply(retiredTab, r1, provisional);
  const c2 = apply(currentTab, r2, {...provisional, attempt:other});
  currentTab.complete(c1.ref, reply(c1, {...paired, attempt:other}));
  assert.equal(currentTab.view().state, 'confirming');
  currentTab.complete(c2.ref, reply(c2, paired)); // matching origin/reference, old attempt value
  assert.equal(currentTab.view().paired, false);
  assert.equal(currentTab.view().canConfirmAgain, true);
  assert.equal(JSON.stringify(currentTab.view()).includes(other), false);
});

test('back/pagehide or revoke closes the controller, abort adapter separately, no late UI success or restart', () => {
  for (const stage of ['claim', 'redeem', 'confirm', 'paired']) {
    const client = create(config);
    const req = client.begin(invite);
    let pending = req;
    let positive = {claim, code, attempt};
    if (stage !== 'claim') {
      apply(client, req, positive);
      pending = redeem(client);
      positive = provisional;
    }
    if (stage === 'confirm' || stage === 'paired') {
      pending = apply(client, pending, positive);
      positive = paired;
    }
    if (stage === 'paired') apply(client, pending, positive);
    client.close();
    assert.equal(apply(client, pending, positive), null);
    client.discard();
    assert.deepEqual(client.view(), {
      state:'closed', notice:'', code:null, canClaim:false, canRedeem:false, canConfirmAgain:false, paired:false,
    });
    assert.equal(client.begin(invite), null);
    assert.equal(client.redeem(), null);
    assert.equal(client.confirmAgain(), null);
  }
});

test('abandoning uncertain state erases exact attempt; cycle starts only with a new explicit invite', () => {
  const client = compare();
  const oldRedeem = redeem(client);
  client.complete(oldRedeem.ref, null);
  client.discard();
  assert.deepEqual(client.view(), {
    state:'invite', notice:'', code:null, canClaim:true, canRedeem:false, canConfirmAgain:false, paired:false,
  });
  const fresh = client.begin('J'.repeat(43));
  wire(fresh, A, {invite:'J'.repeat(43)});
  client.complete(oldRedeem.ref, reply(oldRedeem, provisional));
  assert.equal(client.view().state, 'claiming');
  assert.equal(client.redeem(), null);
});
