const get = (id) => document.getElementById(id);
const invite = get('invite'), message = get('message'), send = get('send'), status = get('status');
const pair = get('pairing'), comparison = get('comparison'), conversation = get('conversation');
const reply = get('reply'), refresh = get('refresh'), composer = get('composer');
const viewPath = '/_enrolled-ui/view';
const claimPath = '/api/mobile/pair/claim', redeemPath = '/api/mobile/pair/redeem';
const sendPath = '/api/mobile/chat/send', replyPath = '/api/mobile/chat/reply';
const token = /^[A-Za-z0-9_-]{43}$/, proof = /^[A-Za-z0-9_-]{66}$/;
const secure = isSecureContext && location.protocol === 'https:' && location.pathname === '/_enrolled-ui/';
const states = new Set(['offline', 'idle', 'waiting', 'unconfirmed', 'retryable', 'processing',
  'unknown', 'reply', 'acknowledged', 'failed', 'expired']);
let stage = 'pair', claim = null, expires = 0, expiryTimer = 0, owned = null, submitted = null;
let pairedHere = false, busy = false, active = null, epoch = 0, renderedReply = false, sendAllowed = false;
let intent = null;

function say(text) {
  if (status.textContent !== text) status.textContent = text;
}
function clearClaim() {
  clearTimeout(expiryTimer);
  expiryTimer = expires = 0;
  claim = null;
  invite.value = '';
  get('code').textContent = '';
  get('code').setAttribute('aria-label', '配对码');
  get('redeem').disabled = true;
  comparison.hidden = true;
}
function clearChat() {
  owned = submitted = intent = null;
  sendAllowed = renderedReply = false;
  get('conversation-title').textContent = '';
  message.value = reply.textContent = '';
  get('receipt').hidden = conversation.hidden = true;
  composer.hidden = false;
  send.disabled = true;
}
function fence(text) {
  epoch += 1;
  active?.abort();
  clearClaim();
  clearChat();
  stage = 'paused';
  pair.hidden = true;
  refresh.hidden = false;
  say(text);
  status.focus({preventScroll: true});
}
function showPair(text, allowInput = true) {
  clearClaim();
  clearChat();
  stage = allowInput ? 'pair' : 'pair-stale';
  pair.hidden = false;
  get('invite-form').hidden = !allowInput;
  invite.disabled = get('claim').disabled = !allowInput;
  get('already').disabled = !secure;
  refresh.hidden = true;
  say(text);
  if (allowInput) invite.focus();
}
function deadlineExpired() {
  showPair('邀请已过期。请在电脑生成新邀请，并在新的独立浏览会话粘贴。', false);
}
function compare(data) {
  claim = data.claim;
  expires = performance.now() + 115_000;
  expiryTimer = setTimeout(() => { if (!busy && stage === 'compare') deadlineExpired(); }, 115_000);
  stage = 'compare';
  get('invite-form').hidden = true;
  get('already').disabled = true;
  comparison.hidden = false;
  const code = get('code');
  code.textContent = data.code;
  code.setAttribute('aria-label', '配对码：' + data.code.split('').join(' '));
  get('redeem').disabled = false;
  say('只有电脑确认相同的配对码后，手机才能完成配对。');
  get('compare-title').focus();
}

async function request(path, packet, headers = {}) {
  if (!secure || document.hidden) return {kind: 'offline'};
  const controller = new AbortController();
  const captured = epoch;
  active = controller;
  const deadline = setTimeout(() => controller.abort(), 3500);
  try {
    const r = await fetch(path, {method: 'POST', mode: 'same-origin', credentials: 'same-origin',
      cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer', signal: controller.signal,
      headers: {'Content-Type': 'application/json', ...headers}, body: JSON.stringify(packet)});
    if (captured !== epoch) return {kind: 'stale'};
    if (r.status === 403) return {kind: 'denied'};
    if (r.status !== 200 || r.type !== 'basic' || r.headers.get('Cache-Control') !== 'no-store'
        || r.headers.get('Content-Type') !== 'application/json') return {kind: 'offline'};
    const value = await r.json();
    return captured === epoch ? {kind: 'ok', value} : {kind: 'stale'};
  } catch {
    return {kind: captured === epoch ? 'offline' : 'stale'};
  } finally {
    clearTimeout(deadline);
    if (active === controller) active = null;
  }
}

