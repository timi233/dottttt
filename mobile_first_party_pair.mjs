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
let expires = 0;
let expiryTimer = null;
let current = null;
let hidden = false;

const say = (text) => { feedback.textContent = text; };
function showInvite(message = '', focus = false, offerClear = false) {
  clearTimeout(expiryTimer);
  expiryTimer = null;
  claim = null;
  expires = 0;
  invite.value = '';
  code.textContent = '';
  code.setAttribute('aria-label', '配对码');
  pane.hidden = true;
  form.hidden = false;
  invite.disabled = claimButton.disabled = !secure || hidden;
  redeemButton.disabled = resetButton.disabled = true;
  clearInvalid.hidden = clearInvalid.disabled = !secure || hidden || !offerClear;
  say(message);
  if (focus && !invite.disabled) invite.focus();
}

function showCompare(result, duration) {
  claim = result.claim;
  expires = performance.now() + duration;
  expiryTimer = setTimeout(() => {
    // Don't race a valid redeem that was issued before the local upper bound.
    // The server decides whether that request is still actually valid.
    if (!current) showInvite('邀请已失效，请在电脑上生成新邀请。', true);
  }, duration);
  invite.value = '';
  form.hidden = true;
  pane.hidden = false;
  code.textContent = result.code;
  code.setAttribute('aria-label', `配对码：${result.code.split('').join(' ')}`);
  redeemButton.disabled = resetButton.disabled = false;
  clearInvalid.hidden = clearInvalid.disabled = true;
  say('配对码已生成。请先在电脑上核对。');
  el('compare-title').focus();
}

async function request(path, data, headers = {}) {
  const controller = new AbortController();
  current = controller;
  const timer = setTimeout(() => controller.abort(), REQUEST_MS);
  try {
    const response = await fetch(path, {
      method:'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store',
      redirect:'error', signal:controller.signal, headers:{'Content-Type':'application/json', ...headers},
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
  invite.disabled = claimButton.disabled = clearInvalid.disabled = true;
  say('正在向电脑核对邀请…');
  const started = performance.now();
  const waiting = request(CLAIM, {invite:value});
  value = '';
  const {state, result} = await waiting;
  if (state === 'ignored' || hidden) return;
  if (state === 'denied') {
    showInvite('邀请无法使用。如果原配对已失效，可以先清除再试；已配对则可直接打开续聊。', true, true);
    return;
  }
  const duration = MAX_HOLD_MS - (performance.now() - started);
  if (state !== 'ok' || !result || typeof result.claim !== 'string' || typeof result.code !== 'string' ||
      !TOKEN.test(result.claim) || !CODE.test(result.code) || duration <= 0) {
    showInvite('没能确认邀请是否有效。它可能已经用过，请生成新邀请再试。', true);
    return;
  }
  showCompare(result, duration);
});

redeemButton.addEventListener('click', async () => {
  if (!secure || hidden || current || claim === null) return;
  if (performance.now() >= expires) {
    showInvite('邀请已失效，请在电脑上生成新邀请。', true);
    return;
  }
  redeemButton.disabled = resetButton.disabled = true;
  say('正在查看电脑是否已确认…');
  const {state, result} = await request(REDEEM, {claim});
  if (state === 'ignored' || hidden) return;
  if (state === 'ok' && result?.state === 'paired') {
    showInvite('配对完成，正在打开续聊。');
    location.replace(CHAT);
    return;
  }
  if (state === 'denied' && performance.now() < expires) {
    // The server deliberately does not distinguish not-yet-approved from
    // expired/rejected/used. Keep only the exact claim for an explicit retry.
    redeemButton.disabled = resetButton.disabled = false;
    say('还不能完成配对。请先在电脑上确认；已确认仍不行时，使用新邀请。');
    redeemButton.focus();
    return;
  }
  showInvite('未能确认配对结果。先打开续聊看看；如未配对，请用新邀请。', true);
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
  if (state === 'ok' && result?.state === 'cleared') {
    showInvite('已清除失效配对。请粘贴有效的邀请，再次配对。', true);
  } else if (state === 'denied') {
    showInvite('电脑没有清除配对。已配对可直接打开续聊；如无法续聊，可用新无痕窗口配对。', true);
  } else {
    showInvite('没能确认是否清除。请重新粘贴有效的邀请再试。', true);
  }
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
    showInvite(secure ? '请在电脑上生成新邀请。' : unavailable);
  }
});
if (secure && location.hash) history.replaceState(null, '', PAIR);
showInvite(secure ? '' : unavailable);
