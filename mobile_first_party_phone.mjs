/* First-party phone page. Only mount on the verified private HTTPS origin,
 * with the loopback-independent static assets and browser SEND adapter behind
 * it. The page accepts no credentials or selected thread from URLs or storage. */
import {mountMobileConversationComposer} from './mobile_conversation_composer.mjs';

const BOOT = '/api/mobile/chat/bootstrap';
const SEND = '/api/mobile/chat/send';
const REPLY = '/api/mobile/chat/reply';
const CSRF = 'x-dot-mobile-chat-csrf';
const BOOT_MARKER = 'x-dot-mobile-chat-bootstrap';
const THREAD = /^[a-f0-9]{32}$/;
const TOKEN = /^[A-Za-z0-9_-]{66}$/;
const BOOT_KEYS = ['thread_id', 'expires_at', 'send_csrf', 'reply_csrf'];
const STATES = new Set(['pending', 'running', 'complete', 'failed', 'unknown', 'superseded', 'expired']);
const NOTICE = {
  checking: ['正在检查连接', '核对这台设备和电脑选定的会话。'],
  unavailable: ['未获得续聊权限', '请先在电脑配对，并在对应会话里允许这台设备续聊。'],
  ready: ['已核对当前会话', '可以发消息。其他会话和附件不会出现在这里。'],
  offline: ['暂时联系不上电脑', '确认电脑上的私有服务已启动，再检查连接。'],
  retry: ['连接暂时中断', '可查看回复或重试原请求，消息编号不会改变。'],
  closed: ['本页已断开', '本页的输入和回复已清除。可以重新检查连接。'],
  changed: ['当前会话已变更', '原本的输入和回复已清除。重新检查后可打开新会话。'],
  refused: ['续聊权限或回复未能确认', '本页的输入和回复已清除。请核对电脑上的会话授权后再连接。'],
  insecure: ['需要电脑提供的私有链接', '此页面未通过受信任的 HTTPS 打开，不会连接电脑。'],
};

const root = document.getElementById('mobile-composer');
const title = document.getElementById('connection-title');
const detail = document.getElementById('connection-detail');
const button = document.getElementById('connection-action');
const composer = mountMobileConversationComposer(root);
const secure = location.protocol === 'https:' && isSecureContext && typeof globalThis.crypto?.randomUUID === 'function';

let link = null, previous = null, probe = null;
const notPaired = () => ({status: 'denied'});
const offline = () => ({status: 'offline'});

function render(state) {
  const [label, message] = NOTICE[state];
  title.textContent = label;
  detail.textContent = message;
  button.textContent = link ? '断开此页' : '检查连接';
  button.disabled = !secure || state === 'checking';
}

function reset(state, revoked = false) {
  const old = link;
  link = null;
  const pending = probe;
  probe = null;
  pending?.abort();
  // Never keep an old action's token beyond a revoked/different scope.
  const revoke = old?.onRevoke;
  if (old) {
    old.send = null;
    old.reply = null;
    old.operation = null;
    old.onRevoke = null;
  }
  if (revoked && revoke) revoke();
  else composer.disconnect({revoked});
  render(state);
}

async function request(path, body, headers, outer, timeout) {
  if (!secure || outer?.aborted) return {kind: 'offline'};
  const controller = new AbortController();
  const cancel = () => controller.abort();
  outer?.addEventListener('abort', cancel, {once: true});
  const timer = setTimeout(cancel, timeout);
  try {
    const response = await fetch(path, {method: 'POST', mode: 'same-origin',
      credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal,
      headers: {'Content-Type': 'application/json', ...headers}, body: JSON.stringify(body)});
    if (response.status === 401 || response.status === 403) return {kind: 'denied'};
    if (response.status !== 200 || response.type !== 'basic'
        || !/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(response.headers.get('Content-Type') || '')) {
      return {kind: 'offline'};
    }
    const payload = await response.json();
    return {kind: 'ok', payload, serverDate: response.headers.get('Date')};
  } catch {
    return {kind: 'offline'};
  } finally {
    clearTimeout(timer);
    outer?.removeEventListener('abort', cancel);
  }
}

function exactFields(value, keys) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

