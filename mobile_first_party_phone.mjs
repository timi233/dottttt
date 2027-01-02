/* First-party phone page. Only mount on the verified private HTTPS origin,
 * with the loopback-independent static assets and browser SEND adapter behind
 * it. The page accepts no credentials or selected thread from URLs or storage. */
import {mountMobileConversationComposer, SEND_NOT_STARTED} from './mobile_conversation_composer.mjs';

const BOOT = '/api/mobile/chat/bootstrap';
const SEND = '/api/mobile/chat/send';
const REPLY = '/api/mobile/chat/reply';
const ACK = '/api/mobile/chat/ack';
const CSRF = 'x-dot-mobile-chat-csrf';
const BOOT_MARKER = 'x-dot-mobile-chat-bootstrap';
const THREAD = /^[a-f0-9]{32}$/;
const TOKEN = /^[A-Za-z0-9_-]{66}$/;
const OP = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const BOOT_KEYS = ['thread_id', 'expires_at', 'send_csrf', 'reply_csrf'];
const STATES = new Set(['pending', 'running', 'complete', 'failed', 'unknown', 'superseded', 'expired']);
const NOTICE = {
  checking: ['正在检查连接', '核对这台设备和电脑选定的会话。'],
  unavailable: ['未获得续聊权限', '这台手机暂不能发消息，也看不到电脑上的会话。'],
  ready: ['已核对当前会话', '可以发消息。其他会话和附件不会出现在这里。'],
  directReplyShown: ['本条回复已显示', '要写下一条，请点「继续提问」重新核对原会话。不会重发上一条。'],
  returnPending: ['连接待重新核对', '仍可编辑本页输入。发送前会重新核对原会话，不会自动发送。'],
  recoverable: ['上一条回复可取回', '仍是你在电脑获准的对话。点「找回上一条」才会读取，不会重发。'],
  offline: ['暂时联系不上电脑', '先确认电脑上的私有服务已启动。如果刚重启，请使用电脑给你的最新地址。'],
  unsent: ['消息没有发出', '草稿还在本页。确认连接恢复后，再手动点「发送」。刷新或断开此页会清除草稿。'],
  rechecking: ['正在重新核对会话', '核对通过后才会发送这条消息。'],
  submitting: ['正在提交消息', '请等电脑确认，不用重复发送。'],
  retrieving: ['电脑已收到消息', '正在取回回复，不用重发。'],
  waiting: ['电脑已收到消息', '回复还没就绪。稍后点「查看回复」，不用重发。'],
  retry: ['连接暂时中断', '还不能确定是否送达。请先点「查看回复」，不用另发一条。'],
  relayReview: ['等待人工确认', '这条消息还没进入电脑上的对话。稍后点「查看回复」可核对进展。'],
  relayDeclined: ['本次未获批准', '消息没有进入电脑上的对话。可以在本页查看原文。'],
  relayQueued: ['尚未确认送达', '已交给转发服务，等待电脑取走。点「查看回复」只查这条消息。'],
  relayUnconfirmed: ['尚未确认送达', '转发已开始，电脑尚未确认收到。无需重新发送。'],
  relayExpired: ['未送达，等待超时', '这条消息没有送达。你仍可查看原文。'],
  relayReviewExpired: ['等待超时', '请到电脑核对处理结果。你仍可查看原文，不会自动重发。'],
  relayUnknown: ['送达结果未知', '先在电脑核对。本页不会重发原消息。'],
  relayClaimed: ['回复已被取回', '这一条回复已结束，不会重复领取。'],
  recoveryUnavailable: ['这条回复已无法取回', '请在电脑的原对话核对。这页不会重发原消息。'],
  recoveryNextChecking: ['正在核对能否继续', '只核对当前授权，没有发送新消息。'],
  recoveryNextInterrupted: ['返回后请重新核对', '已显示的回复还在。请再点一次「继续提问」，核对后再写下一条。'],
  recoveryNextOffline: ['暂时无法核对续聊权限', '已取回的回复仍留在本页。连接恢复后再试。'],
  recoveryNextHeld: ['还有回复没有取回', '上一条回复尚未结束，暂不能在本页发送新消息。'],
  recoveryAckPending: ['回复已显示，取回状态待确认',
    '连接恢复后再点「继续提问」，只确认已显示的这条回复，不会重新读取或重发。也可以在电脑的原对话继续。'],
  recoveryAckChecking: ['正在确认已取回的回复', '确认这条已显示的回复并核对续聊权限，不会读取正文或发送新消息。'],
  relayComplete: ['本次回复已取回', '回复只留在本页。要发新消息，请先在电脑核对续聊权限。'],
  relayDraft: ['已取回为草稿', '留在本页，尚未发送。内容确认后可以手动发送。'],
  relayDraftHeld: ['本次请求已结束', '原文仅供查看。要再次提交，请在电脑重新开启审核。'],
  relayBusy: ['本次没有发送', '这个会话还有请求未结束。草稿留在本页，稍后可手动发送。'],
  relayFull: ['本次没有发送', '这次授权的发送次数已用完。草稿留在本页，请在电脑核对授权。'],
  readInterrupted: ['暂未取回回复', '稍后点「查看回复」，只查询这条消息，不会重新发送。'],
  closed: ['本页已断开', '本页的输入和回复已清除。可以重新检查连接。'],
  changed: ['当前会话已变更', '原本的输入和回复已清除。重新检查后可打开新会话。'],
  draftRefused: ['这条草稿没有发出', '发送前未能确认续聊权限，草稿没有发出，已从本页清除。请先在电脑核对授权。'],
  draftChanged: ['当前会话已变更', '这条草稿没有发出，也不会转到新会话。点「检查连接」可打开新会话。'],
  turnChanged: ['当前会话已变更', '上一条消息可能已送达。请先到电脑的原对话核对，不要重发。本页内容已清除，不会带到新会话。'],
  turnUnconfirmed: ['续聊权限或回复未能确认', '上一条消息可能已送达。先到电脑的原对话核对，不要重发。如果已有消息但没有回复，请检查电脑上的模型服务。确认续聊权限后，再点「检查连接」。本页内容已清除。'],
  refused: ['续聊权限或回复未能确认', '本页的输入和回复已清除。请在电脑上核对授权；原配对失效时，可以打开配对页。'],
  insecure: ['需要电脑提供的私有链接', '此页面未通过受信任的 HTTPS 打开，不会连接电脑。'],
  unsupported: ['当前浏览器不能续聊', '请用手机的系统浏览器打开电脑提供的链接。没有发送消息。'],
};

const root = document.getElementById('mobile-composer');
// This marker comes from the pinned, explicitly configured listener's HTML.
// Query/fragment, storage and server-selected values cannot enable the path.
const coordinated = root.closest('main')?.dataset.chatMode === 'coordinator';
const supportsHistory = !coordinated && root.closest('main')?.dataset.historyPanel === 'on';
const title = document.getElementById('connection-title');
const detail = document.getElementById('connection-detail');
const button = document.getElementById('connection-action');
const pairLink = document.getElementById('connection-pair');
const guide = document.getElementById('connection-guide');
const composer = mountMobileConversationComposer(root, {
  prepareNewMessage: recheckContinuation,
  onReplyShown: coordinated ? undefined : () => render('directReplyShown'),
  onReturnToEditor: coordinated ? (key, canSend) => {
    if (key === 'again' && link) link.recovering = null;
    render(key !== 'revise' ? 'ready' : canSend ? 'relayDraft' : 'relayDraftHeld');
  } : undefined,
});
const secureLink = location.protocol === 'https:' && isSecureContext;
// Keep these required capabilities aligned with mobile_first_party_pair.mjs.
const canContinueInBrowser = typeof globalThis.crypto?.randomUUID === 'function'
  && typeof Object.hasOwn === 'function' && typeof globalThis.AbortController === 'function'
  && typeof globalThis.fetch === 'function' && typeof globalThis.TextEncoder === 'function';
const secure = secureLink && canContinueInBrowser;
const startupUnavailable = secureLink ? 'unsupported' : 'insecure';

let link = null, previous = null, probe = null, pendingRestore = null;
let connectionState = null, directInterruption = 0;
const notPaired = () => ({status: 'denied'});
const offline = () => ({status: 'offline'});

function render(state) {
  connectionState = state;
  const [label, message] = NOTICE[state];
  title.textContent = label;
  const coordinatorCopy = {
    ready: '本条消息与回复会经过转发服务，该服务可以读取。完整会话保存在电脑。',
    offline: '暂时联系不到转发服务。检查此设备网络后再试，不会自动发送。',
    retry: '无法确定电脑是否收到。可以查看本次操作的状态，不会自动发送。',
  };
  detail.textContent = coordinated ? coordinatorCopy[state] || message : supportsHistory && state === 'unavailable'
    ? '这台手机暂不能发消息。查看最近对话需要电脑另行授权。' : message;
  // Long replies put the page banner many screens above Continue. Repeat
  // the existing check outcome at that action without another announcement.
  if (!coordinated) {
    const nextStep = state === 'recoveryNextChecking' ? '没有发送新消息。'
      : state === 'recoveryNextOffline' ? '回复仍在。连接恢复后，再点「继续提问」。'
      : state === 'recoveryNextInterrupted' ? '回复仍在。请再点「继续提问」。' : '';
    composer.setContinuationNotice(nextStep ? label + '。' + nextStep : '');
  }
  button.textContent = link ? '断开此页' : '检查连接';
  // Natively disabling a focused retry moves keyboard focus to the document.
  // Keep that control in place while the probe owns it; never call focus().
  const checking = state === 'checking';
  button.disabled = !secure || (checking && document.activeElement !== button);
  if (checking) button.setAttribute('aria-disabled', 'true');
  else button.removeAttribute('aria-disabled');
  // A denial does not identify the pairing, grant, or workspace state.
  // Show both conditional next steps, never a claim about the computer.
  const showGuide = ['unavailable', 'turnUnconfirmed', 'draftRefused'].includes(state);
  guide.hidden = !secure || !showGuide;
  pairLink.hidden = !secure || (!showGuide && state !== 'refused');
}

