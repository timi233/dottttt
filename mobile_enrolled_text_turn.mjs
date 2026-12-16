import {createEnrolledConversationReadiness} from './mobile_enrolled_conversation_readiness.mjs';

// Source-only enrolled single-turn pilot. A trusted adapter owns dispatch,
// cancels each request on retirement and passes the actual response URL,
// status and parsed body, or null. Never mount on the stock phone surface.
const SEND = '/api/mobile/enrolled/chat/send';
const REPLY = '/api/mobile/enrolled/chat/reply';
const GRANT = /^[a-f0-9]{32}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const HEADERS = Object.freeze({'Content-Type':'application/json', 'x-dot-mobile-enrolled-text':'v1'});
const TURN_STATES = new Set(['pending', 'running', 'complete', 'failed', 'unknown', 'superseded', 'expired', 'unavailable']);
const END_STATES = new Set(['failed', 'superseded', 'expired']);
const REQUEST_MS = 6000;
const INPUT_BYTES = 2048;
const REPLY_BYTES = 8192;
const NATIVE_TTL_S = 120;
const encoder = new TextEncoder();

const COPY = Object.freeze({
  locked:'先确认电脑已为这台手机单独开启文字发送。分享会话本身不能发送。',
  permission_check:'正在确认这次文字发送权限…',
  permission_unknown:'这次没能确认文字发送权限。请在电脑上检查后再试。',
  occupied:'电脑已有一条任务。本页不会打开其他标签页的任务，也不会另发一条。',
  open:'电脑已允许这次发送。仅发送当前这一条文字。',
  sending:'正在提交这一条消息…',
  send_unknown:'尚未确认这条消息是否送达。恢复连接后，点「查看这条消息」，不用重发。',
  pending:'正在等待电脑确认。这条消息尚未确认送达，不用重发。',
  running:'电脑正在处理这条消息。',
  result_waiting:'电脑已有处理结果，点「查看这条消息」取回回复。',
  checking:'正在查看这条消息…',
  read_unknown:'暂时无法查看。这可能与网络或电脑的权限有关，本页不会重发消息。',
  unknown:'电脑尚未确认处理结果。可以再次查看这条消息，不用重发。',
  received:'已收到这条消息的回复。',
  failed:'电脑未能生成回复。请在电脑的原对话查看。',
  superseded:'电脑上的新消息已替代这条任务。请在原对话查看。',
  expired:'本页已无法继续查看这条消息。请在电脑的原对话核对。',
  unavailable:'这条回复暂时不可查看。请在电脑的原对话核对。',
  revoked:'电脑已撤回这次权限，本页输入和回复已清除。',
  closed:'本页输入和回复已清除。',
});

const exact = (pattern, value) => typeof value === 'string' && pattern.exec(value)?.[0] === value;
const hasText = (value) => /[^\p{White_Space}\u001c-\u001f\ufeff]/u.test(value);
const schema = (body, keys) => body !== null && typeof body === 'object' &&
  Object.getPrototypeOf(body) === Object.prototype && Reflect.ownKeys(body).length === keys.length &&
  keys.every((k) => Object.hasOwn(body, k));
function textFits(value, limit) {
  if (typeof value !== 'string' || value.length > limit) return false;
  for (const point of value) {
    const n = point.codePointAt(0);
    if (n === 0 || (n >= 0xd800 && n <= 0xdfff)) return false;
  }
  return encoder.encode(value).length <= limit;
}

