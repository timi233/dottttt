/* Private, unmounted mobile composer. This component provides no transport,
 * credentials, persistence, pairing workflow or trust of its own. */
const MAX_INPUT = 8000;
const MAX_REPLY = 16000;
const MAX_UTF8 = 32768;
const OP_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const CONTROLS = ['isPaired', 'subscribeRevocation', 'submit', 'readReply'];
const RELAY_PENDING = new Set(['relay_review', 'queued', 'relay_unconfirmed']);
const RELAY_TERMINAL = new Set(['relay_declined', 'relay_expired', 'relay_review_expired', 'relay_unknown', 'relay_claimed']);
const RELAY_RECOVER = new Set(['relay_declined', 'relay_expired', 'relay_review_expired']);
const FINISHED = new Set(['done', 'relay_unknown', 'relay_claimed', 'relay_recovery_unavailable']);
const STATES = new Set(['pending', 'running', 'complete', 'failed', 'unknown', 'superseded', 'expired',
  ...RELAY_PENDING, ...RELAY_TERMINAL]);
// A local transport-only sentinel: JSON returned by the server must never
// convert a potentially delivered message into an editable, fresh operation.
export const SEND_NOT_STARTED = Symbol('preflight stopped before submit');
const WRITABLE = new Set(['ready', 'scope_pending', 'unsent']);
const CAN_CHECK = new Set(['waiting', 'relay_resume', ...RELAY_PENDING, 'relay_read_interrupted', 'uncertain', 'offline', 'read_interrupted']);
const CAN_RETRY = new Set(['uncertain','offline','model_unavailable']);
// An unavailable browser still mounts a locked, inert composer shell.
const encoder = typeof globalThis.TextEncoder === 'function' ? new TextEncoder() : null;
let instance = 0;

function countScalars(text, max) {
  let n = 0;
  for (const point of text) {
    const cp = point.codePointAt(0);
    if (++n > max || cp === 0 || (cp >= 0xd800 && cp <= 0xdfff)) return null;
  }
  return n;
}

// The submission budget counts scalar values; browser selections use UTF-16
// offsets. If the budget falls inside a displayed character, selecting only
// its trailing scalars could leave half a flag, a changed name or a dangling
// joiner after Backspace. Plan the whole final span, without changing text.
const graphemes = typeof globalThis.Intl?.Segmenter === 'function'
  ? new Intl.Segmenter(undefined, {granularity: 'grapheme'}) : null;
function excessRange(value) {
  // Bound review by Unicode scalars regardless of how many UTF-16 units
  // they occupy. Oversize pastes still bail out before segmentation.
  const reviewLimit = MAX_INPUT * 2;
  if (value.length > reviewLimit * 2) return null;
  const size = countScalars(value, reviewLimit);
  if (size === null || size <= MAX_INPUT) return null;
  const excess = size - MAX_INPUT;
  if (!graphemes) return {excess, start: null};
  let boundary = 0, count = 0;
  for (const point of value) {
    boundary += point.length;
    if (++count === MAX_INPUT) break;
  }
  const start = graphemes.segment(value).containing(boundary).index;
  const extra = start === boundary ? 0 : countScalars(value.slice(start, boundary), MAX_INPUT);
  return {excess, start, extra};
}

function boundedText(text, max) {
  return typeof text === 'string' && text.length <= max * 2
    && countScalars(text, max) !== null && encoder !== null && encoder.encode(text).length <= MAX_UTF8;
}

// Rich-text clipboards can leave only spacing, directional marks, joiners
// or variation selectors. Do not create a visibly empty conversation turn.
// This only classifies a draft or labels a reply; never strip its characters.
function hasNonFormattingText(text) {
  // Python's service-side strip() treats NEXT LINE and the four C0
  // separators as whitespace; JavaScript's \s/trim() do not.
  return /[^\p{White_Space}\u001c-\u001f\p{Default_Ignorable_Code_Point}]/u.test(text);
}

function sendableDraft(text) {
  return boundedText(text, MAX_INPUT) && hasNonFormattingText(text);
}

function oneField(value, field) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    && Reflect.ownKeys(value).length === 1
    && Object.hasOwn(Object.getOwnPropertyDescriptor(value, field) ?? {}, 'value');
}

function unpack(value, mode) {
  if (oneField(value, 'status')) {
    if (value.status === 'denied' || value.status === 'expired') return ['denied', ''];
    if (value.status === 'offline' || value.status === 'model_unavailable') return [value.status, ''];
  }
  if (oneField(value, 'state') && STATES.has(value.state)) return [value.state === 'expired' ? 'denied' : value.state, ''];
  // Python's reply validator treats U+FEFF as data, unlike JS trim(). A
  // bounded, already-received format mark is not an interrupted read.
  if (mode === 'read' && oneField(value, 'text') && boundedText(value.text, MAX_REPLY)
      && /[^\p{White_Space}\u001c-\u001f]/u.test(value.text)) return ['text', value.text];
  return ['unknown', ''];
}