function reset(state, revoked = false) {
  if (['changed','turnChanged','draftChanged'].includes(state)) historyPanel?.close();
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
    old.ack = null;
    old.recovering = null;
    old.continuation?.abort();
    old.continuation = null;
    old.operation = null;
    old.onRevoke = null;
  }
  if (revoked && revoke) revoke();
  else composer.disconnect({revoked});
  render(state);
}

async function request(path, body, headers, outer, timeout, maxBytes = 0) {
  if (!secure || outer?.aborted) return {kind: 'offline'};
  const controller = new AbortController();
  const cancel = () => controller.abort();
  outer?.addEventListener('abort', cancel, {once: true});
  const timer = setTimeout(cancel, timeout);
  try {
    // On WebKit no-referrer can also suppress Origin on same-origin POST.
    // Send only the origin to this fixed same-origin route, never page paths.
    const response = await fetch(path, {method: 'POST', mode: 'same-origin',
      credentials: 'same-origin', cache: 'no-store', redirect: 'error', referrerPolicy: 'strict-origin', signal: controller.signal,
      headers: {'Content-Type': 'application/json', ...headers}, body: JSON.stringify(body)});
    if (response.status === 401 || response.status === 403) return {kind: 'denied'};
    if (response.status !== 200 || response.type !== 'basic'
        || !/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(response.headers.get('Content-Type') || '')) {
      return {kind: 'offline'};
    }
    if (maxBytes) {
      const length = response.headers.get('Content-Length');
      if (!/^[1-9][0-9]{0,4}$/.test(length || '') || Number(length) > maxBytes) return {kind: 'offline'};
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
  const keys = coordinated ? [...BOOT_KEYS, 'generation', 'ack_csrf'] : BOOT_KEYS;
  const hint = coordinated && data && typeof data === 'object' && Object.hasOwn(data, 'recoverable_reply');
  if (hint) keys.push('recoverable_reply');
  const recovery = hint ? data.recoverable_reply : null;
  if (!exactFields(data, keys) || typeof data.thread_id !== 'string' || !THREAD.test(data.thread_id)
      || !Number.isSafeInteger(data.expires_at) || data.expires_at <= 0
      || typeof data.send_csrf !== 'string' || !TOKEN.test(data.send_csrf)
      || typeof data.reply_csrf !== 'string' || !TOKEN.test(data.reply_csrf)
      || data.send_csrf === data.reply_csrf
      || hint && (!exactFields(recovery, ['operation_id', 'can_continue']) || typeof recovery.operation_id !== 'string'
        || recovery.operation_id.length !== 36 || !OP.test(recovery.operation_id) || typeof recovery.can_continue !== 'boolean')
      || coordinated && (typeof data.generation !== 'string' || !THREAD.test(data.generation)
        || typeof data.ack_csrf !== 'string' || !TOKEN.test(data.ack_csrf)
        || data.ack_csrf === data.send_csrf || data.ack_csrf === data.reply_csrf)) return {kind: 'denied'};
  // Bound retention to less than the wire's 60 seconds, and to the server's
  // advertised remaining window when the trusted listener supplies a Date.
  // The server remains authoritative if clocks disagree or the window closes.
  const date = Date.parse(response.serverDate || '');
  const remaining = Number.isFinite(date) ? data.expires_at * 1000 - date - 1000 : 50000;
  const until = performance.now() + Math.max(0, Math.min(50000, remaining));
  return {kind: 'ok', thread: data.thread_id,
    send: {value: data.send_csrf, until}, reply: {value: data.reply_csrf, until},
    generation: coordinated ? data.generation : null,
    ack: coordinated ? {value: data.ack_csrf, until} : null,
    recoverable: recovery};
}

function live(token) {
  return !!token && performance.now() < token.until;
}


/* Attachment selection is opt-in on this exact local host, independent of
 * chat. A fresh batch grant is needed before rendering any upload controls.
 * Files, event IDs, equality marker and proof live only in this page. */
function mountAttachmentPanel() {
  if (!secure || coordinated || root.closest('main')?.dataset.attachmentPanel !== 'on') return null;
  const ATTACH_BOOT = '/api/mobile/attachments/bootstrap';
  const ATTACH_UPLOAD = '/api/mobile/attachments/upload';
  const ATTACH_MARKER = 'x-dot-mobile-attachments-bootstrap';
  const ATTACH_PROOF = 'x-dot-mobile-attachments-proof';
  const RESULT_BOOT = '/api/mobile/attachments/result/bootstrap';
  const RESULT_READ = '/api/mobile/attachments/result/read';
  const RESULT_MARKER = 'x-dot-mobile-attachment-result-bootstrap';
  const RESULT_PROOF = 'x-dot-mobile-attachment-result-proof';
  const BOOT_FIELDS = ['expected', 'received', 'expires_at', 'upload_proof', 'view_scope'];
  const ACK_FIELDS = ['expected', 'received', 'state', 'duplicate'];
  const VIEW_SCOPE = /^[a-f0-9]{64}$/;
  const MAX_FILE = 256 * 1024;
  const EMPTY = '只支持 UTF-8 的 .txt / .log，每份不超过 256 KiB。收齐才会开始处理。';
  const RECOVER = '这个页面没有原批次的上传记录。请回到原页面继续，或请电脑新建一批；这里不会补传新文件。';
  const STOPPED = '暂时无法核对接收情况，没有自动重试。';
  const DISABLED = '此浏览器无法锁定本次上传，请换一个支持的浏览器。';
  const PICKER_CHANGED = '附件授权已变更。上次打开的选择未加入，请重新选择。';
  const ui = {};
  for (const name of ['panel', 'count', 'progress', 'status', 'files', 'same-name', 'picker', 'choose', 'cancel', 'upload', 'retry', 'correction', 'remove-options', 'move-options', 'move-caption', 'replace-options']) {
    ui[name] = document.getElementById('attachment-' + name);
  }

  let access = null, rememberedScope = null, files = [], started = false;
  let phase = 'hidden', message = '', paused = false, probe = null, transfer = null;
  let pendingPicker = null, paintedFiles = [];
  let poll = 0, expiry = 0;
  let resultAccess = null, disclosed = null, resultRequest = null, resultTimer = 0;
  // A failed read keeps only an in-page pointer, never a proof or a field value.
  let resultRetry = null, openingResult = false, paintedDisclosure = null;
  const resultUI = Object.fromEntries(['result', 'result-title', 'open-result', 'close-result', 'result-status', 'result-fields', 'result-guide']
    .map(name => [name, document.getElementById('attachment-' + name)]));
  const resultStatus = {'missing': '未找到精确匹配', 'ambiguous': '找到多处，无法唯一确定',
    'not-shared': '此字段没有可在手机显示的值'};

  function resultAllowed() {
    return resultAccess && phase === 'done' && !document.hidden && liveAccess()
      && resultAccess.viewScope === access.scope && performance.now() < resultAccess.deadline;
  }

  function retryableResult() {
    return resultRetry && phase === 'done' && liveAccess() && !document.hidden
      && resultRetry.viewScope === access.scope;
  }

  // Count only the fields already validated and disclosed to this phone.
  // A withheld value may be empty or unsuitable; do not imply it exists.
  function fieldOutcomeSummary(rows) {
    const counts = {found: 0, missing: 0, ambiguous: 0, 'not-shared': 0};
    for (const row of rows) counts[row.state]++;
    const labels = {missing: '未找到', ambiguous: '多处匹配', 'not-shared': '手机端不显示'};
    const other = Object.entries(labels).filter(([state]) => counts[state])
      .map(([state, label]) => label + ' ' + counts[state] + ' 个');
    return '原值可核对：' + counts.found + '/' + rows.length + ' 个字段'
      + (other.length ? '；' + other.join('，') : '') + '。';
  }

  function paintResult() {
    const box = resultUI.result;
    const retry = !!retryableResult();
    const visible = !!resultAllowed() || retry;
    const fields = resultUI['result-fields'];
    const action = resultUI['open-result'];
    const focused = box.contains(document.activeElement);
    box.hidden = !visible;
    if (phase === 'done' && liveAccess() && !ui.panel.hidden) {
      // Metadata polling isn't a new receipt. Keep the live region's text
      // node (and a reader's selection) unless its actual meaning changed.
      const receipt = message || '电脑已收齐 ' + access.expected + ' 个附件。' + (retry ? '无需再次上传。' : visible
        ? '已授权查看本批次结果。' : '收齐不代表处理完成，电脑端可以查看任务状态。');
      if (ui.status.textContent !== receipt) ui.status.textContent = receipt;
    }
    const shown = visible && !retry && disclosed && disclosed.generation === resultAccess?.generation
      && performance.now() < disclosed.deadline;
    resultUI['result-guide'].hidden = !shown;
    resultUI['close-result'].hidden = !shown;
    if (!shown) {
      paintedDisclosure = null;
      fields.replaceChildren();
      fields.hidden = true;
    }
    if (!visible) {
      action.hidden = true;
      action.disabled = false;
      action.removeAttribute('aria-disabled');
      resultUI['result-status'].textContent = '';
      if (focused && !ui.panel.hidden) ui.status.focus({preventScroll: true});
      return;
    }
    action.hidden = !!shown;
    // Disabling a focused native button sends keyboard focus back to the
    // document. Keep this exact action focused during its pending read;
    // aria-disabled communicates the wait and the click guard prevents a
    // second request. An unrelated focused control is never moved here.
    action.disabled = openingResult && document.activeElement !== action;
    if (openingResult) action.setAttribute('aria-disabled', 'true');
    else action.removeAttribute('aria-disabled');
    action.textContent = retry ? '重新查看结果' : '查看结果';
    const caption = shown
      ? fieldOutcomeSummary(disclosed.fields) + '按原文字段核对，未调用模型。'
      : openingResult ? '正在核对授权…' : retry ? '结果暂未取回。连接恢复后点「重新查看结果」，只读取这一批的结果，不会重传附件。'
      : '只显示电脑授权的字段和来源位置。';
    // Do not reannounce the same status after a foreground refresh.
    if (resultUI['result-status'].textContent !== caption) resultUI['result-status'].textContent = caption;
    // Replacing unchanged nodes collapses the browser's text selection while
    // someone is copying a field. Only reuse nodes for the same live read;
    // expiry, loss of access or a new grant still removes them above.
    if (shown && paintedDisclosure !== disclosed) {
      fields.replaceChildren(...disclosed.fields.map(row => {
        const item = document.createElement('li');
        const label = item.appendChild(document.createElement('strong'));
        const value = item.appendChild(document.createElement('p'));
        label.textContent = row.label;
        value.textContent = row.state === 'found' ? row.value : resultStatus[row.state];
        if (row.state === 'found') {
          const source = item.appendChild(document.createElement('small'));
          source.textContent = '附件 ' + row.source.attachment + ' · 第 ' + row.source.line + ' 行';
        }
        return item;
      }));
      fields.hidden = false;
      paintedDisclosure = disclosed;
    }
  }

  function clearResult(retry = null) {
    resultRetry = retry;
    const pending = resultRequest;
    resultRequest = resultAccess = disclosed = null;
    pending?.abort();
    openingResult = false;
    clearTimeout(resultTimer);
    resultTimer = 0;
    paintResult();
  }

  function armResult() {
    clearTimeout(resultTimer);
    if (!resultAllowed()) return;
    const end = Math.min(resultAccess.deadline, disclosed?.deadline ?? Infinity);
    resultTimer = setTimeout(() => {
      if (!resultAllowed()) clearResult();
      else {
        disclosed = null;
        paintResult();
        armResult();
      }
    }, Math.max(1, Math.ceil(end - performance.now())));
  }

  function safeLiteral(value) {
    return typeof value === 'string' && value.length >= 1 && value.length <= 192
      && value.trim() === value && /[\p{L}\p{N}]/u.test(value)
      && /^[\p{L}\p{M}\p{N} .–—，,、%％-]+$/u.test(value)
      && !/(?:^|[^\p{Nd}])\.|\.(?:[^\p{Nd}]|$)/u.test(value)
      && new TextEncoder().encode(value).length <= 192;
  }

  function validResult(payload, grant) {
    if (!exactFields(payload, ['result_scope', 'fields']) || payload.result_scope !== grant.generation
        || !Array.isArray(payload.fields) || payload.fields.length < 1 || payload.fields.length > 8) return false;
    return payload.fields.every(row => {
      if (!exactFields(row, ['label', 'state', 'value', 'source']) || !safeLiteral(row.label)) return false;
      if (row.state !== 'found') return typeof row.state === 'string' && Object.hasOwn(resultStatus, row.state)
        && row.value === null && row.source === null;
      return safeLiteral(row.value) && exactFields(row.source, ['attachment', 'line'])
        && Number.isInteger(row.source.attachment) && row.source.attachment >= 1
        && row.source.attachment <= grant.expected && Number.isInteger(row.source.line)
        && row.source.line >= 1 && row.source.line <= MAX_FILE + 1;
    });
  }

  function resultGrant(boot, bound) {
    const entry = boot.payload;
    const left = entry?.expires_at * 1000 - Date.parse(boot.serverDate || '') - 1000;
    if (boot.kind !== 'ok' || !exactFields(entry, ['expires_at', 'result_proof', 'result_scope', 'view_scope'])
        || !Number.isSafeInteger(entry.expires_at) || !Number.isFinite(left) || left <= 0
        || typeof entry.result_proof !== 'string' || !TOKEN.test(entry.result_proof)
        || typeof entry.result_scope !== 'string' || !VIEW_SCOPE.test(entry.result_scope)
        || entry.view_scope !== bound) return null;
    return {deadline: performance.now() + Math.min(44000, left),
      generation: entry.result_scope, viewScope: bound, expected: access.expected};
  }

  async function syncResult(open = false) {
    if (paused || phase !== 'done' || !liveAccess() || document.hidden) return;
    if (resultRequest) {
      if (!open || openingResult) return;
      resultRequest.abort();
    }
    if (open && !resultAllowed() && !retryableResult()) { clearResult(); return; }
    const current = new AbortController();
    resultRequest = current;
    openingResult = open;
    const bound = access.scope;
    const currentGeneration = resultRetry?.generation ?? resultAccess?.generation;
    const interrupted = () => {
      // Transient loss isn't evidence that the batch was unprocessed, nor that
      // access is still allowed. A new click must acquire a new proof.
      // The owner may already have granted this batch even when the user
      // has not yet tapped its result. Keep its pointer, never its proof.
      if (currentGeneration) {
        clearResult({viewScope: bound, generation: currentGeneration});
      } else clearResult();
    };
    const active = () => resultRequest === current && !current.signal.aborted && !document.hidden
      && phase === 'done' && liveAccess() && bound === access.scope;
    paintResult();
    try {
      const boot = await request(RESULT_BOOT, {}, {[RESULT_MARKER]: 'v1'}, current.signal, 4500, 1024);
      if (!active()) return;
      if (boot.kind === 'offline') { interrupted(); return; }
      const grant = resultGrant(boot, bound);
      if (!grant) { clearResult(); return; }
      if (resultAccess?.generation !== grant.generation) disclosed = null;
      if (resultRetry?.generation !== grant.generation) resultRetry = null;
      resultAccess = grant;
      armResult();
      if (!open || currentGeneration !== grant.generation) return; // New generation requires a new click.
      const answer = await request(RESULT_READ, {}, {[RESULT_PROOF]: boot.payload.result_proof}, current.signal, 4500, 8192);
      if (!active()) return;
      if (answer.kind === 'offline') { interrupted(); return; }
      if (!resultAllowed() || answer.kind !== 'ok' || !validResult(answer.payload, grant)) { clearResult(); return; }
      // Even a genuinely authorized 200 can spend time in transit. Before
      // first paint, ask for the current metadata again; no second READ and
      // no upload/send. Never extend the old response's disclosure deadline.
      const remaining = Math.floor(grant.deadline - performance.now());
      if (remaining <= 0) { clearResult(); return; }
      const latest = await request(RESULT_BOOT, {}, {[RESULT_MARKER]: 'v1'}, current.signal,
        Math.min(4500, remaining), 1024);
      if (!active()) return;
      if (latest.kind === 'offline') { interrupted(); return; }
      const fresh = resultGrant(latest, bound);
      if (!fresh || !resultAllowed()) { clearResult(); return; }
      if (fresh.generation !== grant.generation || fresh.expected !== grant.expected) {
        // Same batch is not same decision. Leave just the new read action;
        // this click did not authorize opening it.
        disclosed = resultRetry = null;
        resultAccess = fresh;
        return;
      }
      const deadline = Math.min(grant.deadline, fresh.deadline);
      if (performance.now() >= deadline) { clearResult(); return; }
      resultRetry = null;
      resultAccess = fresh;
      disclosed = {generation: grant.generation, deadline, fields: answer.payload.fields};
      const returnFocus = document.hasFocus() && document.activeElement === resultUI['open-result'];
      paintResult();
      // The control is now hidden because its fields are visible. Advance
      // focus only from that control, never steal it from a person who moved
      // to the composer, help or other action while this read was in flight.
      if (returnFocus) resultUI['result-title'].focus();
    } finally {
      if (resultRequest === current) {
        resultRequest = null;
        openingResult = false;
        paintResult();
        armResult();
      }
    }
  }

  resultUI['open-result'].addEventListener('click', () => { if (!openingResult) void syncResult(true); });

  // A reader can put the original field values away without losing an
  // unsent chat draft. Drop the disclosure; opening again still goes
  // through the existing explicit read and all its current-scope checks.
  function putResultAway() {
    const close = resultUI['close-result'];
    if (close.hidden || !disclosed) return;
    const focused = document.activeElement === close || document.activeElement === resultUI['result-title'];
    disclosed = null;
    paintResult();
    if (focused && !resultUI['open-result'].hidden) resultUI['open-result'].focus();
  }
  resultUI['close-result'].addEventListener('click', putResultAway);
  // Focus lands on the heading after an explicit read. A keyboard reader
  // copying the open report needs only its displayed fields and citations,
  // never the surrounding conversation or an unrelated draft.
  const heading = resultUI['result-title'];
  heading.addEventListener('keydown', event => {
    const fields = resultUI['result-fields'];
    if (event.target !== heading || document.activeElement !== heading || resultUI.result.hidden ||
        fields.hidden || !fields.childElementCount || !disclosed || event.defaultPrevented ||
        event.isComposing || event.keyCode === 229 || event.altKey || event.shiftKey ||
        event.ctrlKey === event.metaKey || event.key.toLowerCase() !== 'a') return;
    const selection = window.getSelection();
    if (!selection) return;
    event.preventDefault();
    selection.selectAllChildren(fields);
  });
  // Reading starts at the heading. Let a keyboard user close a long report
  // right there, without scrolling down or borrowing Escape from the draft.
  resultUI.result.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        event.target !== document.activeElement ||
        (event.target !== resultUI['result-title'] && event.target !== resultUI['close-result']) ||
        resultUI['close-result'].hidden || !disclosed) return;
    event.preventDefault();
    putResultAway();
  });

  function closeCorrection() {
    ui.correction.open = false;
    for (const options of [ui['remove-options'], ui['move-options'], ui['replace-options']])
      if (options.hasChildNodes()) options.replaceChildren();
  }

  ui.correction.addEventListener('toggle', () => {
    // Rebuilt or closed controls cannot receive a delayed replacement picker.
    if (pendingPicker?.replacement && !pendingPicker.replacement.single) pendingPicker = null;
    const options = ui['remove-options'], moves = ui['move-options'];
    options.replaceChildren();
    moves.replaceChildren();
    ui['replace-options'].replaceChildren();
    if (!ui.correction.open || ui.correction.hidden || !liveAccess() || started || phase !== 'review') return;
    // Only the explicit, current choice may clear a staged in-page reference.
    // An ordinal and byte count distinguish equal names without reading bytes.
    const scope = access.scope;
    const choiceFor = (verb, item, at) => {
      const choice = document.createElement('button');
      choice.type = 'button';
      // A filename reads in its own direction, just as in the review list.
      // Keep the surrounding action, slot number and byte count in UI order.
      const name = document.createElement('bdi');
      name.textContent = item.file.name;
      choice.append(verb + '第 ' + (at + 1) + ' 份 · ', name, '（' + item.file.size + ' 字节）');
      return choice;
    };
    const stillCurrent = (choice, item, at) => choice.isConnected && ui.correction.open
      && !ui.correction.hidden && liveAccess() && access.scope === scope && phase === 'review'
      && !started && !transfer && files[at] === item;
    ui['replace-options'].replaceChildren(...files.map((item, at) => {
      const choice = choiceFor('替换', item, at);
      choice.addEventListener('click', () => {
        if (stillCurrent(choice, item, at)) select({at, id: item.id});
      });
      return choice;
    }));
    // Reorder the original entries (including their upload event IDs), never
    // recreate them from matching filenames or read bytes in the review UI.
    moves.replaceChildren(...files.slice(1).map((item, before) => {
      const at = before + 1, neighbor = files[before];
      const choice = choiceFor('上移', item, at);
      choice.addEventListener('click', () => {
        if (!stillCurrent(choice, item, at) || files[before] !== neighbor) return;
        pendingPicker = null;
        [files[before], files[at]] = [item, neighbor];
        message = '第 ' + (at + 1) + ' 份已移至第 ' + (before + 1) + ' 份，尚未上传。';
        render();
        ui.correction.querySelector('summary').focus();
      });
      return choice;
    }));
    options.replaceChildren(...files.map((item, index) => {
      const choice = choiceFor('移除', item, index);
      choice.addEventListener('click', () => {
        if (!stillCurrent(choice, item, index)) return;
        pendingPicker = null;
        files.splice(index, 1);
        message = '已移除第 ' + (index + 1) + ' 份，保留 ' + files.length + ' 份；可继续选择。';
        render();
        ui.choose.focus();
      });
      return choice;
    }));
  });

  // The native picker supplies only names and byte counts, not source paths.
  // Keep literal filename rows intact for selection/copy. Only add a hint
  // for ambiguous names; equal metadata is never proof of equal originals.
  function showSameNameHint(entries) {
    const hint = ui['same-name'];
    const names = new Map();
    entries.forEach(({file}, i) => {
      if (!names.has(file.name)) names.set(file.name, []);
      names.get(file.name).push({at: i + 1, size: file.size});
    });
    const groups = [...names.values()].filter(group => group.length > 1);
    const tied = groups.some(group => new Set(group.map(x => x.size)).size < group.length);
    const text = groups.length ? '同名文件：' + groups.map(group => group.map(x =>
      '第 ' + x.at + ' 份：' + x.size + ' 字节').join('、')).join('；') + '。' +
      (tied ? '有文件名称和大小都相同，仅凭这些信息无法区分。' : '') : '';
    if (hint.textContent !== text) hint.textContent = text;
    hint.hidden = !text;
    if (text) ui.files.setAttribute('aria-describedby', hint.id);
    else ui.files.removeAttribute('aria-describedby');
  }

  // When the filename list itself is focused, Select All means the names
  // in review, not neighboring messages, controls or the unfinished draft.
  // Leave ordinary Copy and all editor shortcuts to the browser.
  ui.files.addEventListener('keydown', event => {
    const list = ui.files;
    if (event.target !== list || document.activeElement !== list || ui.panel.hidden || list.hidden ||
        !list.childElementCount || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.shiftKey || event.ctrlKey === event.metaKey || event.key.toLowerCase() !== 'a') return;
    const selection = window.getSelection();
    if (!selection) return;
    event.preventDefault();
    selection.selectAllChildren(list);
  });

  function clearFileRows() {
    showSameNameHint([]);
    ui.correction.hidden = true;
    closeCorrection();
    paintedFiles = [];
    if (ui.files.hasChildNodes()) ui.files.replaceChildren();
  }

  function clearFiles() {
    files = [];
    started = false;
    pendingPicker = null;
    ui.picker.value = '';
    clearFileRows();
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
      clearFileRows();
      ui.count.textContent = '';
      ui.status.textContent = '';
      clearResult();
      return;
    }
    const {expected, received} = access;
    const editing = !started && (phase === 'idle' || phase === 'review');
    const replaceSingle = editing && expected === 1 && files.length === 1;
    const maySelect = editing && (files.length < expected || replaceSingle);
    ui.count.textContent = received + ' / ' + expected + ' 已收到';
    ui.progress.max = expected;
    ui.progress.value = received;
    ui.choose.hidden = !maySelect;
    const chooseLabel = replaceSingle ? '更换这份附件' : '选择附件';
    if (ui.choose.textContent !== chooseLabel) ui.choose.textContent = chooseLabel;
    ui.cancel.hidden = !editing || files.length === 0;
    ui.upload.hidden = !editing || files.length !== expected;
    ui.retry.hidden = phase !== 'stalled';
    ui.retry.textContent = started ? '重试未确认的附件' : '重新检查附件权限';
    ui.upload.textContent = '上传 ' + expected + ' 个附件';
    // In a multi-file batch the first staged original can already be
    // wrong. Let the reader correct it without discarding it first. A
    // one-file grant keeps its existing dedicated replacement action.
    ui.correction.hidden = !editing || expected === 1 || !files.length;
    const canMove = files.length > 1;
    const summary = ui.correction.querySelector('summary');
    const correctionLabel = canMove ? '替换、调整顺序或移除一份' : '替换或移除已选的一份';
    if (summary.textContent !== correctionLabel) summary.textContent = correctionLabel;
    ui['move-options'].hidden = !canMove;
    ui['move-caption'].hidden = !canMove;
    ui.files.hidden = !editing || files.length === 0;
    if (!ui.files.hidden) {
      // A same-scope metadata refresh cannot invalidate reading or selecting
      // these exact in-page filenames. Reuse rows only for the unchanged
      // ordered selection references, never on matching names or bytes.
      if (paintedFiles.length !== files.length || ui.files.childElementCount !== files.length
          || files.some((item, i) => item !== paintedFiles[i])) {
        closeCorrection();
        ui.files.replaceChildren(...files.map(({file}) => {
          const row = document.createElement('li');
          row.textContent = file.name;
          return row;
        }));
        showSameNameHint(files);
        paintedFiles = [...files];
      }
    } else {
      clearFileRows();
    }
    const copy = {
      idle: EMPTY,
      review: files.length === expected ? '已选齐。上传前可以取消选择。'
        : '已选 ' + files.length + ' 个，还需选择 ' + (expected - files.length) + ' 个。',
      uploading: received ? '正在上传剩余附件…' : '正在核对文件并发送…',
      stalled: STOPPED,
      foreign: RECOVER,
      unsupported: DISABLED,
    };
    if (phase === 'done') {
      paintResult(); // Choose the receipt and disclosure text together.
    } else {
      if (message && typeof message === 'object') {
        // A validated basename can read in a different direction from the
        // surrounding notice. Keep its logical bytes and the live region's
        // existing nodes on an unchanged local review.
        const {before, name, after} = message;
        if (ui.status.textContent !== before + name + after) {
          const literal = document.createElement('bdi');
          literal.textContent = name;
          ui.status.replaceChildren(before, literal, after);
        }
      } else {
        const caption = message || copy[phase] || '';
        if (ui.status.textContent !== caption) ui.status.textContent = caption;
      }
      clearResult();
    }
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
    const pickerChanged = changed && pendingPicker !== null;
    // A same-batch refresh did not fix a rejected selection, even when
    // the first chooser left zero staged rows. Do not carry a scope-change
    // notice (or an earlier batch's correction) into a fresh idle view.
    const localReview = !changed && (phase === 'review' || (phase === 'idle' && message !== PICKER_CHANGED))
      ? message : '';
    if (changed) { clearFiles(); clearResult(); }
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
      if (pickerChanged) message = PICKER_CHANGED;
      else message = localReview;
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
        if (phase === 'done') void syncResult();
      } else if (phase === 'done' && liveAccess()) {
        // A failed status poll cannot undo the previously confirmed receipt,
        // including when its result has not yet been opened. Recheck the
        // generation on an explicit result tap; never offer to upload again.
        message = '电脑此前已确认收齐 ' + access.expected + ' 个附件。当前无法刷新状态，无需再次上传。';
        const generation = resultRetry?.generation ?? resultAccess?.generation;
        clearResult(generation ? {viewScope: access.scope, generation} : null);
        render();
        arm();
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

  function select(replacement = null) {
    if (!liveAccess() || started || !['idle', 'review'].includes(phase)) return;
    // Native file results may return after a scoped refresh, an owner
    // revoke/regrant, or a later chooser. Bind to the exact generation at
    // opening and use a distinct input so old events cannot borrow a new
    // selection's ticket. Reading bytes and upload remain explicit.
    const picker = ui.picker.cloneNode(false);
    picker.multiple = !replacement;
    picker.setAttribute('aria-label', replacement ? '为第 ' + (replacement.at + 1) + ' 份选择替换文件' : '为本批次选择附件');
    const request = {picker, scope: access.scope, replacement};
    ui.picker.replaceWith(picker);
    ui.picker = picker;
    pendingPicker = request;
    picker.addEventListener('cancel', () => {
      if (pendingPicker === request) pendingPicker = null;
    }, {once: true});
    picker.addEventListener('change', () => acceptSelection(request), {once: true});
    picker.click();
  }

  function acceptSelection(request) {
    const {picker, scope, replacement} = request;
    const picked = picker.files;
    if (pendingPicker !== request) {
      picker.value = '';
      // If a passive refresh has already removed the earlier warning,
      // explain this discarded chooser on its return. A newer chooser,
      // upload or selection remains untouched; never move the user's focus.
      if (ui.picker === picker && pendingPicker === null && liveAccess()
          && access.scope !== scope && phase === 'idle' && !transfer) {
        message = PICKER_CHANGED;
        render();
      }
      return;
    }
    pendingPicker = null;
    if (!liveAccess() || access.scope !== scope || started || !['idle', 'review'].includes(phase) || !picked?.length
        || (replacement && (files[replacement.at]?.id !== replacement.id ||
            (replacement.single ? access.expected !== 1 || files.length !== 1 || replacement.at !== 0 : !ui.correction.open)))) {
      picker.value = '';
      return;
    }
    // Check the list length before copying File references. Metadata checks
    // bound all retained originals to expected <= 8, each <= 256 KiB.
    // Describe this chooser attempt, not the earlier files still on the page.
    // Only bounded metadata is inspected; no original bytes are opened here.
    const unchanged = '。本次均未加入。' + (files.length ? '已保留之前选择的 ' + files.length + ' 个。' : '');
    const count = picked.length; // FileList is live; clearing the input resets its length.
    if (replacement ? count !== 1 : count > access.expected - files.length) {
      picker.value = '';
      message = replacement ? '一次只能替换一份，原文件仍保留。'
        : '本次选了 ' + count + ' 个，还能添加 ' + (access.expected - files.length) + ' 个' + unchanged;
      render();
      return;
    }
    const chosen = Array.from(picked);
    picker.value = '';
    // The desktop treats the whole basename ".txt" / ".log" as a dotfile
    // without a suffix. Reject it while selecting: once a sibling has been
    // received, this page cannot replace the rejected item in that batch.
    const extensionOnly = name => /^\.(txt|log)$/i.test(name);
    const safeName = name => typeof name === 'string' && name.length >= 1 && name.length <= 255 && !extensionOnly(name)
      && name.trim() === name && /\.(txt|log)$/i.test(name) && !/[:/\\\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(name);
    const invalid = chosen.findIndex(file => !safeName(file.name) || file.size < 1 || file.size > MAX_FILE);
    if (invalid !== -1) {
      const file = chosen[invalid];
      const reason = extensionOnly(file.name) ? '只有扩展名，请先改为完整文件名（如「笔记.txt」）'
        : !safeName(file.name) ? '的名称或扩展名不符合要求，请选择名称有效的 .txt 或 .log'
        : file.size < 1 ? '是空文件（0 字节）' : '超过 256 KiB';
      // The chooser is closed and none of this group will appear in the
      // list. Identify a size error by its safe local basename as well as
      // its ordinal, but never echo malformed names or read original bytes.
      const prefix = replacement ? '第 ' + (replacement.at + 1) + ' 份的新文件' + reason
        : '第 ' + (invalid + 1) + ' 个文件' + reason;
      const after = replacement ? '。原文件仍保留。' : unchanged;
      message = safeName(file.name) ? {before: prefix + '。文件名：', name: file.name, after} : prefix + after;
    } else {
      // Folder names aren't exposed by the system picker. Equal public metadata
      // does not prove the originals are the same. Do not read bytes on selection.
      const entries = chosen.map(file => ({file, id: crypto.randomUUID(), acknowledged: false}));
      if (replacement) {
        files[replacement.at] = entries[0];
        message = replacement.single ? '已更换本次附件，尚未上传。'
          : '已替换第 ' + (replacement.at + 1) + ' 份，其他顺序不变，尚未上传。';
      } else {
        files.push(...entries);
        message = '';
      }
      phase = 'review';
    }
    // A delayed native chooser must not pull focus back from a chat draft
    // (or another reader). Only advance focus if the chooser still owns it.
    const choice = !replacement || replacement.single ? ui.choose : ui['replace-options'].children[replacement.at];
    const follow = choice && (document.activeElement === choice || document.activeElement === document.body);
    render();
    if (!follow) return;
    if (replacement) {
      (invalid >= 0 ? choice : replacement.single ? ui.upload : ui.correction.querySelector('summary')).focus();
    } else if (!ui.upload.hidden) ui.upload.focus();
    else ui.choose.focus();
  }

  function ack(data, count) {
    return liveAccess() && exactFields(data, ACK_FIELDS)
      && data.expected === access.expected && data.received === count
      && typeof data.duplicate === 'boolean' && data.state === (count === data.expected ? 'queued' : 'collecting');
  }

  // Local, fixed explanations only. A native file error or an unexpected
  // exception must not put its message (or any original bytes) into the UI.
  class FileReviewIssue extends Error {}
  async function materialize(item) {
    const bytes = new Uint8Array(await item.file.arrayBuffer());
    if (!bytes.length || bytes.length > MAX_FILE || bytes.length !== item.file.size)
      throw new FileReviewIssue('的实际大小与已选文件不符，请重新选择原文件');
    let text;
    try { text = new TextDecoder('utf-8', {fatal: true}).decode(bytes); }
    catch { throw new FileReviewIssue('不是有效的 UTF-8 文本，请另存为 UTF-8 后重新选择'); }
    if (!text.trim()) throw new FileReviewIssue('没有正文，请选择含有文字的文件');
    if (/\r/.test(text.replace(/\r\n/g, '')))
      throw new FileReviewIssue('包含单独的回车，请将换行另存为 LF 或 CRLF 后重新选择');
    if (/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(text.replace(/[\t\r\n]/g, '')))
      throw new FileReviewIssue('包含不支持的控制或格式字符，请检查原文件后重新选择');
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 8192) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    }
    return {event_id: item.id, filename: item.file.name, data: btoa(binary)};
  }

  async function refreshForSend(current, bound, feedback, fail) {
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
      feedback(ui.status, () => adopt(access));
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
    feedback(ui.status);
    arm();
    return true;
  }

  async function sendFiles(trigger) {
    if (transfer || !liveAccess() || files.length !== access.expected) return;
    // Keep a keyboard activation anchored while its button disappears. A
    // receipt may change this card, not take focus back from a new draft.
    let anchor = document.activeElement === trigger ? trigger : null;
    function feedback(next, paint = render) {
      const follow = anchor && document.activeElement === anchor && document.hasFocus() && !document.hidden;
      paint();
      if (follow && !ui.panel.hidden && !next.hidden) {
        if (document.activeElement !== next) next.focus({preventScroll: true});
        anchor = next;
      } else anchor = null;
    }
    // Local validation left the originals in review. For a multi-file batch
    // the safe next keyboard action is to inspect individual slots, not
    // "cancel selection", which clears every original. Follow only the
    // original user's focus; do not steal it from an unrelated chat edit.
    function focusCorrection() {
      const next = files.length > 1 ? ui.correction.querySelector('summary') : ui.choose;
      feedback(next);
      if (anchor === next) next.scrollIntoView({block: 'nearest'});
    }
    function fail(text = STOPPED) {
      phase = 'stalled';
      message = text;
      feedback(ui.retry);
      arm();
    }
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
      feedback(ui.status);
      return;
    }
    const current = new AbortController(), bound = access.scope;
    transfer = current;
    try {
      await navigator.locks.request('dot-attachment-panel:' + bound, {ifAvailable: true}, async lock => {
        if (current.signal.aborted) return;
        if (!lock) { fail('另一个页面正在处理这批附件，请回到发起页面。'); return; }
        if (!await refreshForSend(current, bound, feedback, fail)) return;
        const pending = [];
        try {
          // At most eight separately bounded originals/encoded payloads.
          // Validate every remaining original before sending the first.
          for (const item of files) {
            if (current.signal.aborted) return;
            pending.push(item.acknowledged ? null : await materialize(item));
          }
        } catch (error) {
          if (current.signal.aborted) return;
          if (started) fail('原文件无法读取，未重新上传。请保留原页面并检查文件。');
          else {
            phase = 'review';
            // Only completed reads were pushed. An ordinal identifies the
            // failed original even when multiple files have the same name.
            const reason = error instanceof FileReviewIssue ? error.message : '未能读取，请重新选择原文件';
            message = '第 ' + (pending.length + 1) + ' 份附件' + reason + '。尚未上传。'
              + (files.length > 1 ? '展开「替换、调整顺序或移除一份」，可在原位替换这份文件。' : '点「更换这份附件」可另选；取消更换仍保留原文件。');
            focusCorrection();
          }
          return;
        }
        if (current.signal.aborted || transfer !== current) return;
        // The scoped upload click already read every remaining payload. Before
        // its very first write, distinguish same-metadata originals by exact
        // bytes; keep the former duplicate guard for actual repeated files.
        if (!started) {
          for (let i = 1; i < pending.length; i++) {
            const earlier = pending.findIndex((prior, j) => j < i
              && prior.filename === pending[i].filename && files[j].file.lastModified === files[i].file.lastModified
              && prior.data === pending[i].data);
            if (earlier < 0) continue;
            phase = 'review';
            message = '第 ' + (earlier + 1) + ' 份和第 ' + (i + 1)
              + ' 份附件同名，修改时间和内容也完全相同。尚未上传。展开「替换、调整顺序或移除一份」，可在原位替换其中一份。';
            focusCorrection();
            return;
          }
        }
        for (let index = 0; index < pending.length; index++) {
          if (!pending[index]) continue;
          if (current.signal.aborted) return;
          if (!liveAccess() && !await refreshForSend(current, bound, feedback, fail)) return;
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
        feedback(ui.status);
      });
    } catch {
      if (!current.signal.aborted && transfer === current) fail();
    } finally {
      if (transfer === current) {
        transfer = null;
        arm();
        if (phase === 'done') void syncResult();
      }
    }
  }

  ui.choose.addEventListener('click', () => {
    // Reuse the existing scoped, single-result replacement ticket. Cancelling
    // the native chooser leaves the existing file in place until a valid new
    // selection is returned. Never turn a late event into a new batch.
    if (ui.choose.hidden || transfer) return;
    const single = access?.expected === 1 && files.length === 1;
    select(single ? {at: 0, id: files[0].id, single: true} : null);
  });
  ui.cancel.addEventListener('click', () => {
    if (started || transfer) return;
    clearFiles();
    phase = 'idle';
    message = '';
    render();
    ui.choose.focus();
  });
  ui.upload.addEventListener('click', () => { void sendFiles(ui.upload); });
  ui.retry.addEventListener('click', () => { void (started ? sendFiles(ui.retry) : check(true)); });
  window.addEventListener('focus', () => { void check(); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      stopTimers();
      clearResult();
      // Retire the old empty scope request before a background return.
      // A receipt minted before an owner revoke must not block the fresh
      // foreground check or re-adopt its stale attachment grant. Pending
      // uploads have their own explicit scope/receipt controls; do not
      // replay or reassign them here.
      const pending = probe;
      probe = null;
      pending?.abort();
    } else { render(); void check(); }
  });
  void check();
  return Object.freeze({check: () => check(true), close: () => forget(true)});
}


