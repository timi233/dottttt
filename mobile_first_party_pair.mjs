// The pairing invitation and claim are transient. Only the server sets the
// protected session cookie. No credential enters a URL, console, or Web Storage.
const PAIR = '/mobile/pair/';
const CHAT = '/mobile/chat/';
const CLAIM = '/api/mobile/pair/claim';
const REDEEM = '/api/mobile/pair/redeem';
const CLEAR_INVALID = '/api/mobile/pair/clear-invalid';
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
const CODE = /^[0-9]{6}$/;
const MAX_HOLD_MS = 120_000; // Upper bound only; the computer may expire an invite sooner.
const REQUEST_MS = 6_000;

const el = (id) => document.getElementById(id);
const form = el('invite-form');
const invite = el('invite');
const claimButton = el('claim-action');
const pane = el('compare-step');
const code = el('comparison-code');
const redeemButton = el('redeem-action');
const resetButton = el('reset-action');
const clearInvalid = el('clear-invalid-action');
const feedback = el('pair-status');
const openChat = el('open-chat');
const footer = openChat.parentElement;
const secureLink = window.isSecureContext && location.protocol === 'https:' && location.pathname === PAIR;
// Pairing is not useful if the same browser cannot open first-party chat.
// Keep these required capabilities aligned with mobile_first_party_phone.mjs.
const canContinueInBrowser = typeof globalThis.crypto?.randomUUID === 'function'
  && typeof Object.hasOwn === 'function' && typeof globalThis.AbortController === 'function'
  && typeof globalThis.fetch === 'function' && typeof globalThis.TextEncoder === 'function';
const secure = secureLink && canContinueInBrowser;
const unavailable = !secureLink ? '配对只通过电脑提供的安全连接进行。'
  : '当前浏览器不能续聊。请用手机的系统浏览器打开电脑提供的链接。没有提交邀请。';

let claim = null;
let expires = 0, claimWall = 0;
let expiryTimer = null;
let current = null;
let hidden = false;
// In-document navigation hint only. It never carries a credential, survives a
// reload, declares pairing success, or permits an automatic bootstrap/POST.
let redeemNeedsCheck = false;
const UNKNOWN_REDEEM = '未能确认配对结果。先检查续聊状态；若还不能续聊，请在电脑核对或使用新邀请。';

const say = (text) => { feedback.textContent = text; };
// While a receipt is in flight, the reader can move to Help or the
// continuation link. Don't reopen the keyboard or drag them back into the
// pairing form. Disabled controls may legitimately leave focus on body.
const followPairAction = (...controls) => !document.hidden &&
  (document.activeElement === document.body || controls.includes(document.activeElement));

// Only change the existing, fixed same-origin navigation affordance. A lost
// redeem receipt neither proves a cookie nor licenses a new invitation.
// The user can first check continuation and still choose to pair again.
function preferContinuation(prefer) {
  if (prefer) {
    if (openChat.parentElement === footer) form.before(openChat);
  } else if (openChat.parentElement !== footer) footer.prepend(openChat);
  openChat.textContent = prefer ? '先检查续聊状态' : '已经配对？打开续聊';
  openChat.classList.toggle('pair-recovery-link', prefer);
  form.classList.toggle('pair-invite-fallback', prefer);
}
function showInvite(message = '', focus = false, offerClear = false, preferChat = false) {
  clearTimeout(expiryTimer);
  expiryTimer = null;
  claim = null;
  expires = claimWall = 0;
  invite.value = '';
  code.textContent = '';
  code.setAttribute('aria-label', '配对码');
  pane.hidden = true;
  form.hidden = false;
  invite.disabled = claimButton.disabled = !secure || hidden;
  redeemButton.disabled = resetButton.disabled = true;
  clearInvalid.hidden = clearInvalid.disabled = !secure || hidden || !offerClear;
  preferContinuation(preferChat);
  say(message);
  if (focus && !invite.disabled) invite.focus();
}

// Reconcile active time with time asleep. Never extend the previous
// deadline or use it as authority; only the computer can approve pairing.
function remaining() {
  const wallElapsed = Date.now() - claimWall;
  const now = performance.now();
  if (wallElapsed < 0 || !Number.isFinite(wallElapsed)) return 0;
  expires = Math.min(expires, now + MAX_HOLD_MS - wallElapsed);
  return expires - now;
}

function expireComparison() {
  // Don't race a redeem already issued before the local upper bound.
  if (claim !== null && !current) showInvite('已超过核对时限，请在电脑上生成新邀请。');
}

function armComparison() {
  if (claim === null || current) return;
  clearTimeout(expiryTimer);
  const left = remaining();
  if (left <= 0) return expireComparison();
  expiryTimer = setTimeout(expireComparison, Math.ceil(left));
}

function showCompare(result, focus) {
  claim = result.claim;
  armComparison();
  if (claim === null) return;
  invite.value = '';
  form.hidden = true;
  pane.hidden = false;
  code.textContent = result.code;
  code.setAttribute('aria-label', `配对码：${result.code.split('').join(' ')}`);
  redeemButton.disabled = resetButton.disabled = false;
  clearInvalid.hidden = clearInvalid.disabled = true;
  say('配对码已生成。请先在电脑上核对。');
  if (focus) el('compare-title').focus();
}

