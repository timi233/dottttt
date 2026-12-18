import test from 'node:test';
import assert from 'node:assert/strict';
import {readChatReceipt} from './bounded_chat_receipt.mjs';
import {createEnrolledTextTurn} from '../../mobile_enrolled_text_turn.mjs';

const origin = 'https://phone.test.invalid:9443';
const id = '11111111-2222-4333-8444-555555555555';
const grant = 'a'.repeat(32);
const base = 1797420000000;
const begin = {requested: true};

// Evidence-only model of a trusted presenter's dispatch lifetime. None of
// these calls binds a socket, performs a fetch, or mounts a product route.
function trial(owner, decode) {
  let tick = 0, active = null;
  function advance(ms) {
    tick += ms;
    const task = active;
    if (task && tick >= task.deadline) {
      task.end(null);
      task.abort.abort();
    }
  }
  function launch(command, response) {
    assert.ok(command);
    assert.equal(active, null);
    const task = {deadline: tick + command.timeoutMs, abort: new AbortController()};
    task.end = observed => {
      if (active !== task) return;
      active = null;
      owner.complete(command.ref, observed);
    };
    active = task;
    return {signal: task.abort.signal, done: decode(command, response).then(task.end)};
  }
  return {launch, advance, busy: () => active !== null};
}

function withheldEof(url, text) {
  const bytes = new TextEncoder().encode(JSON.stringify({state: 'complete', operation_id: id, text}));
  let open, reached, read = 0;
  const eof = new Promise(resolve => { open = resolve; });
  const waiting = new Promise(resolve => { reached = resolve; });
  const receipt = {url, status: 200, type: 'basic', redirected: false, bodyUsed: false,
    headers: new Headers({'Content-Type': 'application/json', 'Cache-Control': 'no-store',
      'Content-Length': String(bytes.length)}),
    body: {getReader: () => ({
      async read() {
        if (++read === 1) return {done: false, value: bytes};
        assert.equal(read, 2);
        reached();
        await eof; // Intentionally does NOT cooperate with the abort signal.
        return {done: true};
      },
      releaseLock() {},
    })}};
  return {receipt, waiting, open};
}

test('reply deadline covers EOF and late old same-ID response cannot complete newer read', async () => {
  let now = 0;
  const turn = createEnrolledTextTurn(
    {enabled: true, confirmed: true, secure: true, trustedOrigin: origin, observedOrigin: origin},
    {wall: () => base + now, monotonic: () => now, newId: () => id},
  );
  const scope = turn.scope, pair = scope.pairing;
  const observe = (owner, cmd, body) => owner.complete(cmd.ref, {url: cmd.url, status: 200, body});
  observe(pair, pair.begin('i'.repeat(43)), {claim: 'c'.repeat(43), code: '071321', attempt: grant});
  observe(pair, observe(pair, pair.redeem(), {state: 'provisional', attempt: grant}),
    {state: 'paired', attempt: grant});
  observe(scope, scope.check(begin), {state: 'scope_ready', thread_id: 'd'.repeat(32), expires_at: base / 1000 + 60});
  observe(turn, turn.probe(begin), {state: 'send_ready', grant, expires_at: base / 1000 + 60});
  assert.equal(turn.writeDraft('测试消息'), true);
  const send = turn.send(begin);
  assert.equal(JSON.parse(send.options.body).operation_id, id);
  turn.complete(send.ref, null);
  assert.equal(turn.view().phase, 'send_unknown');

  const decoded = [];
  const driver = trial(turn, async (cmd, response) => {
    const result = await readChatReceipt(origin, cmd, response);
    decoded.push(result?.body.text);
    return result;
  });
  const first = turn.read(begin);
  const old = withheldEof(first.url, '迟到的旧回执');
  const earlier = driver.launch(first, old.receipt);
  await old.waiting; // Full declared body has arrived; no observed end of stream.
  assert.equal(turn.view().phase, 'checking');
  assert.equal(turn.view().reply, '');
  assert.deepEqual(decoded, []);

  now += first.timeoutMs;
  driver.advance(first.timeoutMs);
  assert.equal(earlier.signal.aborted, true);
  assert.equal(driver.busy(), false);
  assert.equal(turn.view().phase, 'read_unknown');
  assert.equal(turn.view().reply, '');

  const second = turn.read(begin); // Explicitly requested; not a resend.
  assert.notEqual(first.ref, second.ref);
  assert.equal(first.url, second.url);
  assert.equal(first.options.body, second.options.body);
  const fresh = withheldEof(second.url, '这次收到的回复');
  const later = driver.launch(second, fresh.receipt);
  await fresh.waiting;

  old.open();
  await earlier.done;
  assert.deepEqual(decoded, ['迟到的旧回执']); // Parser accepts valid wire; dispatcher drops retired work.
  assert.equal(driver.busy(), true);
  assert.equal(later.signal.aborted, false);
  assert.equal(turn.view().phase, 'checking');
  assert.equal(turn.view().reply, '');

  fresh.open();
  await later.done;
  assert.equal(driver.busy(), false);
  assert.equal(turn.view().phase, 'received');
  assert.equal(turn.view().reply, '这次收到的回复');
});