async function dispatch(route, requestData) {
  const current = link;
  if (!current || requestData.capability !== current.capability || requestData.signal.aborted) return notPaired();
  const sending = route === SEND;
  const enteredBefore = directInterruption;
  const readInterrupted = () => {
    current.reply = null;
    render('readInterrupted');
    return offline();
  };
  if (!coordinated && !sending && (document.hidden || current.operation?.deferOriginalRead)) {
    // This may be the single automatic READ following an acknowledged SEND.
    // Keep that receipt but do not start a private read after an interruption.
    if (current.operation) current.operation.deferOriginalRead = false;
    return readInterrupted();
  }
  const replay = sending && current.operation?.id === requestData.operationId;
  let token = replay ? current.operation.token : sending ? current.send : current.reply;
  // A network hint can be wrong for a reachable LAN or relay. On a fresh,
  // explicit send, check with an empty request instead of posting the draft
  // while the browser reports offline. Never reinterpret a prior attempt.
  const checkBeforeSend = sending && !replay && globalThis.navigator?.onLine === false;
  if (!live(token) || checkBeforeSend) {
    if (replay) {
      // Never retry an already dispatched ID under a fresh grant. The server
      // doesn't expose generations and the first attempt may have been lost.
      reset(coordinated ? 'refused' : 'turnUnconfirmed', true);
      return notPaired();
    }
    // Refresh only for a new explicit send or an exact guarded reply read.
    // An old operation never enters the send route with a new credential.
    if (sending) render('rechecking');
    const checkedBefore = directInterruption;
    const renewed = await bootstrap(requestData.signal);
    if (link !== current || requestData.signal.aborted) return notPaired();
    if (renewed.kind === 'offline') {
      // The expired-proof path above already refused every SEND replay.
      // Only the empty bootstrap was attempted, not a POST with this draft.
      if (sending) {
        current.send = null; // Check the same conversation before an explicit later send.
        render('unsent');
        return SEND_NOT_STARTED;
      }
      render('readInterrupted');
      return offline();
    }
    if (renewed.kind !== 'ok' || renewed.thread !== current.thread || renewed.generation !== current.generation
        || !live(sending ? renewed.send : renewed.reply)) {
      const changed = renewed.kind === 'ok' && renewed.thread !== current.thread;
      // A fresh direct SEND hasn't posted this draft, but a READ
      // refers to a prior SEND whose delivery may be unknown.
      const state = coordinated ? (changed ? 'changed' : 'refused')
        : sending ? (changed ? 'draftChanged' : 'draftRefused')
        : (changed ? 'turnChanged' : 'turnUnconfirmed');
      reset(state, true);
      return notPaired();
    }
    // A direct, previously unsent draft was waiting only for this empty
    // check. An app switch or network loss retires that positive receipt, even if it arrives
    // after returning. Preserve the draft; no plaintext POST has started.
    if (!coordinated && (document.hidden || checkedBefore !== directInterruption)) {
      if (!sending) return readInterrupted();
      current.send = null;
      render('unsent');
      return SEND_NOT_STARTED;
    }
    if (sending) current.send = token = renewed.send;
    current.reply = renewed.reply;
    current.ack = renewed.ack;
    if (!sending) token = current.reply;
  }
  if (sending && !replay) {
    current.operation = {id: requestData.operationId, token, ordinaryRelay: false};
    render('submitting');
  }
  const selection = {thread_id: current.thread, operation_id: requestData.operationId};
  const envelope = coordinated && !sending ? selection : {...selection, prompt: requestData.text};
  const result = await request(route, envelope, {[CSRF]: token.value}, requestData.signal,
    sending && !coordinated ? 65000 : 8500);
  if (link !== current || requestData.signal.aborted) return notPaired();
  if (result.kind === 'denied') {
    // A generic direct denial can follow a recorded turn or revoked access.
    // Keep the same scrub and never infer the reason or resubmit the message.
    reset(coordinated ? 'refused' : 'turnUnconfirmed', true);
    return notPaired();
  }
  if (result.kind !== 'ok') {
    render(sending ? 'retry' : 'readInterrupted');
    return offline();
  }
  // A previously authorized reply can arrive after background or network
  // interruption and even after the owner rotates/revokes consent. Its body
  // is not the current view's receipt. Keep only the old operation/confirmed
  // SEND state; a new explicit READ requires a fresh empty scope check.
  if (!coordinated && !sending && (document.hidden || enteredBefore !== directInterruption))
    return readInterrupted();
  const data = result.payload;
  if (coordinated && exactFields(data, ['state']) && typeof data.state === 'string') {
    // Only the original positive SEND receipt of 'waiting' identifies a
    // normal mailbox. A quarantined phone first receives 'pending_review'.
    // After lost SEND, READ cannot tell those paths apart. A review ending
    // during approval is not itself evidence of non-delivery.
    if (sending && !replay && data.state === 'waiting') current.operation.ordinaryRelay = true;
    const receipts = {
      pending_review: ['relayReview', 'relay_review'],
      declined: ['relayDeclined', 'relay_declined'],
      waiting: ['relayQueued', 'queued'],
      unconfirmed: ['relayUnconfirmed', 'relay_unconfirmed'],
      expired: current.operation?.ordinaryRelay
        ? ['relayExpired', 'relay_expired'] : ['relayReviewExpired', 'relay_review_expired'],
      unknown: ['relayUnknown', 'relay_unknown'],
      acknowledged: ['relayClaimed', 'relay_claimed'],
    };
    if (Object.hasOwn(receipts, data.state)) {
      const [notice, state] = receipts[data.state];
      render(!current.operation && current.recovering && ['expired', 'unknown'].includes(data.state)
        ? 'recoveryUnavailable' : notice);
      return {state};
    }
    if (sending && data.state === 'reply') return {state: 'complete'};
    if (sending && !replay && ['busy', 'full'].includes(data.state)) {
      current.operation = null;
      render(data.state === 'busy' ? 'relayBusy' : 'relayFull');
      return SEND_NOT_STARTED;
    }
  }
  if (!coordinated && route === REPLY && exactFields(data, ['state']) && data.state === 'running') {
    render('waiting');
    return data;
  }
  if (!coordinated && route === SEND && exactFields(data, ['state']) && STATES.has(data.state)) {
    if (data.state === 'expired') {
      reset('turnUnconfirmed', true);
      return notPaired();
    }
    if (data.state === 'complete') {
      // The composer follows this acknowledged SEND with one READ. If the
      // SEND crossed an interruption, let that call return read-only/offline
      // without a wire request rather than fetch in or across the background.
      if (current.operation?.id === requestData.operationId &&
          (document.hidden || enteredBefore !== directInterruption)) current.operation.deferOriginalRead = true;
      render('retrieving');
    }
    else if (data.state === 'pending' || data.state === 'running') render('waiting');
    else render('retry');
    return data;
  }
  if (route === REPLY && exactFields(data, ['text']) && typeof data.text === 'string'
      && data.text.length > 0 && data.text.length <= 32000) {
    if (coordinated) {
      // Do not consume the server copy on a lost READ. Only a complete
      // same-grant browser receipt may release the short-lived mailbox slot.
      if (!live(current.ack)) {
        render('readInterrupted');
        return offline();
      }
      const ack = await request(ACK, selection, {[CSRF]: current.ack.value}, requestData.signal, 3500, 128);
      if (link !== current || requestData.signal.aborted) return notPaired();
      if (ack.kind === 'denied') {
        reset('refused', true);
        return notPaired();
      }
      // Keep the reply even if the receipt was lost, but a local display
      // alone does not prove the relay released this operation's slot.
      const shown = current.operation?.id === requestData.operationId ? current.operation
        : current.recovering?.operation_id === requestData.operationId ? current.recovering : null;
      if (shown) shown.replyAckPending = !(ack.kind === 'ok'
        && exactFields(ack.payload, ['state']) && ack.payload.state === 'acknowledged');
    }
    render(coordinated && !canContinue(current) ? 'relayComplete' : 'ready');
    return data;
  }
  render(sending ? 'retry' : 'readInterrupted');
  return offline();
}