get('invite-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy || stage !== 'pair' || !secure) return;
  const value = invite.value.trim();
  invite.value = '';
  if (!token.test(value)) return showPair('请粘贴完整的电脑邀请，不是六位配对码。');
  busy = true;
  invite.disabled = get('claim').disabled = get('already').disabled = true;
  say('正在核对邀请…');
  try {
    const result = await request(claimPath, {invite: value});
    if (result.kind === 'stale') return;
    const data = result.value;
    if (result.kind === 'ok' && token.test(data?.claim ?? '') && /^[0-9]{6}$/.test(data?.code ?? '')) compare(data);
    else showPair('未能核对这个邀请。若邀请已被使用，请向电脑索取新邀请，并打开新的独立浏览会话。');
  } finally {
    busy = false;
  }
});
get('redeem').addEventListener('click', async () => {
  if (busy || stage !== 'compare' || !claim) return;
  if (performance.now() >= expires) return deadlineExpired();
  busy = true;
  get('redeem').disabled = true;
  say('正在检查电脑是否已确认…');
  try {
    const result = await request(redeemPath, {claim});
    if (result.kind === 'stale') return;
    if (result.kind === 'ok' && result.value?.state === 'paired') {
      pairedHere = true;
      clearClaim();
      pair.hidden = true;
      stage = 'await';
      refresh.hidden = false;
      say('已配对，等待电脑授权这条会话。');
      status.focus({preventScroll: true});
    } else if (performance.now() >= expires) deadlineExpired();
    else {
      say('还不能完成配对。请先在电脑确认；如果邀请已失效，请使用新邀请。');
      get('redeem').disabled = false;
      get('redeem').focus();
    }
  } finally {
    busy = false;
  }
  if (stage === 'await') void synchronize();
});

function expectedView(v) {
  const shape = ['thread_id', 'expires_at', 'send_csrf', 'reply_csrf', 'state', 'desktop_online', 'title', 'turn', 'generation'];
  return v && Object.keys(v).length === shape.length && shape.every((k) => Object.hasOwn(v, k))
    && /^[a-f0-9]{32}$/.test(v.thread_id) && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(v.turn)
    && typeof v.title === 'string' && v.title.length > 0 && v.title.length <= 80
    && Number.isSafeInteger(v.generation) && v.generation > 0
    && Number.isSafeInteger(v.expires_at) && v.expires_at > 0
    && proof.test(v.send_csrf) && proof.test(v.reply_csrf) && v.send_csrf !== v.reply_csrf
    && states.has(v.state) && typeof v.desktop_online === 'boolean';
}
const scopeKey = (v) => v.thread_id + ':' + v.turn + ':' + v.generation;
const snapshot = () => request(viewPath, {}, {'x-dot-mobile-chat-bootstrap': 'v1'});
const operation = (v, text) => ({thread_id: v.thread_id, operation_id: v.turn, prompt: text});

function formEnabled(checked) {
  sendAllowed = checked?.state === 'idle' && checked?.desktop_online === true && !submitted;
  // Only the authorized conversation exposes the editor. Once a draft
  // is submitted the one-turn fixture never opens another editor.
  composer.hidden = submitted !== null;
  send.disabled = !sendAllowed || !message.value.trim() || intent !== null;
}
message.addEventListener('input', () => { send.disabled = !sendAllowed || !message.value.trim() || intent !== null; });