const COPY = Object.freeze({
  locked: ['尚未连接', '请在桌面为这台设备配对，并允许它在当前对话续聊。'],
  revoked: ['连接已断开', '本页的输入和回复已清除。请在桌面重新确认后再继续。'],
  ready: ['可以续聊', '你的下一条消息会接在当前对话里，不会另开新会话。'],
  scope_pending: ['发送前核对', '仍可编辑本页内容。点发送后先核对原会话，权限通过才会提交。'],
  unsent: ['草稿未发送', '内容仍留在本页。确认可发送后，请手动点「发送」。'],
  sending: ['正在提交', '请稍等。重复按发送不会再提交一次。'],
  relay_resume: ['上一条回复可取回', '只取回同一条回复，不会重新发送。'],
  relay_recovery_unavailable: ['这条回复已无法取回', '请在电脑的原对话核对。这页不会重发原消息。'],
  relay_review: ['等待人工确认', '消息还没进入电脑上的对话。可以查看进展，不用重发。'],
  relay_declined: ['本次未获批准', '消息没有进入电脑上的对话。本页可查看原文，不能再次提交。'],
  relay_review_expired: ['等待超时', '此页不能确认电脑是否已处理。可查看原文，不能重新提交。'],
  relay_draft_held: ['原文仅供查看', '这次请求已结束。原文只留在本页，离开或断开后会清除。'],
  queued: ['等待电脑接收', '转发服务已接收，电脑还没取走。点「查看回复」只查这条消息。'],
  relay_unconfirmed: ['尚未确认送达', '转发已开始，电脑尚未确认收到。点「查看回复」不会重新发送。'],
  relay_read_interrupted: ['暂时无法查询', '原消息仍留在此页。恢复连接后点「查看回复」，不用重发。'],
  relay_expired: ['未送达，等待超时', '电脑没有取走这条消息。你可以把原文取回为草稿。'],
  relay_unknown: ['送达结果未知', '电脑可能已经收到。先在电脑核对，不建议再发同一条。'],
  relay_claimed: ['回复已被取回', '转发服务已结束这一条回复，本页不能再次读取。'],
  waiting: ['等待回复', '消息已接收，回复还没就绪。可以稍后点「查看回复」。'],
  read_interrupted: ['已送达，回复暂未取回', '连接恢复后，点「查看回复」即可。不用重新发送。'],
  checking: ['正在查看回复', '只查看这一条消息的回复。'],
  uncertain: ['暂未确认结果', '可以先查看回复，也可以重试原请求。重试不会换一个请求编号。'],
  offline: ['尚未确认送达', '连接恢复后，先点「查看回复」。本页不会自动重发。'],
  model_unavailable: ['桌面模型未就绪', '请先在桌面检查本地模型，准备好后再重试这一条。'],
  done: ['已收到回复', '这条回复只显示在本页。你也可以接着问下一条。'],
});

/**
 * Uses one exact, opaque paired capability. The trusted host injects local,
 * synchronous isPaired(capability) and subscribeRevocation(capability, fn)
 * (returns an unsubscribe function), plus submit/request and readReply/request.
 * These callbacks must not take consent from URLs or treat this UI as auth.
 * Each passed request is {capability, operationId, text, signal}. Only the
 * trusted transport may resolve consent/current device, choose the endpoint,
 * perform network operations, and make a same-ID retry idempotent.
 */
