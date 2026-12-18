import {createEnrolledPairingCompletion} from './mobile_enrolled_pairing_completion.mjs';

// Opt-in asset only. The trusted native mount must fill this otherwise blank
// exact HTTPS origin after its own verification; never derive it from Host,
// a URL parameter, storage, or browser state. No default listener serves it.
const PATH = '/mobile/enrolled/pair/';
const MAX_RESPONSE = 512;
const MAX_COMPARE_MS = 120_000; // Upper bound only; native invite may expire sooner.
const origin = document.documentElement.dataset.enrolledOrigin;
if (origin && window.isSecureContext && location.href === origin + PATH) {
  const pairing = createEnrolledPairingCompletion({
    enabled: true, confirmed: true, secure: window.isSecureContext,
    trustedOrigin: origin, observedOrigin: location.origin,
  });
  if (pairing) mount(pairing);
}

async function receipt(command, signal) {
  const response = await fetch(command.url, {...command.options, signal, referrerPolicy:'no-referrer'});
  const length = response.headers.get('Content-Length');
  if (response.status !== 200 || response.type !== 'basic' || response.url !== command.url ||
      response.headers.get('Cache-Control') !== 'no-store' ||
      response.headers.get('Content-Type') !== 'application/json' ||
      !/^[1-9][0-9]{0,2}$/.test(length ?? '') || Number(length) > MAX_RESPONSE) return null;
  const raw = await response.text();
  // Existing pairing wire is bounded ASCII JSON. Browser / verified native
  // listener own certificate and cookie handling; neither is touched here.
  if (raw.length !== Number(length) || /[^\x20-\x7e]/.test(raw)) return null;
  return {url:response.url, status:response.status, body:JSON.parse(raw)};
}