export function createEnrolledTextTurn(config = {}, {
  wall = Date.now, monotonic = () => performance.now(), newId = () => crypto.randomUUID(),
} = {}) {
  if (typeof newId !== 'function') return null;
  const scope = createEnrolledConversationReadiness(config, {wall, monotonic});
  if (scope === null) return null;
  const origin = config.trustedOrigin;
  let phase = 'locked', draft = '', reply = '', permit = null, operation = null, pending = null;
  let lastWall = -Infinity, lastMono = -Infinity;

  function clock() {
    const w = wall(), m = monotonic();
    if (!Number.isSafeInteger(w) || w < 0 || !Number.isFinite(m) || m < 0 || w < lastWall || m < lastMono) return null;
    lastWall = w;
    lastMono = m;
    return {w, m};
  }
  const before = (limit, now) => limit && now && now.w < limit.w && now.m < limit.m;

  function unknown(kind) {
    phase = kind === 'permit' ? 'permission_unknown' : kind === 'send' ? 'send_unknown' : 'read_unknown';
  }

  function current() {
    const now = clock();
    if (phase === 'closed' || phase === 'revoked') return null;
    if (!scope.pairing.view().paired) {
      permit = operation = pending = null;
      draft = reply = '';
      phase = 'locked';
      return null;
    }
    if (pending && !before(pending, now)) {
      unknown(pending.kind);
      pending = null;
    }
    if (permit && (!before(permit, now) || scope.view().state !== 'ready')) {
      permit = null;
      draft = '';
      phase = 'permission_unknown';
    }
    if (operation && !before(operation, now)) {
      operation.retired = true;
      pending = null;
      reply = '';
      phase = 'expired';
    }
    return now;
  }

  function view() {
    const now = current();
    const scopeView = scope.view();
    const canProbe = ['locked', 'permission_unknown'].includes(phase) && Boolean(now) &&
      !operation && !pending && scopeView.state === 'ready';
    const canRead = ['send_unknown', 'pending', 'running', 'result_waiting', 'read_unknown', 'unknown', 'unavailable']
      .includes(phase) && Boolean(operation && !operation.retired) && !pending;
    const showOperation = canRead || ['sending', 'checking', 'received'].includes(phase);
    const lifetime = (max) => Math.max(0, Math.min(max.w - now.w, max.m - now.m));
    return Object.freeze({
      phase, message:COPY[phase],
      showComposer:phase === 'open', draft, reply,
      canProbe, canSend:phase === 'open' && hasText(draft),
      canRead,
      readLabel: '查看这条消息',
      // Keep the same-operation expiry repaint even if losing focus cleared
      // our separate scope receipt. This is never a network refresh.
      validForMs: phase === 'open' ? Math.min(lifetime(permit), scopeView.validForMs) :
        showOperation && now && operation && !operation.retired ? lifetime(operation) : 0,
    });
  }

  function issue(kind, body, now) {
    const ref = Object.freeze({});
    const url = origin + (kind === 'send' ? SEND : REPLY);
    pending = {ref, kind, url, w:now.w + REQUEST_MS, m:now.m + REQUEST_MS};
    phase = kind === 'permit' ? 'permission_check' : kind === 'send' ? 'sending' : 'checking';
    return Object.freeze({ref, url, timeoutMs:REQUEST_MS, options:Object.freeze({
      method:'POST', mode:'same-origin', credentials:'same-origin', cache:'no-store',
      redirect:'error', headers:HEADERS, body:JSON.stringify(body),
    })});
  }

  function probe({requested = false} = {}) {
    if (requested !== true || !view().canProbe) return null;
    const now = current();
    return now && scope.view().state === 'ready' ? issue('permit', {}, now) : null;
  }

  function writeDraft(value) {
    if (!view().showComposer || !textFits(value, INPUT_BYTES)) return false;
    draft = value;
    return true;
  }

  function send({requested = false} = {}) {
    if (requested !== true || !view().canSend) return null;
    let id;
    try { id = newId(); } catch { return null; }
    const now = current(); // injected ID generator isn't trusted to preserve the current context
    if (!exact(UUID, id) || phase !== 'open' || !before(permit, now) || !hasText(draft)) return null;
    const packet = {operation_id:id, text:draft, grant:permit.grant};
    operation = {id, w:permit.w, m:permit.m};
    draft = '';
    permit = null;
    return issue('send', packet, now);
  }

  function read({requested = false} = {}) {
    if (requested !== true || !view().canRead) return null;
    const now = current();
    return now && operation && !operation.retired ? issue('read', {operation_id:operation.id}, now) : null;
  }

  function complete(ref, observed) {
    const now = current();
    if (pending === null || pending.ref !== ref || !now) return;
    const {kind, url} = pending;
    pending = null;
    const body = observed?.url === url && observed.status === 200 ? observed.body : null;
    const turnAck = schema(body, ['state', 'operation_id']) && TURN_STATES.has(body.state)
      && exact(UUID, body.operation_id);
    if (kind === 'permit') {
      if (scope.view().state === 'ready' && schema(body, ['state','expires_at','grant']) &&
          body.state === 'send_ready' && exact(GRANT, body.grant) && Number.isSafeInteger(body.expires_at) &&
          body.expires_at * 1000 > now.w && body.expires_at <= Math.floor(now.w / 1000) + NATIVE_TTL_S) {
        const w = body.expires_at * 1000;
        permit = {grant:body.grant, w, m:now.m + w - now.w};
        phase = 'open';
      } else if (turnAck) {
        phase = 'occupied'; // never take over another tab's task
      } else unknown(kind);
      return;
    }
    if (kind === 'read' && schema(body, ['state','operation_id','text']) && body.state === 'complete' &&
        body.operation_id === operation?.id && textFits(body.text, REPLY_BYTES) && hasText(body.text) &&
        encoder.encode(JSON.stringify(body)).length <= REPLY_BYTES) {
      reply = body.text;
      phase = 'received';
    } else if (turnAck && body.operation_id === operation?.id) {
      if (body.state === 'complete') phase = kind === 'send' ? 'result_waiting' : 'unavailable'; // no reply body
      else phase = body.state;
    } else unknown(kind);
  }

  // A temporary network loss, same-page background or new scope check clears
  // plaintext and old callbacks but preserves the exact ID until its TTL.
  function clearTextView() {
    if (phase === 'closed' || phase === 'revoked') return;
    const kind = pending?.kind;
    pending = permit = null;
    draft = reply = '';
    if (!operation) phase = 'locked';
    else if (!END_STATES.has(phase)) unknown(kind === 'send' ? 'send' : 'read');
  }
  function suspend() {
    clearTextView();
    scope.invalidate();
    current();
  }
  function close({revoked = false} = {}) {
    pending = permit = operation = null;
    draft = reply = '';
    scope.close();
    phase = revoked === true ? 'revoked' : 'closed';
  }

  const scopeView = Object.freeze({
    pairing:scope.pairing, view:scope.view, complete:scope.complete, invalidate:suspend, close,
    check(event) {
      const request = scope.check(event);
      if (request) clearTextView();
      return request;
    },
  });
  return Object.freeze({scope:scopeView, view, probe, writeDraft, send, read, complete, suspend, close});
}