export function createMobileComposerState({ onChange = () => {}, newId } = {}) {
  if (typeof onChange !== 'function') throw new TypeError('onChange must be a function');
  let link = null;
  let operation = null;
  let inFlight = null;
  let phase = 'locked';
  let draft = '';
  let previousReply = '';
  let draftIssue = null;
  let destroyed = false;

  function getView() {
    return Object.freeze({
      phase, draft, draftIssue, previousReply, question: operation?.text ?? '', reply: operation?.reply ?? '',
      recovering: operation?.recovery === true, received: operation?.received === true,
      remaining: MAX_INPUT - (countScalars(draft, MAX_INPUT) ?? MAX_INPUT),
      canSend: WRITABLE.has(phase) && sendableDraft(draft),
      canStartAnother: FINISHED.has(phase) && canStartAnother(link),
    });
  }

  function emit() { onChange(getView()); }

  function disconnect({ revoked = false } = {}) {
    const oldLink = link;
    link = null;
    const task = inFlight;
    inFlight = null;
    operation = null;
    draft = previousReply = '';
    draftIssue = null;
    phase = revoked === true ? 'revoked' : 'locked';
    try { task?.abort(); } catch { /* Nothing retains results after detach. */ }
    try { oldLink?.unsubscribe?.(); } catch { /* A host callback cannot revive old data. */ }
    if (!destroyed) emit();
  }

  function paired(candidate) {
    try { return candidate.transport.isPaired(candidate.capability) === true; }
    catch { return false; }
  }

  function canStartAnother(candidate) {
    if (!candidate) return false;
    try {
      const allowed = candidate.transport.canStartAnother;
      return allowed === undefined || (typeof allowed === 'function'
        && allowed(candidate.capability) === true);
    } catch { return false; }
  }

  function connect(options) {
    if (destroyed) return false;
    disconnect();
    if (!options || typeof options !== 'object') return false;
    const { enabled, capability, transport } = options;
    if (enabled !== true || !capability || typeof capability !== 'object' || Array.isArray(capability)
        || !transport || !CONTROLS.every(key => typeof transport[key] === 'function')) return false;
    const candidate = { capability, transport, unsubscribe: null };
    if (!paired(candidate)) return false;
    link = candidate;
    let unsubscribe;
    try {
      unsubscribe = transport.subscribeRevocation(capability, () => {
        if (link === candidate) disconnect({ revoked: true });
      });
    } catch {
      if (link === candidate) disconnect({ revoked: true });
      return false;
    }
    if (typeof unsubscribe !== 'function') {
      if (link === candidate) disconnect({ revoked: true });
      return false;
    }
    if (link !== candidate) {
      try { unsubscribe(); } catch { /* The link is already revoked. */ }
      return false;
    }
    candidate.unsubscribe = unsubscribe;
    if (!paired(candidate)) {
      disconnect({ revoked: true });
      return false;
    }
    phase = 'ready';
    emit();
    return true;
  }

  // Trusted shell presentation only. Keep the existing draft/editor and
  // normal submit path; the transport still owns every authorization check.
  function requireScopeCheck() {
    if (destroyed || phase !== 'ready' || !link || operation || inFlight) return false;
    phase = 'scope_pending';
    emit();
    return true;
  }

  function writeDraft(value) {
    if (!WRITABLE.has(phase) || typeof value !== 'string') return false;
    // The user replaced the previous draft. Never silently restore or send
    // that old text. Rejected input lives only in the editor for correction.
    const size = value.length > MAX_INPUT * 2 ? MAX_INPUT + 1 : countScalars(value, MAX_INPUT * 2);
    draftIssue = size === null ? 'invalid' : size > MAX_INPUT ? 'length' : null;
    draft = draftIssue ? '' : value;
    emit();
    return !draftIssue;
  }

  function stillAttached(match, item, active) {
    if (destroyed || link !== match || operation !== item || inFlight !== active || active.signal.aborted) {
      return false;
    }
    if (paired(match)) return true;
    disconnect({ revoked: true });
    return false;
  }

  async function launch(mode) {
    const match = link, item = operation;
    if (!match || !item || inFlight || destroyed || (mode === 'submit' && item.recovery)) return false;
    const firstSubmit = mode === 'submit' && WRITABLE.has(phase);
    const active = new AbortController();
    inFlight = active;
    phase = mode === 'submit' ? 'sending' : 'checking';
    emit();
    try {
      if (!stillAttached(match, item, active)) return false;
      const request = Object.freeze({ capability: match.capability, operationId: item.id,
        text: item.text, signal: active.signal });
      const outcome = mode === 'submit' ? await match.transport.submit(request)
        : await match.transport.readReply(request);
      let [state, result] = unpack(outcome, mode);
      if (!stillAttached(match, item, active)) return false;
      // Neither a retry nor a failed reply read can prove non-delivery.
      if (firstSubmit && outcome === SEND_NOT_STARTED) {
        draft = item.text;
        operation = null;
        phase = 'unsent';
        emit();
        return false;
      }
      // Retain affirmative delivery only on this in-memory operation. A
      // network error during a later read cannot undo a genuine receipt.
      if (mode === 'submit' && state === 'complete') {
        item.received = true;
        // One guarded read belongs to the explicit send; never poll or start inference again.
        phase = 'checking';
        emit();
        if (!stillAttached(match, item, active)) return false;
        [state, result] = unpack(await match.transport.readReply(request), 'read');
        if (!stillAttached(match, item, active)) return false;
      }
      if (state === 'denied') {
        disconnect({ revoked: true });
        return false;
      }
      if (state === 'text') {
        item.reply = result;
        phase = 'done';
      } else if (RELAY_PENDING.has(state) || RELAY_TERMINAL.has(state)) {
        item.relayAccepted = true;
        phase = item.recovery && ['relay_expired', 'relay_review_expired', 'relay_unknown'].includes(state)
          ? 'relay_recovery_unavailable' : state;
      } else if (state === 'pending' || state === 'running') {
        item.received = true;
        phase = 'waiting';
      } else if (item.received) {
        phase = 'read_interrupted';
      } else if (mode === 'read' && item.relayAccepted) {
        // A relay receipt proves this same operation exists, not delivery.
        // Keep a read-only retry after a later network failure.
        phase = 'relay_read_interrupted';
      } else {
        phase = state === 'offline' || state === 'model_unavailable' ? state : 'uncertain';
      }
      emit();
      return phase === 'done';
    } catch {
      if (stillAttached(match, item, active)) {
        phase = item.received ? 'read_interrupted' : item.relayAccepted ? 'relay_read_interrupted' : 'uncertain';
        emit();
      }
      return false;
    } finally {
      if (inFlight === active) inFlight = null;
    }
  }

  function send() {
    if (!WRITABLE.has(phase) || !link || !sendableDraft(draft) || inFlight) return Promise.resolve(false);
    if (!paired(link)) {
      disconnect({ revoked: true });
      return Promise.resolve(false);
    }
    let id;
    try { id = newId ? newId() : globalThis.crypto?.randomUUID(); }
    catch { return Promise.resolve(false); }
    if (typeof id !== 'string' || id.length !== 36 || !OP_ID.test(id)) return Promise.resolve(false);
    operation = { id, text: draft, reply: '', received: false, relayAccepted: false };
    draft = previousReply = '';
    return launch('submit');
  }

  function offerRecovery(operationId) {
    // A trusted host may offer only a verified scope's existing unread
    // result. This is presentation only: do not fetch or submit anything.
    if (destroyed || phase !== 'ready' || !link || !paired(link) || inFlight || operation || draft || draftIssue
        || typeof operationId !== 'string' || operationId.length !== 36 || !OP_ID.test(operationId)) return false;
    operation = {id: operationId, recovery: true, text: '', reply: '', received: false, relayAccepted: true};
    phase = 'relay_resume';
    emit();
    return true;
  }

  function checkReply() {
    return CAN_CHECK.has(phase) ? launch('read') : Promise.resolve(false);
  }

  function retry() {
    return CAN_RETRY.has(phase) ? launch('submit') : Promise.resolve(false);
  }

  function backToEditor(recover) {
    const expected = recover ? RELAY_RECOVER.has(phase) && operation?.text
      : FINISHED.has(phase) && canStartAnother(link);
    if (!expected || inFlight || !link || !operation) return false;
    if (!paired(link)) {
      disconnect({ revoked: true });
      return false;
    }
    // Do not let a completed review reuse its one-request authorization.
    // A lost initial receipt gives no proof the old scope is reusable.
    const reuse = phase === 'relay_expired';
    draft = recover ? operation.text : '';
    // A local reading reference, never a request field. Keep only a reply
    // that this view already displayed under the same attached capability.
    previousReply = !recover && phase === 'done' ? operation.reply : '';
    operation = null;
    phase = !recover ? 'ready' : reuse ? 'unsent' : 'relay_draft_held';
    emit();
    return true;
  }
  const newMessage = () => backToEditor(false);
  const recoverDraft = () => backToEditor(true);
  function clearPreviousReply() {
    if (!previousReply) return;
    previousReply = '';
    emit();
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    disconnect();
  }

  return Object.freeze({ connect, disconnect, requireScopeCheck, writeDraft, send, offerRecovery, checkReply, retry, newMessage,
    recoverDraft, clearPreviousReply, destroy, getView });
}