const scope = view => coordinated ? view.thread + ':' + view.generation : view.thread;
const canContinue = current => current.operation ? current.operation.ordinaryRelay
  : current.recovering?.can_continue === true;

async function recheckContinuation(displayedReply = false) {
  const current = link;
  if (!current || (coordinated && !canContinue(current))) return false;
  // An exact, already displayed READ whose ACK was not confirmed is the
  // only local operation eligible for an explicit acknowledgement repair.
  // No unseen reply or terminal/unknown state can use a recovered pointer.
  const shown = current.operation || current.recovering;
  const recoveryId = displayedReply === true && shown?.replyAckPending === true
    ? (current.operation ? shown.id : shown.operation_id) : null;
  // A confirmed ACK releases the previous slot, not the next SEND grant.
  // Even a fresh cached proof must never substitute for an explicit check.
  if (current.continuation) return false;
  const check = current.continuation = new AbortController();
  const active = () => link === current && current.continuation === check && !check.signal.aborted;
  const checkedBefore = directInterruption;
  render('recoveryNextChecking');
  const checkedScope = async (repair = false) => {
    const value = await bootstrap(check.signal);
    if (!active()) return null;
    if (value.kind === 'offline') {
      render(repair ? 'recoveryAckPending' : 'recoveryNextOffline');
      return null;
    }
    if (value.kind !== 'ok' || scope(value) !== scope(current) || !live(value.send)) {
      reset(value.kind === 'ok' && scope(value) !== scope(current) ? 'changed' : 'refused', true);
      return null;
    }
    if (!coordinated && (document.hidden || checkedBefore !== directInterruption)) {
      current.send = null;
      render('recoveryNextInterrupted');
      return null;
    }
    return value;
  };
  try {
    let refreshed = await checkedScope();
    if (!refreshed) return false;
    if (refreshed.recoverable !== null) {
      if (!coordinated || recoveryId === null || refreshed.recoverable.operation_id !== recoveryId
          || refreshed.recoverable.can_continue !== true || !live(refreshed.ack)) {
        render(refreshed.recoverable.operation_id === recoveryId
          ? 'recoveryAckPending' : 'recoveryNextHeld');
        return false;
      }
      // One explicit click owns one metadata-only ACK for the exact previously
      // displayed reply. Never repeat READ or SEND, never carry the prompt,
      // and never release a different operation (even in the same thread).
      render('recoveryAckChecking');
      const ack = await request(ACK, {thread_id:current.thread, operation_id:recoveryId},
        {[CSRF]:refreshed.ack.value}, check.signal, 3500, 128);
      if (!active()) return false;
      if (ack.kind === 'denied') { reset('refused', true); return false; }
      if (ack.kind !== 'ok' || !exactFields(ack.payload, ['state']) || ack.payload.state !== 'acknowledged') {
        render('recoveryAckPending');
        return false;
      }
      // ACK might consume the old reply while a different slot/consent
      // arrives. Only a fresh current empty scope can open the next editor.
      refreshed = await checkedScope(true);
      if (!refreshed) return false;
      if (refreshed.recoverable !== null) {
        render(refreshed.recoverable.operation_id === recoveryId
          ? 'recoveryAckPending' : 'recoveryNextHeld');
        return false;
      }
    }
    current.send = refreshed.send;
    current.reply = refreshed.reply;
    current.ack = refreshed.ack;
    if (!coordinated) render('ready');
    return true;
  } finally {
    if (current.continuation === check) current.continuation = null;
  }
}