function mount(pairing) {
  const $ = (id) => document.getElementById(id);
  const invitation = $('invitation'), status = $('status'), code = $('code');
  let active = null, compareTimer = 0, compareEnd = 0, compareWall = 0, note = '';
  const text = Object.freeze({
    invite: '请先在电脑上生成新的邀请。',
    claiming: '正在核对这次邀请…',
    compare: '配对码已生成，还没有完成配对。',
    redeeming: '手机正在提交这次确认…',
    confirming: '手机正在确认结果，还没有完成配对。',
    uncertain: '还不能确认结果。可继续确认这次配对。如果电脑已核对旧配对并给了新邀请，也可以使用新邀请。',
    paired: '手机已收到这次配对的确认。',
    closed: '本页已结束，不会恢复或重发先前的请求。',
  });

  function paint() {
    const view = pairing.view();
    $('invite-step').hidden = !['invite', 'claiming'].includes(view.state);
    invitation.disabled = $('start').disabled = !view.canClaim;
    $('compare').hidden = !view.canRedeem;
    $('redeem').disabled = !view.canRedeem;
    $('replace').hidden = $('replace').disabled = !(view.canRedeem || view.canConfirmAgain);
    code.textContent = view.code ?? '';
    code.setAttribute('aria-label', view.code ? '配对码：' + [...view.code].join(' ') : '配对码');
    $('confirm-again').hidden = $('confirm-again').disabled = !view.canConfirmAgain;
    $('paired').hidden = !view.paired;
    $('exit').disabled = view.state === 'closed';
    const message = note || (view.notice === 'invite_unconfirmed' ?
      '没能核对这次邀请。它可能已用过，请在电脑上查看并生成新邀请。' : text[view.state]);
    if (status.textContent !== message) status.textContent = message;
  }

  function clearComparison() {
    clearTimeout(compareTimer);
    compareTimer = compareEnd = compareWall = 0;
  }

  // Some phones pause the monotonic clock during sleep. Wall time may
  // shorten, never extend the local limit; the server may refuse sooner.
  function remaining() {
    const wallElapsed = Date.now() - compareWall;
    const now = performance.now();
    if (wallElapsed < 0 || !Number.isFinite(wallElapsed)) return 0;
    compareEnd = Math.min(compareEnd, now + MAX_COMPARE_MS - wallElapsed);
    return compareEnd - now;
  }

  function armComparison() {
    clearTimeout(compareTimer);
    const left = remaining();
    if (left <= 0) return expireComparison();
    compareTimer = setTimeout(expireComparison, Math.ceil(left));
  }

  function expireComparison() {
    if (!pairing.view().canRedeem) return;
    clearComparison();
    pairing.discard();
    note = '已超过核对时限，请在电脑上生成新邀请。';
    paint(); // A timeout should not pop up the keyboard on wake.
  }

  function run(command, finishFocus = null) {
    if (!command || active) return;
    const task = {abort:new AbortController(), timer:0, done:null};
    active = task;
    task.done = (value) => {
      if (active !== task) return;
      active = null;
      clearTimeout(task.timer);
      const next = pairing.complete(command.ref, document.hidden ? null : value);
      if (next) return run(next);
      const view = pairing.view();
      if (view.canRedeem) {
        armComparison();
        if (!pairing.view().canRedeem) return;
      } else if (view.state === 'invite') clearComparison();
      paint();
      if (document.hidden) return;
      if (view.canRedeem) $('compare-title').focus();
      else if (view.paired) $('paired-title').focus();
      else if (view.canConfirmAgain) $('confirm-again').focus();
      else if (finishFocus && !finishFocus.disabled) finishFocus.focus();
    };
    task.timer = setTimeout(() => {
      task.abort.abort();
      task.done(null);
    }, command.timeoutMs);
    paint();
    Promise.resolve().then(() => active === task && !document.hidden ?
      receipt(command, task.abort.signal) : null).then(task.done, () => task.done(null));
  }

  function begin(event) {
    if (active || document.hidden || !event.isTrusted) return;
    const command = pairing.begin(invitation.value.trim());
    invitation.value = '';
    if (!command) {
      note = '请粘贴电脑生成的完整邀请，不是六位配对码。';
      paint();
      invitation.focus();
      return;
    }
    note = '';
    compareWall = Date.now();
    compareEnd = performance.now() + MAX_COMPARE_MS;
    run(command, invitation);
  }
  $('start').addEventListener('click', begin);
  invitation.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing || event.repeat) return;
    event.preventDefault();
    begin(event);
  });
  $('redeem').addEventListener('click', (event) => {
    if (active || document.hidden || !event.isTrusted || !pairing.view().canRedeem) return;
    if (remaining() <= 0) return expireComparison();
    clearComparison();
    run(pairing.redeem());
  });
  $('confirm-again').addEventListener('click', (event) => {
    if (!active && !document.hidden && event.isTrusted) run(pairing.confirmAgain());
  });
  $('replace').addEventListener('click', (event) => {
    const view = pairing.view();
    if (active || document.hidden || !event.isTrusted || !(view.canRedeem || view.canConfirmAgain)) return;
    clearComparison();
    pairing.discard(); // Only local state. Never cancel the desktop attempt or delete its cookie.
    note = view.canConfirmAgain ? '已停止在本页确认旧配对，不会撤销电脑端的配对。请粘贴电脑新生成的邀请。' : '';
    paint();
    invitation.focus();
  });
  function end() {
    const task = active;
    active = null;
    if (task) {
      clearTimeout(task.timer);
      task.abort.abort();
    }
    clearComparison();
    pairing.close();
    invitation.value = note = '';
    paint();
  }
  $('exit').addEventListener('click', end);
  window.addEventListener('pagehide', end);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      if (pairing.view().canRedeem) armComparison();
      else paint();
      return;
    }
    invitation.value = '';
    if (active) {
      const task = active;
      task.abort.abort();
      task.done(null); // Never start another request from a hidden page.
    }
  });
  paint();
}