function applyView(result, checkingExplicitly) {
  if (result.kind === 'stale') return null;
  if (result.kind === 'denied' || (result.kind === 'ok' && !expectedView(result.value))) {
    if (owned) fence('续聊权限已取消或过期。此页的草稿与回复已清除。');
    else if (stage === 'paused') say('仍未获得续聊权限，请在电脑核对授权。');
    else if (pairedHere) say('已配对，等待电脑授权这条会话。');
    else if (checkingExplicitly) showPair('未获得续聊权限。请先配对，或请电脑授权这条会话。');
    return null;
  }
  if (result.kind !== 'ok') {
    formEnabled(null);
    renderedReply = false;
    get('receipt').hidden = true;
    reply.textContent = '';
    say('没能确认电脑的状态，未自动发送。可稍后检查。');
    return null;
  }
  const v = result.value, key = scopeKey(v);
  if (owned && owned !== key) {
    fence('电脑上的会话授权已变更。旧草稿与回复已清除，请重新核对。');
    return null;
  }
  if (!owned) {
    owned = key;
    stage = 'chat';
    pair.hidden = true;
    refresh.hidden = false;
    conversation.hidden = false;
    get('conversation-title').textContent = v.title;
    get('conversation-title').focus();
  }
  formEnabled(v);
  const copy = {
    idle: v.desktop_online ? '电脑已连接，可以发送。' : '正在等待电脑连接，未排队发送。',
    offline: '正在等待电脑连接，未排队发送。',
    waiting: '已提交，等待电脑确认是否收到。',
    unconfirmed: '电脑正在接收，还没确认保存。',
    processing: '电脑已确认保存，正在处理。',
    retryable: '电脑尚未收到，系统没有自动重发。',
    unknown: '暂时无法确认电脑是否收到，没有自动重发。',
    reply: submitted ? (renderedReply ? '已收到电脑回执。' : '正在核对并读取回执…')
      : '这页没有原消息，请回到提交消息的页面查看回执。',
    acknowledged: '本次会话已有回执，不会再发送。',
    failed: '电脑没有生成回复，不会自动重发。',
    expired: '本次请求已过期，不会自动重发。',
  };
  say(copy[v.state]);
  return v;
}

async function synchronize({explicit = false, draft = null} = {}) {
  if (busy || !secure || document.hidden || (!explicit && !['await', 'chat'].includes(stage))) return;
  busy = true;
  const captured = epoch;
  try {
    let v = applyView(await snapshot(), explicit);
    if (!v || epoch !== captured) return;
    if (draft !== null && stage === 'chat' && sendAllowed) {
      // The text and exact authorized operation are retained on this page
      // only. Never resubmit an uncertain send in the background.
      submitted = draft;
      message.value = '';
      formEnabled(v);
      const sent = await request(sendPath, operation(v, submitted), {'x-dot-mobile-chat-csrf': v.send_csrf});
      if (epoch !== captured) return;
      if (sent.kind === 'denied') return fence('续聊权限未获确认。此页的草稿与回复已清除。');
      if (sent.kind !== 'ok') {
        say('暂时无法确认电脑是否收到，没有自动重发。');
        return;
      }
      v = applyView(await snapshot(), false);
    }
    if (v?.state === 'reply' && submitted && !renderedReply && epoch === captured) {
      const received = await request(replyPath, operation(v, submitted), {'x-dot-mobile-chat-csrf': v.reply_csrf});
      if (epoch !== captured) return;
      if (received.kind === 'denied') return fence('续聊权限未获确认。此页的草稿与回复已清除。');
      if (received.kind !== 'ok' || received.value?.state !== 'reply' || typeof received.value?.text !== 'string') return;
      const confirmed = applyView(await snapshot(), false);
      if (epoch !== captured || confirmed?.state !== 'reply' || scopeKey(confirmed) !== scopeKey(v)) return;
      reply.textContent = received.value.text;
      get('receipt').hidden = false;
      renderedReply = true;
      say('已收到电脑回执。');
    }
  } finally {
    busy = false;
    const next = intent;
    intent = null;
    if (next && next.epoch === epoch && stage === 'chat' && sendAllowed) {
      // One explicit tap may happen during a read-only poll. Recheck
      // authorization and presence immediately; never queue it for reconnect.
      void synchronize({draft: next.text});
    } else if (next && epoch === captured) {
      say('电脑状态已变化，消息未发送。请重新核对。');
    }
  }
}
composer.addEventListener('submit', (event) => {
  event.preventDefault();
  const text = message.value.trim();
  if (stage !== 'chat' || !sendAllowed || !text || intent) return;
  send.disabled = true;
  if (busy) intent = {epoch, text};
  else void synchronize({draft: text});
});
get('already').addEventListener('click', () => void synchronize({explicit: true}));
refresh.addEventListener('click', () => void synchronize({explicit: true}));
const interval = setInterval(() => void synchronize(), 800);
function hide() {
  if (stage === 'pair' && !busy) return;
  fence('此页已清除草稿、配对码与回复；返回后可重新检查。');
}
addEventListener('pagehide', () => { hide(); clearInterval(interval); });
document.addEventListener('visibilitychange', () => { if (document.hidden) hide(); });

if (secure) showPair('先配对，不会自动发送任何消息。');
else say('需要受信任的 HTTPS 演练链接。本页不会发送请求。');