async function connect(expectedThread = null) {
  if (!secure || probe) return;
  if (link) return reset('closed');
  const checking = new AbortController();
  const startedBefore = directInterruption;
  probe = checking;
  render('checking');
  const result = await bootstrap(checking.signal);
  if (probe !== checking) return;
  probe = null;
  if (result.kind !== 'ok' || !live(result.send)) {
    render(result.kind === 'offline' ? 'offline' : 'unavailable');
    return;
  }
  if (expectedThread !== null && expectedThread !== scope(result)) {
    // Restore may recheck the old scope, not enter a different conversation.
    reset('changed', true);
    return;
  }
  if (previous !== null && previous !== scope(result)) {
    historyPanel?.close();
    // No old draft, operation or token reaches a newly selected thread. A
    // manual check intentionally starts an empty composer for the new scope.
    composer.disconnect({revoked: true});
  }
  previous = scope(result);
  // Even a valid initial receipt may have been minted before a background
  // interval or network loss. Do not reuse SEND after that interruption.
  const mustRecheck = !coordinated && (document.hidden || startedBefore !== directInterruption);
  const current = {thread: result.thread, generation: result.generation, send: mustRecheck ? null : result.send,
                   reply: result.reply, ack: result.ack, recovering: result.recoverable,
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
    // Unknown scope reuse (including a lost initial SEND receipt) must not
    // offer a new operation that can fail and destroy the current reply.
    canStartAnother: coordinated ? cap => cap === current.capability && current === link
      && canContinue(current) === true : undefined,
  }})) {
    reset('unavailable');
    return;
  }
  if (result.recoverable !== null) {
    if (composer.offerRecovery(result.recoverable.operation_id)) render('recoverable');
    else reset('unavailable', true);
  } else if (mustRecheck) {
    composer.requireScopeCheck();
    render('returnPending');
  } else render('ready');
}

