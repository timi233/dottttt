import {createEnrolledConversationReadiness} from './mobile_enrolled_conversation_readiness.mjs';

// Origin supplied by the reviewed native loader, never browser input.
const PATH = '/mobile/enrolled/pair/';
const MAX_RESPONSE = 512;
const MAX_COMPARE_MS = 120_000; // Upper bound only; native invite may expire sooner.
const origin = document.documentElement.dataset.enrolledOrigin;
if (origin && window.isSecureContext && location.href === origin + PATH) {
  const readiness = createEnrolledConversationReadiness({
    enabled: true, confirmed: true, secure: window.isSecureContext,
    trustedOrigin: origin, observedOrigin: location.origin,
  });
  if (readiness) mount(readiness, document.documentElement.dataset.enrolledReadiness === 'on');
}

async function receipt(command, signal) {
  const response = await fetch(command.url, {...command.options, signal, referrerPolicy:'strict-origin'});
  const length = response.headers.get('Content-Length');
  if (response.status !== 200 || response.type !== 'basic' || response.url !== command.url ||
      response.headers.get('Cache-Control') !== 'no-store' ||
      response.headers.get('Content-Type') !== 'application/json' ||
      !/^[1-9][0-9]{0,2}$/.test(length ?? '') || Number(length) > MAX_RESPONSE) return null;
  const raw = await response.text();
  // Pairing wire is bounded ASCII JSON.
  if (raw.length !== Number(length) || /[^\x20-\x7e]/.test(raw)) return null;
  return {url:response.url, status:response.status, body:JSON.parse(raw)};
}

function mount(readiness, readinessEnabled) {
  const pairing = readiness.pairing;
  let history = null;
  if (document.documentElement.dataset.enrolledHistory === 'on')
    import('./mobile_enrolled_history_reader.mjs').then(m => {
      history=m.mountEnrolledHistory(origin,()=>pairing.view().paired);
    }).catch(()=>{});
  const $ = (id) => document.getElementById(id);
  const invitation = $('invitation'), status = $('status'), code = $('code');
  let active = null, compareTimer = 0, compareEnd = 0, compareWall = 0, note = '';
  let scopeRequest = null, scopeTimer = 0;
  const scopeButton = $('check-scope'), scopeStatus = $('scope-status');
  function paintScope() {
    clearTimeout(scopeTimer);
    const view = readiness.view();
    const shown = readinessEnabled && pairing.view().paired && !document.hidden;
    $('scope-check').hidden = !shown;
    const checking = shown && view.state === 'checking';
    scopeButton.disabled = !shown || (!view.canCheck && document.activeElement !== scopeButton);
    scopeButton.textContent = checking ? '正在检查…' : '检查电脑分享';
    if (checking) scopeButton.setAttribute('aria-disabled', 'true');
    else scopeButton.removeAttribute('aria-disabled');
    const message = shown ? view.message : '';
    if (scopeStatus.textContent !== message) scopeStatus.textContent = message;
    if (shown && view.validForMs > 0) scopeTimer = setTimeout(paintScope, Math.ceil(view.validForMs));
  }
  function invalidateScope() {
    const task = scopeRequest; scopeRequest = null;
    clearTimeout(scopeTimer);
    if (task) { clearTimeout(task.timer); task.abort.abort(); }
    readiness.invalidate();
    paintScope();
  }
  scopeButton.addEventListener('click', (event) => {
    if (!event.isTrusted || !readinessEnabled || scopeRequest || document.hidden) return;
    const command = readiness.check({requested: true});
    if (!command) return;
    const task = {abort: new AbortController(), timer: 0};
    scopeRequest = task;
    const done = result => {
      if (scopeRequest !== task) return;
      scopeRequest = null;
      clearTimeout(task.timer);
      if (document.hidden) invalidateScope();
      else { readiness.complete(command.ref, result); paintScope(); }
    };
    task.timer = setTimeout(() => { task.abort.abort(); done(null); }, command.timeoutMs);
    paintScope();
    Promise.resolve().then(() => scopeRequest === task && !document.hidden ?
      receipt(command, task.abort.signal) : null).then(done, () => done(null));
  });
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
    paintScope();
    history?.paint();
  }

  function clearComparison() {
    clearTimeout(compareTimer);
    compareTimer = compareEnd = compareWall = 0;
  }

  // Sleep must not extend expiry.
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
      const focused = document.activeElement;
      const follow = focused === document.body || ['invitation','start','redeem','confirm-again'].includes(focused?.id);
      paint();
      if (document.hidden || !document.hasFocus() || !follow) return;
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
    pairing.discard(); // Local only.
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
    invalidateScope();
    readiness.close();
    invitation.value = note = '';
    paint();
  }
  $('exit').addEventListener('click', end);
  window.addEventListener('pagehide', end);
  window.addEventListener('offline', invalidateScope);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      if (pairing.view().canRedeem) armComparison();
      else paint();
      return;
    }
    invitation.value = '';
    invalidateScope();
    if (active) {
      const task = active;
      task.abort.abort();
      task.done(null);
    }
  });
  paint();
}