async function bootstrap(signal) {
  const response = await request(BOOT, {}, {[BOOT_MARKER]: 'v1'}, signal, 8500);
  if (response.kind !== 'ok') return response;
  const data = response.payload;
  if (!exactFields(data, BOOT_KEYS) || typeof data.thread_id !== 'string' || !THREAD.test(data.thread_id)
      || !Number.isSafeInteger(data.expires_at) || data.expires_at <= 0
      || typeof data.send_csrf !== 'string' || !TOKEN.test(data.send_csrf)
      || typeof data.reply_csrf !== 'string' || !TOKEN.test(data.reply_csrf)
      || data.send_csrf === data.reply_csrf) return {kind: 'denied'};
  // Bound retention to less than the wire's 60 seconds, and to the server's
  // advertised remaining window when the trusted listener supplies a Date.
  // The server remains authoritative if clocks disagree or the window closes.
  const date = Date.parse(response.serverDate || '');
  const remaining = Number.isFinite(date) ? data.expires_at * 1000 - date - 1000 : 50000;
  const until = performance.now() + Math.max(0, Math.min(50000, remaining));
  return {kind: 'ok', thread: data.thread_id,
    send: {value: data.send_csrf, until}, reply: {value: data.reply_csrf, until}};
}

function live(token) {
  return !!token && performance.now() < token.until;
}

async function dispatch(route, requestData) {
  const current = link;
  if (!current || requestData.capability !== current.capability || requestData.signal.aborted) return notPaired();
  const sending = route === SEND;
  const replay = sending && current.operation?.id === requestData.operationId;
  let token = replay ? current.operation.token : sending ? current.send : current.reply;
  if (!live(token)) {
    if (replay) {
      // Never retry an already dispatched ID under a fresh grant. The server
      // doesn't expose generations and the first attempt may have been lost.
      reset('refused', true);
      return notPaired();
    }
    // Refresh only for a new explicit send or an exact guarded reply read.
    // An old operation never enters the send route with a new credential.
    const renewed = await bootstrap(requestData.signal);
    if (link !== current || requestData.signal.aborted) return notPaired();
    if (renewed.kind === 'offline') {
      render('retry');
      return offline();
    }
    if (renewed.kind !== 'ok' || renewed.thread !== current.thread
        || !live(sending ? renewed.send : renewed.reply)) {
      reset(renewed.kind === 'ok' && renewed.thread !== current.thread ? 'changed' : 'refused', true);
      return notPaired();
    }
    if (sending) current.send = token = renewed.send;
    current.reply = renewed.reply;
    if (!sending) token = current.reply;
  }
  if (sending && !replay) current.operation = {id: requestData.operationId, token};
  const result = await request(route, {
    thread_id: current.thread, operation_id: requestData.operationId, prompt: requestData.text,
  }, {[CSRF]: token.value}, requestData.signal, route === SEND ? 65000 : 8500);
  if (link !== current || requestData.signal.aborted) return notPaired();
  if (result.kind === 'denied') {
    reset('refused', true);
    return notPaired();
  }
  if (result.kind !== 'ok') {
    render('retry');
    return offline();
  }
  const data = result.payload;
  if (route === SEND && exactFields(data, ['state']) && STATES.has(data.state)) {
    if (data.state === 'expired') {
      reset('refused', true);
      return notPaired();
    }
    render('ready');
    return data;
  }
  if (route === REPLY && exactFields(data, ['text']) && typeof data.text === 'string'
      && data.text.length > 0 && data.text.length <= 32000) {
    render('ready');
    return data;
  }
  render('retry');
  return offline();
}

async function connect() {
  if (!secure || probe) return;
  if (link) return reset('closed');
  const checking = new AbortController();
  probe = checking;
  render('checking');
  const result = await bootstrap(checking.signal);
  if (probe !== checking) return;
  probe = null;
  if (result.kind !== 'ok' || !live(result.send)) {
    render(result.kind === 'offline' ? 'offline' : 'unavailable');
    return;
  }
  if (previous !== null && previous !== result.thread) {
    // No old draft, operation or token reaches a newly selected thread. A
    // manual check intentionally starts an empty composer for the new scope.
    composer.disconnect({revoked: true});
  }
  previous = result.thread;
  const current = {thread: result.thread, send: result.send, reply: result.reply,
                   capability: Object.freeze(Object.create(null)), operation: null, onRevoke: null};
  link = current;
  if (!composer.connect({enabled: true, capability: current.capability, transport: {
    isPaired: cap => cap === current.capability && current === link,
    subscribeRevocation: (cap, listener) => {
      if (cap === current.capability && link === current) current.onRevoke = listener;
      return () => { current.onRevoke = null; };
    },
    submit: req => dispatch(SEND, req),
    readReply: req => dispatch(REPLY, req),
  }})) {
    reset('unavailable');
    return;
  }
  render('ready');
}

button.addEventListener('click', () => { void connect(); });
window.addEventListener('pagehide', () => {
  reset('closed');
  previous = null;
});
if (secure) void connect();
else render('insecure');