/* One owner-frozen recent-text snapshot. Metadata checks may keep the SAME
 * disclosure on screen; only an explicit tap can ever request its body. */
function mountHistoryReader() {
  if (!secure || coordinated || root.closest('main')?.dataset.historyPanel !== 'on') return null;
  const panel = document.getElementById('history-panel');
  const action = document.getElementById('history-action');
  const status = document.getElementById('history-status');
  const list = document.getElementById('history-messages');
  const BOOT_PATH = '/api/mobile/history/bootstrap', READ_PATH = '/api/mobile/history/read';
  const HEX = /^[a-f0-9]{64}$/;
  const idle = '只读电脑单独授权时的文字，最多 6 条。不含模型生成的回复、附件或记忆。';
  const denied = '未取得有效阅读授权。请在电脑上单独允许这台设备查看最近对话。';
  const changed = '阅读授权已变更，原记录已清除。再次查看需要重新点开。';
  const unconfirmed = '未能核对阅读状态，已收起记录。要再次查看，请重新点开。';
  const background = '切到后台后，这页已清除刚才显示的记录。要继续阅读，请重新点「查看最近对话」。';
  const offlineText = '未能核对阅读授权，记录未显示。连接恢复后可重新点开。';
  let owner = null, timer = 0, expiry = 0;
  const active = op => op === owner && !op.signal.aborted && !document.hidden;
  function close(message = idle) {
    // When a visible reader closes on its own, the focused scroll surface
    // disappears. Keep the reading point on the reason, never on a control
    // that could re-open it. Leave an active editor or background tab alone.
    const reading = message !== idle && !list.hidden && document.activeElement === list
      && !document.hidden && document.hasFocus();
    const pending = owner; owner = null;
    pending?.abort(); clearTimeout(timer); clearTimeout(expiry);
    list.replaceChildren(); list.hidden = true;
    action.textContent = '查看最近对话';
    action.setAttribute('aria-expanded', 'false');
    status.textContent = message;
    if (reading) status.focus();
  }
  const same = (a, b) => a.thread === b.thread && a.scope === b.scope && a.until === b.until;
  async function inspect(op) {
    const start = performance.now();
    const r = await request(BOOT_PATH, {}, {'x-dot-mobile-history-bootstrap':'v1'}, op.signal, 2200, 1024);
    const d = r.payload;
    if (r.kind !== 'ok') return {error:r.kind === 'denied' ? denied : offlineText};
    if (!exactFields(d, ['thread_id','history_scope','history_proof','expires_at'])
        || typeof d.thread_id !== 'string' || !THREAD.test(d.thread_id)
        || typeof d.history_scope !== 'string' || !HEX.test(d.history_scope)
        || typeof d.history_proof !== 'string' || !HEX.test(d.history_proof)
        || d.history_scope === d.history_proof || !Number.isSafeInteger(d.expires_at)) return {error:offlineText};
    const ttl = d.expires_at*1000 - Date.parse(r.serverDate || '') - 1000;
    if (!Number.isFinite(ttl) || ttl <= 0 || ttl > 120000) return {error:changed};
    return {thread:d.thread_id, scope:d.history_scope, proof:d.history_proof, until:d.expires_at, limit:start+ttl};
  }
  function matches(payload, grant) {
    return exactFields(payload, ['thread_id','history_scope','expires_at','messages'])
      && payload.thread_id === grant.thread && payload.history_scope === grant.scope
      && payload.expires_at === grant.until && Array.isArray(payload.messages) && payload.messages.length <= 6
      && payload.messages.every(row => exactFields(row, ['role','text'])
        && ['user','assistant'].includes(row.role) && typeof row.text === 'string'
        && row.text.length > 0 && [...row.text].length <= 512);
  }
  function schedule(op, grant) {
    // Do not extend the owner's original deadline on a delayed 200 or clock
    // adjustment. If polling stalls, an independent short lease scrubs the DOM.
    const remaining = Math.min(grant.limit-performance.now(), 4500);
    if (remaining <= 0) { close(changed); return; }
    clearTimeout(expiry);
    // A local display timeout is not confirmation that the desktop grant changed.
    expiry = setTimeout(() => {if (owner === op) close(unconfirmed);}, remaining);
    timer = setTimeout(async () => {
      if (!active(op)) return;
      const fresh = await inspect(op);
      if (!active(op)) return;
      if (fresh.error || !same(fresh,grant) || performance.now() >= fresh.limit) {
        close(fresh.error || changed); return;
      }
      grant.limit = Math.min(grant.limit,fresh.limit);
      schedule(op,grant);
    }, 1800);
  }
  async function open() {
    if (document.hidden || owner) return;
    const op = new AbortController(); owner = op;
    action.textContent = '取消查看'; status.textContent = '正在核对这台手机的阅读授权…';
    try {
      const grant = await inspect(op);
      if (!active(op)) return;
      if (grant.error || performance.now() >= grant.limit) { close(grant.error || changed); return; }
      const read = await request(READ_PATH, {}, {'x-dot-mobile-history-proof':grant.proof}, op.signal, 4200, 49152);
      if (!active(op)) return;
      if (read.kind !== 'ok' || !matches(read.payload,grant) || performance.now() >= grant.limit) {
        close(read.kind === 'denied' ? denied : offlineText); return;
      }
      // The owner may have withdrawn or replaced the grant while a valid read
      // reply was in flight. Check metadata *again* before painting any text.
      const now = await inspect(op);
      if (!active(op)) return;
      if (now.error || !same(grant,now) || performance.now() >= Math.min(grant.limit,now.limit)) {
        close(now.error || changed); return;
      }
      const rows = read.payload.messages;
      list.replaceChildren(...rows.map(row => {
        const item = document.createElement('li');
        const who = item.appendChild(document.createElement('strong'));
        const body = item.appendChild(document.createElement('p'));
        who.textContent = row.role === 'user' ? '你' : '助手'; body.textContent = row.text;
        return item;
      }));
      list.hidden = !rows.length;
      // Open recent conversation at its latest line, keeping chronological DOM
      // order. Only this explicit disclosure moves the list, never the page,
      // draft focus, or a reader's position during metadata-only checks.
      if (rows.length) list.scrollTop = list.scrollHeight;
      action.textContent = '收起记录'; action.setAttribute('aria-expanded', 'true');
      status.textContent = rows.length ? '电脑授权的最近 ' + rows.length + ' 条文字。阅读记录时可按 Esc 收起；切到后台或授权到期后也会清除。'
        : '这次授权中没有可显示的文字。';
      // Keep no body, request proof or server-response objects in polling callbacks.
      schedule(op,{thread:grant.thread,scope:grant.scope,until:grant.until,limit:Math.min(grant.limit,now.limit)});
    } catch { if (active(op)) close(offlineText); }
  }
  // The focused transcript is an independent reading surface. Native page
  // Select All otherwise includes unrelated panels and the composer. Select
  // only the rows already displayed; copying is still a separate user action.
  list.addEventListener('keydown', event => {
    if (list.hidden || event.target !== list || document.activeElement !== list || event.defaultPrevented ||
        event.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && !event.altKey && !event.shiftKey && !event.ctrlKey && !event.metaKey) {
      // Hide the already-read snapshot locally using the same close path as
      // the button. No read, regrant or global editor shortcut.
      event.preventDefault();
      close();
      action.focus();
      return;
    }
    if (event.key.toLowerCase() !== 'a' || event.altKey || event.shiftKey || event.ctrlKey === event.metaKey) return;
    const selection = window.getSelection();
    if (!selection) return;
    event.preventDefault();
    selection.selectAllChildren(list);
  });
  action.addEventListener('click', () => {if (owner) close(); else void open();});
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) close(!list.hidden ? background : idle);
  });
  window.addEventListener('pagehide', () => close());
  window.addEventListener('offline', () => close(offlineText));
  panel.hidden = false; close();
  return {close};
}

