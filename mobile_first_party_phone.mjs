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


/* Attachment selection is opt-in on this exact local host, independent of
 * chat. A fresh batch grant is needed before rendering any upload controls.
 * Files, event IDs, equality marker and proof live only in this page. */
function mountAttachmentPanel() {
  if (!secure || root.closest('main')?.dataset.attachmentPanel !== 'on') return null;
  const ATTACH_BOOT = '/api/mobile/attachments/bootstrap';
  const ATTACH_UPLOAD = '/api/mobile/attachments/upload';
  const ATTACH_MARKER = 'x-dot-mobile-attachments-bootstrap';
  const ATTACH_PROOF = 'x-dot-mobile-attachments-proof';
  const BOOT_FIELDS = ['expected', 'received', 'expires_at', 'upload_proof', 'view_scope'];
  const ACK_FIELDS = ['expected', 'received', 'state', 'duplicate'];
  const VIEW_SCOPE = /^[a-f0-9]{64}$/;
  const MAX_FILE = 256 * 1024;
  const EMPTY = '只支持 UTF-8 的 .txt / .log，每份不超过 256 KiB。收齐才会开始处理。';
  const RECOVER = '这个页面没有原批次的上传记录。请回到原页面继续，或请电脑新建一批；这里不会补传新文件。';
  const STOPPED = '暂时无法核对接收情况，没有自动重试。';
  const DISABLED = '此浏览器无法锁定本次上传，请换一个支持的浏览器。';
  const ui = {};
  for (const name of ['panel', 'count', 'progress', 'status', 'files', 'picker', 'choose', 'cancel', 'upload', 'retry']) {
    ui[name] = document.getElementById('attachment-' + name);
  }

  let access = null, rememberedScope = null, files = [], started = false;
  let phase = 'hidden', message = '', paused = false, probe = null, transfer = null;
  let poll = 0, expiry = 0;

  function clearFiles() {
    files = [];
    started = false;
    ui.picker.value = '';
    ui.files.replaceChildren();
  }

  function stopTimers() {
    clearTimeout(poll);
    clearTimeout(expiry);
    poll = expiry = 0;
  }

  function liveAccess() {
    return !!access && performance.now() < access.deadline;
  }

  function canLock() {
    return typeof navigator.locks?.request === 'function';
  }

  function render() {
    const show = liveAccess() && phase !== 'hidden';
    ui.panel.hidden = !show;
    if (!show) {
      ui.files.replaceChildren();
      ui.count.textContent = '';
      ui.status.textContent = '';
      return;
    }
    const {expected, received} = access;
    const editing = !started && (phase === 'idle' || phase === 'review');
    const maySelect = editing && files.length < expected;
    ui.count.textContent = received + ' / ' + expected + ' 已收到';
    ui.progress.max = expected;
    ui.progress.value = received;
    ui.choose.hidden = !maySelect;
    ui.cancel.hidden = !editing || files.length === 0;
    ui.upload.hidden = !editing || files.length !== expected;
    ui.retry.hidden = phase !== 'stalled';
    ui.retry.textContent = started ? '重试未确认的附件' : '重新检查附件权限';
    ui.upload.textContent = '上传 ' + expected + ' 个附件';
    ui.files.hidden = !editing || files.length === 0;
    if (!ui.files.hidden) {
      ui.files.replaceChildren(...files.map(({file}) => {
        const row = document.createElement('li');
        row.textContent = file.name;
        return row;
      }));
    } else {
      ui.files.replaceChildren();
    }
    const copy = {
      idle: EMPTY,
      review: files.length === expected ? '已选齐。上传前可以取消选择。'
        : '已选 ' + files.length + ' 个，还需选择 ' + (expected - files.length) + ' 个。',
      uploading: received ? '正在上传剩余附件…' : '正在核对文件并发送…',
      stalled: STOPPED,
      foreign: RECOVER,
      unsupported: DISABLED,
      done: '电脑已收齐 ' + expected + ' 个附件，将合并成一项任务。结果请在电脑查看。',
    };
    ui.status.textContent = message || copy[phase] || '';
  }

  function forget(pause = false) {
    const cardWasVisible = !ui.panel.hidden;
    access = null;
    rememberedScope = null;
    phase = 'hidden';
    message = '';
    paused = pause;
    probe?.abort();
    transfer?.abort();
    clearFiles();
    stopTimers();
    if (cardWasVisible && ui.panel.contains(document.activeElement)) button.focus({preventScroll: true});
    render();
  }

  function arm() {
    stopTimers();
    if (!liveAccess() || document.hidden || paused) return;
    const saved = access;
    expiry = setTimeout(() => {
      if (access === saved) {
        if (ui.panel.contains(document.activeElement)) button.focus({preventScroll: true});
        access = null;
        render();
      }
    }, Math.ceil(saved.deadline - performance.now()));
    poll = setTimeout(() => { void check(); }, 9000);
  }

  async function scope(signal) {
    const response = await request(ATTACH_BOOT, {}, {[ATTACH_MARKER]: 'panel-v1'}, signal, 8500);
    if (response.kind !== 'ok') return response;
    const data = response.payload;
    if (!exactFields(data, BOOT_FIELDS) || !Number.isInteger(data.expected) || data.expected < 1 || data.expected > 8
        || !Number.isInteger(data.received) || data.received < 0 || data.received > data.expected
        || !Number.isSafeInteger(data.expires_at) || data.expires_at <= 0
        || typeof data.upload_proof !== 'string' || !TOKEN.test(data.upload_proof)
        || typeof data.view_scope !== 'string' || !VIEW_SCOPE.test(data.view_scope)) return {kind: 'offline'};
    const date = Date.parse(response.serverDate || '');
    const left = data.expires_at * 1000 - date - 1000;
    if (!Number.isFinite(left) || left <= 0) return {kind: 'offline'};
    return {kind: 'ok', view: {expected: data.expected, received: data.received, scope: data.view_scope,
      proof: data.upload_proof, deadline: performance.now() + Math.min(44000, left)}};
  }

  function adopt(view) {
    const changed = rememberedScope !== null && rememberedScope !== view.scope;
    if (changed) clearFiles();
    rememberedScope = view.scope;
    access = view;
    message = '';
    if (view.received === view.expected) {
      clearFiles();
      phase = 'done';
    } else if (started) {
      phase = 'stalled';
    } else if (view.received > 0) {
      clearFiles();
      phase = 'foreign';
    } else if (!canLock()) {
      clearFiles();
      phase = 'unsupported';
    } else {
      phase = files.length ? 'review' : 'idle';
    }
    render();
    arm();
    return !changed;
  }

  async function check(explicit = false) {
    if (explicit) paused = false;
    if (paused || document.hidden || probe || transfer) return;
    const current = new AbortController();
    probe = current;
    try {
      const output = await scope(current.signal);
      if (probe !== current || current.signal.aborted) return;
      if (output.kind === 'denied') {
        forget();
      } else if (output.kind === 'ok') {
        adopt(output.view);
      } else {
        // Do not upload from an unknown or stale view. Keep an original
        // in-memory selection only for a later exact-scope retry.
        phase = liveAccess() ? 'stalled' : 'hidden';
        message = STOPPED;
        render();
        arm();
      }
    } finally {
      if (probe === current) probe = null;
    }
  }

  function select() {
    if (!liveAccess() || started || !['idle', 'review'].includes(phase)) return;
    ui.picker.click();
  }

  ui.picker.addEventListener('change', () => {
    const picked = ui.picker.files;
    if (!liveAccess() || started || !['idle', 'review'].includes(phase) || !picked?.length) {
      ui.picker.value = '';
      return;
    }
    // Check the list length before copying File references. Metadata checks
    // bound all retained originals to expected <= 8, each <= 256 KiB.
    if (picked.length > access.expected - files.length) {
      ui.picker.value = '';
      message = '所选文件超过本批次数量，未加入。请减少后重试。';
      render();
      return;
    }
    const chosen = Array.from(picked);
    ui.picker.value = '';
    const safeName = name => typeof name === 'string' && name.length >= 1 && name.length <= 255
      && name.trim() === name && /\.(txt|log)$/i.test(name) && !/[:/\\\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(name);
    if (chosen.some(file => !safeName(file.name) || file.size < 1 || file.size > MAX_FILE)) {
      message = '仅接受不超过 256 KiB 的 .txt / .log，请重新选择。';
    } else {
      const seen = new Set(files.map(({file}) => JSON.stringify([file.name, file.size, file.lastModified])));
      const proposed = chosen.map(file => JSON.stringify([file.name, file.size, file.lastModified]));
      if (proposed.some(item => seen.has(item)) || new Set(proposed).size !== proposed.length) {
        message = '同一份文件已在本页选择，请选择其他文件。';
      } else {
        files.push(...chosen.map(file => ({file, id: crypto.randomUUID(), acknowledged: false})));
        message = '';
        phase = 'review';
      }
    }
    render();
    if (!ui.upload.hidden) ui.upload.focus();
    else ui.choose.focus();
  });

  function ack(data, count) {
    return liveAccess() && exactFields(data, ACK_FIELDS)
      && data.expected === access.expected && data.received === count
      && typeof data.duplicate === 'boolean' && data.state === (count === data.expected ? 'queued' : 'collecting');
  }

  async function materialize(item) {
    const bytes = new Uint8Array(await item.file.arrayBuffer());
    if (!bytes.length || bytes.length > MAX_FILE || bytes.length !== item.file.size) throw Error();
    const text = new TextDecoder('utf-8', {fatal: true}).decode(bytes);
    if (!text.trim() || /\r/.test(text.replace(/\r\n/g, ''))
        || /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(text.replace(/[\t\r\n]/g, ''))) throw Error();
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 8192) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    }
    return {event_id: item.id, filename: item.file.name, data: btoa(binary)};
  }

  function fail(text = STOPPED) {
    phase = 'stalled';
    message = text;
    render();
    if (!ui.panel.hidden) ui.retry.focus();
    arm();
  }

  async function refreshForSend(current, bound) {
    const fresh = await scope(current.signal);
    if (current.signal.aborted || transfer !== current) return false;
    if (fresh.kind === 'denied') { forget(); return false; }
    if (fresh.kind !== 'ok') { fail(); return false; }
    if (fresh.view.scope !== bound) {
      adopt(fresh.view); // Never retry the old selection under a new grant.
      return false;
    }
    access = fresh.view;
    if (access.received === access.expected) {
      adopt(access);
      ui.status.focus();
      return false;
    }
    const confirmed = files.filter(item => item.acknowledged).length;
    if (access.received < confirmed || access.received > confirmed + (started ? 1 : 0)) {
      clearFiles();
      phase = 'foreign';
      message = RECOVER;
      render();
      arm();
      return false;
    }
    phase = 'uploading';
    message = '';
    render();
    arm();
    return true;
  }

  async function sendFiles() {
    if (transfer || !liveAccess() || files.length !== access.expected) return;
    // An explicit click replaces a focus/visibility probe; it does not get
    // lost behind that probe, and still obtains its own fresh scoped view.
    if (probe) {
      const passive = probe;
      probe = null;
      passive.abort();
    }
    if (!canLock()) {
      clearFiles();
      phase = 'unsupported';
      message = DISABLED;
      render();
      ui.status.focus();
      return;
    }
    const current = new AbortController(), bound = access.scope;
    transfer = current;
    try {
      await navigator.locks.request('dot-attachment-panel:' + bound, {ifAvailable: true}, async lock => {
        if (current.signal.aborted) return;
        if (!lock) { fail('另一个页面正在处理这批附件，请回到发起页面。'); return; }
        if (!await refreshForSend(current, bound)) return;
        const pending = [];
        try {
          // At most eight separately bounded originals/encoded payloads.
          // Validate every remaining original before sending the first.
          for (const item of files) {
            if (current.signal.aborted) return;
            pending.push(item.acknowledged ? null : await materialize(item));
          }
        } catch {
          if (current.signal.aborted) return;
          if (started) fail('原文件无法读取，未重新上传。请保留原页面并检查文件。');
          else {
            phase = 'review';
            message = '至少一份文件不是可读取的 UTF-8 文本，没有上传。请取消选择后更换。';
            render();
            ui.cancel.focus();
          }
          return;
        }
        for (let index = 0; index < pending.length; index++) {
          if (!pending[index]) continue;
          if (current.signal.aborted) return;
          if (!liveAccess() && !await refreshForSend(current, bound)) return;
          started = true;
          render();
          const reply = await request(ATTACH_UPLOAD, pending[index], {[ATTACH_PROOF]: access.proof},
            current.signal, 16000);
          pending[index] = null;
          if (current.signal.aborted || transfer !== current) return;
          if (reply.kind === 'denied') {
            // A denial may also mean lost receipt or a busy writer. Ask
            // only the scoped status again, never automatically resubmit.
            const fresh = await scope(current.signal);
            if (current.signal.aborted || transfer !== current) return;
            if (fresh.kind === 'denied') { forget(); return; }
            if (fresh.kind === 'ok') {
              adopt(fresh.view);
              if (fresh.view.scope !== bound || phase === 'done' || phase === 'foreign') return;
            }
            fail();
            return;
          }
          if (reply.kind !== 'ok' || !ack(reply.payload, index + 1)) { fail(); return; }
          files[index].acknowledged = true;
          access.received = reply.payload.received;
          render();
        }
        clearFiles();
        phase = 'done';
        message = '';
        render();
        ui.status.focus();
      });
    } catch {
      if (!current.signal.aborted && transfer === current) fail();
    } finally {
      if (transfer === current) {
        transfer = null;
        arm();
      }
    }
  }

  ui.choose.addEventListener('click', select);
  ui.cancel.addEventListener('click', () => {
    if (started || transfer) return;
    clearFiles();
    phase = 'idle';
    message = '';
    render();
    ui.choose.focus();
  });
  ui.upload.addEventListener('click', () => { void sendFiles(); });
  ui.retry.addEventListener('click', () => { void (started ? sendFiles() : check(true)); });
  window.addEventListener('focus', () => { void check(); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopTimers();
    else { render(); void check(); }
  });
  void check();
  return Object.freeze({check: () => check(true), close: () => forget(true)});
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

const attachmentPanel = mountAttachmentPanel();
button.addEventListener('click', () => {
  if (link) attachmentPanel?.close();
  else void attachmentPanel?.check();
  void connect();
});
window.addEventListener('pagehide', () => {
  attachmentPanel?.close();
  reset('closed');
  previous = null;
});
if (secure) void connect();
else render('insecure');