async function request(path, data, headers = {}) {
  const controller = new AbortController();
  current = controller;
  const timer = setTimeout(() => controller.abort(), REQUEST_MS);
  try {
    // On WebKit no-referrer can also suppress Origin on same-origin POST.
    // Send only the origin to this fixed same-origin route, never page paths.
    const response = await fetch(path, {
      method:'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store',
      redirect:'error', referrerPolicy:'strict-origin', signal:controller.signal, headers:{'Content-Type':'application/json', ...headers},
      body:JSON.stringify(data),
    });
    if (current !== controller || hidden) return {state:'ignored'};
    if (response.status === 403) return {state:'denied'};
    if (!response.ok) return {state:'unavailable'};
    const result = await response.json();
    if (current !== controller || hidden) return {state:'ignored'};
    return {state:'ok', result};
  } catch {
    return {state:current !== controller || hidden ? 'ignored' : 'unavailable'};
  } finally {
    clearTimeout(timer);
    if (current === controller) current = null;
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!secure || hidden || current || claim !== null) return;
  let value = invite.value.trim();
  invite.value = '';
  if (!TOKEN.test(value)) {
    showInvite('请粘贴电脑生成的完整邀请串，不是六位配对码。', true);
    return;
  }
  // A new invitation is an explicit alternative, not an automatic replay.
  redeemNeedsCheck = false;
  preferContinuation(false);
  invite.disabled = claimButton.disabled = clearInvalid.disabled = true;
  say('正在向电脑核对邀请…');
  claimWall = Date.now();
  expires = performance.now() + MAX_HOLD_MS;
  const waiting = request(CLAIM, {invite:value});
  value = '';
  const {state, result} = await waiting;
  if (state === 'ignored' || hidden) return;
  const follow = followPairAction(invite, claimButton);
  if (state === 'denied') {
    showInvite('邀请无法使用。如果原配对已失效，可以先清除再试；已配对则可直接打开续聊。', follow, true);
    return;
  }
  if (state !== 'ok' || !result || typeof result.claim !== 'string' || typeof result.code !== 'string' ||
      !TOKEN.test(result.claim) || !CODE.test(result.code)) {
    showInvite('没能确认邀请是否有效。它可能已经用过，请生成新邀请再试。', follow);
    return;
  }
  showCompare(result, follow);
});

redeemButton.addEventListener('click', async () => {
  if (!secure || hidden || current || claim === null) return;
  if (remaining() <= 0) return expireComparison();
  const ownedFocus = document.activeElement === redeemButton;
  redeemButton.disabled = resetButton.disabled = true;
  // The computer can commit before this document is put away. Mark the
  // unknown state before issuing the request, not after a failed response.
  redeemNeedsCheck = true;
  say('正在查看电脑是否已确认…');
  const {state, result} = await request(REDEEM, {claim});
  if (state === 'ignored' || hidden) return;
  if (state === 'ok' && result?.state === 'paired') {
    redeemNeedsCheck = false;
    showInvite('配对完成，正在打开续聊。');
    location.replace(CHAT);
    return;
  }
  if (state === 'denied') {
    redeemNeedsCheck = false;
    armComparison();
    if (claim === null) return;
    // The server deliberately does not distinguish not-yet-approved from
    // expired/rejected/used. Keep only the exact claim for an explicit retry.
    redeemButton.disabled = resetButton.disabled = false;
    say('还不能完成配对。请先在电脑上确认；已确认仍不行时，使用新邀请。');
    if (followPairAction(redeemButton)) redeemButton.focus();
    return;
  }
  const focused = document.activeElement;
  const followControl = focused === openChat ||
    ownedFocus && (focused === redeemButton || focused === document.body);
  showInvite(UNKNOWN_REDEEM, false, false, true);
  // Do not pull the keyboard onto a new invitation, or steal focus from
  // help the user chose while the network request was pending.
  if (followControl && !document.hidden) openChat.focus();
});

resetButton.addEventListener('click', () => {
  if (!current && !hidden) showInvite('请在电脑上生成新邀请。', true);
});
clearInvalid.addEventListener('click', async () => {
  if (!secure || hidden || current || clearInvalid.hidden || clearInvalid.disabled || claim !== null) return;
  invite.value = '';
  invite.disabled = claimButton.disabled = clearInvalid.disabled = true;
  say('正在请电脑核对失效配对…');
  const {state, result} = await request(CLEAR_INVALID, {}, {'X-Dot-Mobile-Clear-Invalid':'v1'});
  if (state === 'ignored' || hidden) return;
  const follow = followPairAction(clearInvalid);
  if (state === 'ok' && result?.state === 'cleared') {
    showInvite('已清除失效配对。请粘贴有效的邀请，再次配对。', follow);
  } else if (state === 'denied') {
    showInvite('电脑没有清除配对。已配对可直接打开续聊；如无法续聊，可用新无痕窗口配对。', follow);
  } else {
    showInvite('没能确认是否清除。请重新粘贴有效的邀请再试。', follow);
  }
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !hidden) armComparison();
});
window.addEventListener('pagehide', () => {
  hidden = true;
  const previous = current;
  current = null;
  previous?.abort();
  showInvite();
});
window.addEventListener('pageshow', (event) => {
  if (event.persisted) {
    hidden = false;
    if (secure && redeemNeedsCheck) showInvite(UNKNOWN_REDEEM, false, false, true);
    else showInvite(secure ? '请在电脑上生成新邀请。' : unavailable);
  }
});
if (secure && location.hash) history.replaceState(null, '', PAIR);
showInvite(secure ? '' : unavailable);