const historyPanel = mountHistoryReader();
const attachmentPanel = mountAttachmentPanel();
button.addEventListener('click', () => {
  if (!secure || probe) return;
  pendingRestore = null;
  if (link) { attachmentPanel?.close(); historyPanel?.close(); }
  else void attachmentPanel?.check();
  void connect();
});
window.addEventListener('pagehide', event => {
  // Preserve at most the bound thread and grant generation as a restore constraint.
  // An explicitly disconnected or idle refused page must not reconnect.
  pendingRestore = event.persisted && (link || probe)
    ? {thread: link ? scope(link) : previous} : null;
  attachmentPanel?.close();
  reset(secure ? 'closed' : startupUnavailable);
  previous = null;
});
function restoreVisiblePage() {
  // A browser can restore a cached tab before bringing it to the foreground.
  // Ordinary app switches without a persisted pageshow never trigger a probe.
  if (!pendingRestore?.shown || document.hidden) return;
  const candidate = pendingRestore;
  pendingRestore = null;
  if (!link && !probe) {
    // Keep the same constraint if another pagehide interrupts this check.
    previous = candidate.thread;
    void connect(candidate.thread);
  }
}
window.addEventListener('pageshow', event => {
  if (!event.persisted) pendingRestore = null;
  if (!pendingRestore) return;
  pendingRestore.shown = true;
  restoreVisiblePage();
});
function invalidateDirectReadiness() {
  if (coordinated) return;
  directInterruption += 1;
  // Retire any cached READ marker too. Awaited old receipts are rejected
  // above; an explicit later read starts with a current empty scope check.
  if (link) link.reply = null;
  // The composer knows whether the user is editing a first or later draft.
  // A network loss also retires a cached SEND proof even if the connection
  // returns before the next tap. It must not revive an old in-flight empty
  // check, auto-probe, or change a submitted/waiting/displayed operation.
  if (link && connectionState === 'ready' && composer.requireScopeCheck()) {
    link.send = null;
    render('returnPending');
  }
}
window.addEventListener('offline', invalidateDirectReadiness);
document.addEventListener('visibilitychange', () => {
  if (coordinated && document.hidden && (link || probe)) {
    pendingRestore = null;
    reset('closed');
    return;
  }
  if (document.hidden) invalidateDirectReadiness();
  restoreVisiblePage();
});
if (secure) void connect();
else render(startupUnavailable);