const MARKUP = `
<div class="mc-shell">
  <header class="mc-bar">
    <span class="mc-mark" aria-hidden="true"><i></i><i></i><i></i></span>
    <span class="mc-name"><strong>小蛙</strong><span>个人助理</span></span>
    <span class="mc-private">私有续聊</span>
  </header>
  <section class="mc-hero">
    <div class="mc-eyebrow"><span aria-hidden="true"></span>同一个对话</div>
    <h1 data-el="headline">在手机上，接着聊。</h1>
    <p>新消息会发到电脑选定的对话。带上历史消息前，需要在电脑上另行确认。</p>
  </section>
  <div class="mc-layout">
    <div class="mc-main">
      <section class="mc-sheet mc-conversation" data-el="timeline" aria-label="本页对话" hidden>
        <div class="mc-message mc-user" data-el="questionBlock" hidden>
          <span class="mc-avatar" aria-hidden="true">你</span>
          <div>
            <div class="mc-question-heading">
              <h2 data-el="questionTitle">你的消息</h2>
              <button type="button" class="mc-question-toggle" data-el="questionToggle"
                aria-expanded="false" hidden>展开全文</button>
            </div>
            <p data-el="question"></p>
          </div>
        </div>
        <div class="mc-message mc-assistant" data-el="replyBlock" hidden>
          <span class="mc-avatar" aria-hidden="true">蛙</span>
          <div>
            <div class="mc-question-heading">
              <h2 data-el="replyTitle" tabindex="-1">小蛙的回复</h2>
              <button type="button" data-el="replyJump" class="mc-question-toggle" hidden>跳至「继续提问」</button>
            </div>
            <p data-el="reply"></p>
          </div>
        </div>
        <div class="mc-resume" data-el="recoveryBlock" hidden>
          <h2>找回上一条回复</h2>
          <p>只读取已有回复，不重新发送，也不显示原问题。</p>
        </div>
        <div class="mc-task-actions" data-el="actions" hidden>
          <button type="button" data-el="check" class="mc-button mc-secondary">查看回复</button>
          <button type="button" data-el="retry" class="mc-button mc-secondary">重试原请求</button>
          <button type="button" data-el="revise" class="mc-button mc-secondary" hidden>取回为草稿</button>
          <button type="button" data-el="again" class="mc-button mc-secondary">继续提问</button>
          <p data-el="nextNotice" class="mc-next-notice" hidden></p>
        </div>
      </section>
      <form class="mc-sheet mc-composer" data-el="form" autocomplete="off">
        <label class="mc-label" data-el="label">想接着说点什么？</label>
        <p class="mc-help" data-el="help" aria-live="polite">这一条会发到桌面已授权的对话。</p>
        <p class="mc-help" data-el="trimNote" hidden></p>
        <textarea data-el="draft" dir="auto" rows="4" placeholder="例如：继续刚才的讨论，先告诉我最重要的下一步。"
          autocomplete="off" spellcheck="false" autocapitalize="off" disabled></textarea>
        <div class="mc-controls" data-el="controls">
          <p class="mc-shortcut">Ctrl / ⌘ + Enter 发送</p>
          <span class="mc-count" data-el="count"></span>
          <button type="button" class="mc-button mc-secondary" data-el="selectInvalid" hidden>选中首个无效字符</button>
          <button type="button" class="mc-button mc-secondary" data-el="selectExcess" hidden>选中超出部分</button>
          <button type="submit" class="mc-button mc-primary" data-el="send"
            aria-keyshortcuts="Control+Enter Meta+Enter" disabled><span>发送</span><span aria-hidden="true">↗</span></button>
        </div>
        <details class="mc-previous" data-el="previous" hidden>
          <summary data-el="previousTitle">对照上一条回复</summary>
          <p class="mc-previous-note">仅供对照，这条回复不会随新消息发送。</p>
          <p data-el="previousReply" tabindex="0" role="region"></p>
          <button type="button" class="mc-button mc-secondary" data-el="returnToDraft">收起对照，返回草稿</button>
        </details>
      </form>
    </div>
    <aside class="mc-aside">
      <section class="mc-sheet mc-access" aria-label="桌面授权状态">
        <div class="mc-status" data-el="status" role="status" aria-live="polite" aria-atomic="true">
          <div class="mc-status-row"><span class="mc-light" aria-hidden="true"></span><strong data-el="state"></strong></div>
          <p data-el="detail"></p>
        </div>
        <details class="mc-help-panel"><summary>为什么要桌面确认？</summary>
          <p>由你在桌面选择要共享的会话。手机不会自动看到其他对话、附件或全局记忆。</p>
        </details>
      </section>
      <p class="mc-footer"><span aria-hidden="true">◇</span> 本页输入和回复不保存在浏览器。</p>
    </aside>
  </div>
</div>`;

/** Trusted shell calls this with its own mount element, never a remote selector. */
export function mountMobileConversationComposer(root, {onReturnToEditor, prepareNewMessage, onReplyShown} = {}) {
  const doc = root?.ownerDocument, host = doc?.defaultView;
  if (!doc || !host || !(root instanceof host.HTMLElement)) throw new TypeError('local mount element required');
  const template = doc.createElement('template');
  template.innerHTML = MARKUP; // Constant markup only. Typed messages and replies use textContent.
  const content = template.content.firstElementChild;
  const elements = Object.fromEntries([...content.querySelectorAll('[data-el]')].map(node => [node.dataset.el, node]));
  const prefix = 'mobile-conversation-' + (++instance);
  elements.previousTitle.id = prefix + '-previous-title';
  elements.previousReply.setAttribute('aria-labelledby', elements.previousTitle.id);
  elements.question.id = prefix + '-question';
  elements.questionToggle.setAttribute('aria-controls', elements.question.id);
  elements.draft.id = prefix + '-draft';
  elements.label.htmlFor = elements.draft.id;
  elements.selectInvalid.setAttribute('aria-controls', elements.draft.id);
  elements.selectExcess.setAttribute('aria-controls', elements.draft.id);
  elements.nextNotice.id = prefix + '-next-notice';
  elements.help.id = prefix + '-help';
  elements.detail.id = prefix + '-status';
  elements.count.id = prefix + '-remaining';
  elements.trimNote.id = prefix + '-trim';
  elements.status.tabIndex = -1;
  elements.draft.setAttribute('aria-describedby', elements.help.id + ' ' + elements.detail.id);
  // Use a new native editor from the active document when it becomes writable.
  // Locking scrubs and drops that editor, including any unfinished IME candidate.
  const draftAttributes = [...elements.draft.attributes].filter(({name}) => name !== 'disabled')
    .map(({name, value}) => [name, value]);
  const defaultHelp = elements.help.textContent;
  const defaultLabel = elements.label.textContent;
  let draftActive = false;
  let composing = false;
  let keyboardFocus = null;
  // Only editing coordinates, never a second draft. This lives no longer
  // than the initial send and is discarded on hide, disconnect or receipt.
  let pendingEdit = null;
  function editingPosition(editor) {
    return {start: editor.selectionStart, end: editor.selectionEnd, direction: editor.selectionDirection,
      top: editor.scrollTop, left: editor.scrollLeft};
  }
  function restorePosition(editor, position) {
    if (editor.selectionStart !== position.start || editor.selectionEnd !== position.end || editor.selectionDirection !== position.direction)
      editor.setSelectionRange(position.start, position.end, position.direction);
    editor.scrollTop = position.top;
    editor.scrollLeft = position.left;
  }
  function clearKeyboardFocus() {
    if (keyboardFocus === null) return;
    keyboardFocus = null;
    doc.removeEventListener('focusin', movedFocus);
    doc.removeEventListener('pointerdown', clearKeyboardFocus, true);
    doc.removeEventListener('keydown', navigatedWhileWaiting, true);
  }
  // Reading with scrolling keys or a wheel does not move DOM focus.
  // A late reply must not scroll the reader back to our preferred target.
  function navigatedWhileWaiting(event) {
    if (['Home','End','PageUp','PageDown','ArrowUp','ArrowDown',' '].includes(event.key))
      clearKeyboardFocus();
  }
  function movedFocus(event) {
    if (keyboardFocus && event.target !== keyboardFocus.from) clearKeyboardFocus();
  }
  async function actWithKeyboardFocus(from, action) {
    // Some engines activate a button without first focusing it. An empty
    // focus may follow that continuation, but never take over another control.
    const emptyContinuation = from === elements.again && doc.activeElement === doc.body;
    if ((!emptyContinuation && doc.activeElement !== from) || !doc.hasFocus() || doc.hidden) return action();
    clearKeyboardFocus();
    const position = action === machine.send ? editingPosition(elements.draft) : null;
    const ticket = {from};
    keyboardFocus = ticket;
    doc.addEventListener('focusin', movedFocus);
    doc.addEventListener('pointerdown', clearKeyboardFocus, true);
    doc.addEventListener('keydown', navigatedWhileWaiting, true);
    try {
      await action();
      if (keyboardFocus !== ticket || doc.hidden || !doc.hasFocus()
          || (doc.activeElement !== from && doc.activeElement !== doc.body)) return;
      clearKeyboardFocus();
      // A focused editor/button is removed while the request runs. For a
      // keyboard action, resume at a still-available, non-resend control.
      // Leave focus alone when authorization or the page has changed.
      const {phase} = machine.getView();
      if (from === elements.again) {
        if (phase === 'ready') elements.draft.focus();
        else if (machine.getView().canStartAnother) elements.again.focus();
        return;
      }
      if (phase === 'unsent') {
        const editor = elements.draft;
        // Preserve the textarea viewport independently of the page's focus.
        editor.focus({preventScroll: true});
        editor.scrollIntoView({block: 'nearest', inline: 'nearest'});
        if (position) restorePosition(editor, position);
      }
      else if (CAN_CHECK.has(phase)) elements.check.focus();
      else if (RELAY_RECOVER.has(phase)) elements.revise.focus();
      else if (FINISHED.has(phase) && phase !== 'done') {
        (machine.getView().canStartAnother ? elements.again : elements.status).focus();
      }
      else if (phase === 'done') elements.replyTitle.focus();
      else if (phase === 'model_unavailable') elements.status.focus();
    } finally {
      if (keyboardFocus === ticket) clearKeyboardFocus();
    }
  }
  function replaceDraft(active) {
    const old = elements.draft;
    const next = doc.createElement('textarea');
    for (const [name, value] of draftAttributes) next.setAttribute(name, value);
    next.disabled = !active;
    composing = false;
    old.disabled = true;
    old.value = '';
    elements.draft = next;
    draftActive = active;
    old.replaceWith(next);
  }
  replaceDraft(false);
  root.replaceChildren(content);
  // Keep a long prompt from pushing the receipt and reply off the phone.
  // Measure actual wrapping (including hard breaks); never shorten the text
  // used for submission or store a second copy in a preview.
  function fitQuestion() {
    const {question, questionToggle} = elements;
    const twoLines = 2 * parseFloat(host.getComputedStyle(question).lineHeight);
    questionToggle.hidden = question.scrollHeight <= Math.ceil(twoLines);
  }
  function expandQuestion(expanded) {
    elements.question.classList.toggle('mc-folded', !expanded);
    elements.questionToggle.setAttribute('aria-expanded', String(expanded));
    elements.questionToggle.textContent = expanded ? '收起全文' : '展开全文';
    fitQuestion();
  }
  elements.questionToggle.addEventListener('click', () => {
    expandQuestion(elements.questionToggle.getAttribute('aria-expanded') !== 'true');
  });
  // Long replies stay fully readable in normal document flow. This shortcut
  // only moves focus to the existing continuation; it does not activate it.
  function fitReplyJump() {
    elements.replyJump.hidden = elements.replyBlock.hidden || elements.again.hidden ||
      Math.min(host.innerWidth, host.innerHeight) >= 720 ||
      elements.reply.offsetHeight <= host.innerHeight * 2;
  }
  elements.replyJump.addEventListener('click', () => {
    if (!elements.replyJump.hidden && !elements.again.hidden && !elements.again.disabled)
      elements.again.focus();
  });
  elements.selectInvalid.addEventListener('click', () => {
    const editor = elements.draft;
    if (elements.selectInvalid.hidden || composing || editor.disabled || editor.readOnly ||
        machine.getView().draftIssue !== 'invalid' || editor.value.length > MAX_INPUT * 2) return;
    // Unicode mode skips valid surrogate pairs. The match index, like DOM
    // selections, is in UTF-16 units. Select only; never silently sanitize.
    const at = editor.value.search(/[\u0000\uD800-\uDFFF]/u);
    if (at < 0) return;
    editor.focus();
    editor.setSelectionRange(at, at + 1);
    if (editor.scrollHeight <= editor.clientHeight) return;
    // WebKit can select the right UTF-16 range and leave the editor many
    // screens away. Measure the rendered prefix, including soft wraps, in a
    // one-use native textarea. Never rewrite the real buffer or its undo stack.
    const style = host.getComputedStyle(editor);
    const probe = doc.createElement('textarea');
    probe.tabIndex = -1;
    probe.setAttribute('aria-hidden', 'true');
    probe.inert = true;
    probe.dir = style.direction;
    Object.assign(probe.style, {position:'fixed', visibility:'hidden',
      boxSizing:'content-box', width:(editor.clientWidth - parseFloat(style.paddingLeft)
        - parseFloat(style.paddingRight)) + 'px', height:'0', minHeight:'0', overflow:'hidden'});
    try {
      editor.after(probe);
      probe.value = editor.value.slice(0, at + 1);
      const bottom = probe.scrollHeight - parseFloat(style.paddingBottom);
      const top = bottom - parseFloat(style.lineHeight);
      if (top < editor.scrollTop || bottom > editor.scrollTop + editor.clientHeight)
        editor.scrollTop = Math.max(0, (top + bottom - editor.clientHeight) / 2);
    } finally {
      probe.value = '';
      probe.remove();
    }
  });
  elements.selectExcess.addEventListener('click', () => {
    const editor = elements.draft;
    if (elements.selectExcess.hidden || composing || editor.disabled || editor.readOnly ||
        machine.getView().draftIssue !== 'length') return;
    const value = editor.value;
    const range = excessRange(value);
    if (!range || range.start === null) return;
    editor.focus();
    editor.setSelectionRange(range.start, value.length);
    editor.scrollTop = editor.scrollHeight;
  });
  // Hardware-keyboard readers can copy the local reference without also
  // selecting the surrounding phone page. Leave Copy and the editor native.
  elements.previousReply.addEventListener('keydown', event => {
    const reader = elements.previousReply;
    if (event.target !== reader || doc.activeElement !== reader || elements.previous.hidden ||
        !elements.previous.open || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.shiftKey || event.ctrlKey === event.metaKey ||
        event.key.toLowerCase() !== 'a') return;
    const selection = host.getSelection();
    if (!selection) return;
    event.preventDefault();
    selection.selectAllChildren(reader);
  });
  elements.returnToDraft.addEventListener('click', () => {
    if (!elements.previous.open || elements.previous.hidden || elements.draft.disabled || elements.draft.readOnly) return;
    elements.previous.open = false;
    elements.draft.focus();
  });
  host.addEventListener('resize', fitReplyJump);
  const observer = host.ResizeObserver ? new host.ResizeObserver(() => {fitQuestion(); fitReplyJump();}) : null;
  observer?.observe(elements.reply);
  observer?.observe(elements.question);
  function paint(view) {
    if (view.phase === 'locked' || view.phase === 'revoked') clearKeyboardFocus();
    const writable = WRITABLE.has(view.phase);
    const held = view.phase === 'relay_draft_held';
    const active = writable || held;
    const priorPhase = content.dataset.phase;
    const restore = view.phase === 'unsent' && priorPhase === 'sending' && !doc.hidden ? pendingEdit : null;
    // Editing coordinates belong to the draft, not the focus ticket. A reader
    // may move to help while preflight is pending and still need the same edit.
    if (view.phase === 'sending' && WRITABLE.has(priorPhase) && !doc.hidden)
      pendingEdit = editingPosition(elements.draft);
    else if (view.phase !== 'sending') pendingEdit = null;
    if (draftActive !== active) replaceDraft(active);
    elements.draft.readOnly = held;
    const label = held ? '本次消息的原文（仅供查看）' : defaultLabel;
    if (elements.label.textContent !== label) elements.label.textContent = label;
    elements.controls.hidden = held;
    const [title, explanation] = COPY[view.phase];
    const help = view.recovering && view.phase === 'relay_read_interrupted'
      ? '恢复连接后再点「找回上一条」，不会重新发送。'
      : view.phase !== 'done' || view.canStartAnother ? explanation
        : '回复只显示在本页。要发新消息，请先在电脑核对续聊权限。';
    const firstDisplay = view.phase === 'done' && content.dataset.phase !== 'done';
    content.dataset.phase = view.phase;
    if (elements.state.textContent !== title) elements.state.textContent = title;
    if (elements.detail.textContent !== help) elements.detail.textContent = help;
    // The displayed IME candidate is not the last committed draft. Do not
    // announce that older draft's remaining budget or validation error.
    const visibleIssue = composing ? null : view.draftIssue;
    // An empty editor is neutral. A committed spacing/format-only paste looks
    // blank, but has a character count and cannot be sent: explain why.
    const visuallyEmpty = writable && !composing && view.draft.length > 0 && !hasNonFormattingText(view.draft);
    elements.draft.setAttribute('aria-invalid', String(Boolean(visibleIssue || visuallyEmpty)));
    // The live editor owns uncommitted IME text and its selected range.
    // Status/reference changes can repaint without an input event (notably
    // on background return). Never overwrite that buffer with the previous
    // committed draft. A disconnect still replaces and blanks the editor.
    if (!composing && !view.draftIssue && elements.draft.value !== view.draft) elements.draft.value = view.draft;
    // Known-unsent only: restore the edit without moving the reader away
    // from another control or reopening their keyboard.
    if (restore) restorePosition(elements.draft, restore);
    // Keep the receipt next to the message, even when the separate
    // connection panel is offscreen on small phones.
    const questionTitle = view.phase === 'waiting' || view.phase === 'read_interrupted'
      || (view.phase === 'checking' && view.received)
      ? '电脑已收到消息'
      : view.phase === 'relay_review' ? '待确认的消息'
      : view.phase === 'relay_review_expired' ? '等待超时的消息'
      : RELAY_RECOVER.has(view.phase) ? '未送达的消息'
      : (RELAY_PENDING.has(view.phase) || ['offline', 'uncertain', 'relay_read_interrupted', 'relay_unknown'].includes(view.phase)
        || (view.phase === 'checking' && view.question))
        ? '送达情况未确认' : '你的消息';
    if (elements.questionTitle.textContent !== questionTitle) elements.questionTitle.textContent = questionTitle;
    const changedQuestion = elements.question.textContent !== view.question;
    if (changedQuestion) elements.question.textContent = view.question;
    if (elements.reply.textContent !== view.reply) {
      elements.reply.textContent = view.reply;
      elements.replyTitle.textContent = view.reply && !hasNonFormattingText(view.reply)
        ? '小蛙的回复（无可见文字）' : '小蛙的回复';
    }
    if (elements.previousReply.textContent !== view.previousReply) {
      elements.previous.open = false;
      elements.previousReply.textContent = view.previousReply;
      elements.previousTitle.textContent = view.previousReply && !hasNonFormattingText(view.previousReply)
        ? '对照上一条回复（无可见文字）' : '对照上一条回复';
    }
    elements.previous.hidden = !view.previousReply;
    elements.returnToDraft.hidden = !writable;
    elements.send.disabled = composing || !view.canSend;
    elements.form.setAttribute('aria-busy', String(view.phase === 'sending' || view.phase === 'checking'));
    elements.questionBlock.hidden = !view.question;
    elements.replyBlock.hidden = !view.reply;
    elements.recoveryBlock.hidden = !view.recovering || !CAN_CHECK.has(view.phase) && view.phase !== 'checking';
    elements.timeline.hidden = !view.question && !view.reply && elements.recoveryBlock.hidden
      && !view.canStartAnother;
    elements.form.hidden = view.recovering;
    if (changedQuestion) expandQuestion(false);
    elements.count.textContent = view.remaining + ' 字可用';
    elements.count.hidden = !writable || composing || !view.draft;
    // Do not announce every edit as a live alert. Expose the same quiet
    // budget beside the editor and in its description. Count only bounded
    // rejected input in place; never retain the rejected string.
    const range = writable && !composing && view.draftIssue === 'length' ? excessRange(elements.draft.value) : null;
    const trim = !range ? '' : '还需删减 ' + range.excess + ' 字。' +
      (range.start === null ? '请在草稿中自行选择要删减的内容。' :
       range.extra ? '计数边界位于组合字符内。选中末尾会包含整个字符，共 ' +
         (range.excess + range.extra) + ' 字；也可从别处删减。' : '');
    elements.trimNote.hidden = !trim;
    elements.selectInvalid.hidden = !writable || visibleIssue !== 'invalid';
    elements.selectExcess.hidden = !range || range.start === null;
    const selectLabel = range?.extra ? '选中末尾（含完整组合字符）' : '选中超出部分';
    if (elements.selectExcess.textContent !== selectLabel) elements.selectExcess.textContent = selectLabel;
    if (elements.trimNote.textContent !== trim) elements.trimNote.textContent = trim;
    const budgetId = !elements.count.hidden ? elements.count.id : trim ? elements.trimNote.id : '';
    const described = [elements.help.id, elements.detail.id, budgetId].filter(Boolean).join(' ');
    if (elements.draft.getAttribute('aria-describedby') !== described)
      elements.draft.setAttribute('aria-describedby', described);
    const hint = visibleIssue === 'length' ? '消息超过 ' + MAX_INPUT + ' 字，请缩短后再发送。'
      : visibleIssue ? '消息包含无效字符，请修改后再发送。'
      : held ? '只能查看和选择原文，不能在本次审核下重新发送。'
      : view.phase === 'unsent' ? '未发送 · 草稿只留在本页，离开或断开后会清除。'
      : view.phase === 'scope_pending' ? '发送前重新核对原会话，草稿只留在本页。' : defaultHelp;
    const editorHint = visuallyEmpty ? '消息只有空白或不可见字符，请写下要发送的内容。' + hint : hint;
    if (elements.help.textContent !== editorHint) elements.help.textContent = editorHint;
    elements.check.hidden = !CAN_CHECK.has(view.phase);
    const checkText = view.recovering ? '找回上一条' : '查看回复';
    if (elements.check.textContent !== checkText) elements.check.textContent = checkText;
    elements.retry.hidden = view.recovering || !CAN_RETRY.has(view.phase);
    elements.revise.hidden = !view.question || !RELAY_RECOVER.has(view.phase);
    const reviseText = view.phase === 'relay_expired' ? '取回为草稿' : '查看原文';
    if (elements.revise.textContent !== reviseText) elements.revise.textContent = reviseText;
    elements.again.hidden = !view.canStartAnother;
    const againText = view.phase === 'relay_unknown' || view.phase === 'relay_recovery_unavailable'
      ? '写一条新消息' : '继续提问';
    if (elements.again.textContent !== againText) elements.again.textContent = againText;
    elements.actions.hidden = elements.check.hidden && elements.retry.hidden && elements.revise.hidden && elements.again.hidden;
    fitReplyJump();
    // Presentation only, after the state machine accepted and displayed the reply.
    // No text, scope, proof, or resend action leaves the composer.
    if (firstDisplay) onReplyShown?.();
  }
  const machine = createMobileComposerState({ onChange: paint });
  paint(machine.getView());

  elements.form.addEventListener('input', event => {
    if (event.target !== elements.draft) return;
    // Never rewrite a browser's Chinese IME candidate mid-composition.
    if (!composing && !event.isComposing && !machine.writeDraft(elements.draft.value)) paint(machine.getView());
  });
  elements.form.addEventListener('compositionstart', event => {
    if (event.target === elements.draft) {
      composing = true;
      paint(machine.getView());
    }
  });
  elements.form.addEventListener('compositionend', event => {
    if (event.target !== elements.draft) return;
    const startedHere = composing;
    composing = false;
    if (!startedHere || !machine.writeDraft(elements.draft.value)) paint(machine.getView());
  });
  elements.form.addEventListener('keydown', event => {
    if (event.target !== elements.draft) return;
    if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey
        || composing || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    // A quick preflight can restore and refocus this draft before keyup.
    // Holding the original shortcut is not a second decision to send it.
    if (event.repeat) return;
    if (machine.writeDraft(elements.draft.value)) {
      void actWithKeyboardFocus(event.target, machine.send);
    }
  });
  elements.form.addEventListener('submit', event => {
    event.preventDefault();
    if (composing || !machine.writeDraft(elements.draft.value)) return;
    const submit = event.submitter;
    if (submit === elements.send && submit.matches(':focus-visible')) {
      void actWithKeyboardFocus(submit, machine.send);
    } else void machine.send();
  });
  elements.check.addEventListener('click', event => {
    if (event.detail === 0) void actWithKeyboardFocus(elements.check, machine.checkReply);
    else void machine.checkReply();
  });
  elements.retry.addEventListener('click', event => {
    if (event.detail === 0) void actWithKeyboardFocus(elements.retry, machine.retry);
    else void machine.retry();
  });
  function returnToEditor(key, act, focus = true) {
    if (act()) {
      if (focus) elements.draft.focus();
      onReturnToEditor?.(key, machine.getView().canSend);
    }
  }
  elements.revise.addEventListener('click', () => returnToEditor('revise', machine.recoverDraft));
  elements.again.addEventListener('click', () => {
    if (!machine.getView().canStartAnother || elements.again.disabled) return;
    if (!prepareNewMessage) {
      returnToEditor('again', machine.newMessage);
      return;
    }
    // A cold continuation may need a round trip. Hold focus only for
    // the original activation; do not pull a reader back after they move.
    void actWithKeyboardFocus(elements.again, async () => {
      elements.again.disabled = true;
      try {
        // The transport may reconcile only a locally presented, verified
        // reply. Other terminal UI states are not a successful READ.
        const shown = machine.getView();
        if (await prepareNewMessage(shown.phase === 'done' && Boolean(shown.reply)) === true)
          returnToEditor('again', machine.newMessage, false);
      } catch { /* A failed check must leave the existing reply in place. */ }
      finally { elements.again.disabled = false; }
    });
  });
  const leave = () => { clearKeyboardFocus(); machine.disconnect(); };
  const leaveVisibleView = () => {
    if (!doc.hidden) return;
    // A late response belongs to the old key action, not to the view the
    // reader chose after switching apps. Do not reclaim its focus or scroll.
    clearKeyboardFocus();
    pendingEdit = null;
    machine.clearPreviousReply();
  };
  // A passive window listener is in place before WebKit starts handling a
  // wheel gesture on its scrolling thread; it never cancels the gesture.
  host.addEventListener('wheel', clearKeyboardFocus, {capture:true, passive:true});
  host.addEventListener('pagehide', leave);
  doc.addEventListener('visibilitychange', leaveVisibleView);
  return Object.freeze({
    connect: machine.connect,
    setContinuationNotice(text) {
      if (elements.nextNotice.textContent !== text) elements.nextNotice.textContent = text;
      elements.nextNotice.hidden = !text;
      if (text) elements.again.setAttribute('aria-describedby', elements.nextNotice.id);
      else elements.again.removeAttribute('aria-describedby');
    },
    requireScopeCheck: machine.requireScopeCheck,
    offerRecovery: machine.offerRecovery,
    disconnect: machine.disconnect,
    destroy() {
      host.removeEventListener('wheel', clearKeyboardFocus, true);
      host.removeEventListener('pagehide', leave);
      doc.removeEventListener('visibilitychange', leaveVisibleView);
      host.removeEventListener('resize', fitReplyJump);
      observer?.disconnect();
      machine.destroy();
      content.remove();
    },
  });
}
