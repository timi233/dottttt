import {createEnrolledTextTurn} from './mobile_enrolled_text_turn.mjs';

// Evidence only. No product listener serves this bundle. The approved mock
// connector is injected by the browser harness; there is no default fetch.
const origin = 'https://scope-ui.invalid:9443';
const connector = window.dotEnrolledScopeFixture;
if (location.href === origin + '/_fixture/scope/' && window.isSecureContext &&
    typeof connector?.run === 'function') mount();

function mount() {
  const text = createEnrolledTextTurn({
    enabled: true, confirmed: true, secure: window.isSecureContext,
    trustedOrigin: origin, observedOrigin: location.origin,
  });
  if (!text) return;
  const shell = text.scope;
  const pair = shell.pairing;
  const $ = (id) => document.getElementById(id);
  const form = $('invite-form'), invite = $('invite'), check = $('check'), notice = $('notice');
  const permit = $('permit'), input = $('text'), send = $('send'), read = $('read'), answer = $('answer');
  let active = null, ttl = 0, hint = '', draftHint = '';
  const pairText = Object.freeze({
    invite: '请在电脑上生成新的演练邀请。重新打开不会恢复配对，也不会重发消息。',
    claiming: '正在核对演练邀请…',
    compare: '请先在电脑上核对这六位配对码。配对本身不分享会话。',
    redeeming: '正在向电脑确认配对…',
    confirming: '收到临时回执，配对还没确认…',
    uncertain: '还不能确认这次配对。可以继续确认，但不会重发配对请求。',
    closed: '演练已退出，已清除本页的检查结果。',
  });

  function render() {
    clearTimeout(ttl);
    ttl = 0;
    const pv = pair.view(), sv = shell.view(), tv = text.view();
    const open = pv.state !== 'closed';
    form.hidden = !['invite', 'claiming'].includes(pv.state);
    invite.disabled = $('claim').disabled = !pv.canClaim;
    $('compare').hidden = pv.state !== 'compare';
    $('code').textContent = pv.code ?? '';
    $('redeem').disabled = !pv.canRedeem;
    $('scope').hidden = !pv.paired;
    // When this message has the floor, keep its input/action in the first
    // phone viewport, rather than repeat the already completed setup.
    const setup = ['locked', 'permission_check', 'permission_unknown', 'occupied'].includes(tv.phase);
    check.hidden = !setup;
    check.disabled = !sv.canCheck || Boolean(active);
    permit.hidden = !(tv.canProbe || tv.phase === 'permission_check');
    permit.disabled = !tv.canProbe || Boolean(active);
    $('compose').hidden = input.disabled = !tv.showComposer;
    if (input.value !== tv.draft) input.value = tv.draft;
    send.disabled = !tv.canSend || Boolean(active);
    read.hidden = !(tv.canRead || tv.phase === 'checking');
    read.disabled = !tv.canRead || Boolean(active);
    answer.hidden = !tv.reply;
    const replyNode = $('answer-text');
    if (replyNode.textContent !== tv.reply) replyNode.textContent = tv.reply;
    $('confirm-again').hidden = $('confirm-again').disabled = !pv.canConfirmAgain;
    const canDiscard = pv.canRedeem || pv.canConfirmAgain;
    $('discard').hidden = $('discard').disabled = !canDiscard;
    $('exit').disabled = !open;
    const scopeCopy = sv.state === 'ready' ?
      '本次检查确认了电脑选定的会话。发送文字需要电脑另行允许。' : sv.message;
    const message = tv.phase === 'revoked' ? tv.message : hint || (
      pv.paired ? (tv.showComposer && draftHint ? draftHint : tv.phase === 'locked' ? scopeCopy : tv.message) :
        pv.notice === 'invite_unconfirmed' ? '没能核对这个邀请码。请在电脑上生成一个新邀请。' :
        (pairText[pv.state] || sv.message));
    if (notice.textContent !== message) notice.textContent = message;
    // One local repaint at expiry, not a transport action or polling.
    const limits = [sv.validForMs, tv.validForMs].filter((ms) => ms > 0);
    if (limits.length) ttl = setTimeout(render, Math.ceil(Math.min(...limits)));
  }

  function cancel() {
    const task = active;
    active = null;
    if (task) {
      clearTimeout(task.timer);
      task.abort.abort();
    }
  }

  function perform(command, owner, restore = null) {
    if (!command || active !== null || document.hidden) return;
    const task = {owner, abort: new AbortController(), timer: 0};
    active = task;
    render();
    const settle = (observed) => {
      if (active !== task) return;
      clearTimeout(task.timer);
      active = null;
      const wasPaired = pair.view().paired;
      const follow = owner.complete(command.ref, observed);
      if (follow) {
        perform(follow, owner);
        return;
      }
      render();
      if (pair.view().canRedeem) $('compare-title').focus();
      if (pair.view().paired && !wasPaired) $('scope-title').focus();
      if (owner === text && text.view().showComposer) input.focus();
      else if (owner === text && text.view().phase === 'received') $('answer-title').focus();
      else if (owner === text && restore === send && !read.hidden && !read.disabled) read.focus();
      else if (restore && !restore.disabled && document.hasFocus()) restore.focus({preventScroll: true});
    };
    task.timer = setTimeout(() => {
      task.abort.abort();
      settle(null);
    }, command.timeoutMs);
    // The only caller that can provide this fixture transport is the harness.
    Promise.resolve().then(() => active === task ?
      connector.run(command, task.abort.signal) : null).then(settle, () => settle(null));
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (active || document.hidden) return;
    const command = pair.begin(invite.value.trim());
    invite.value = '';
    hint = command ? '' : '请粘贴完整的演练邀请。';
    if (command) perform(command, pair);
    else render();
  });
  $('redeem').addEventListener('click', () => perform(pair.redeem(), pair));
  $('confirm-again').addEventListener('click', () => perform(pair.confirmAgain(), pair));
  $('discard').addEventListener('click', () => {
    pair.discard();
    invite.value = hint = '';
    render();
    invite.focus();
  });
  check.addEventListener('click', (event) => {
    if (active || document.hidden || !event.isTrusted) return;
    draftHint = '';
    perform(shell.check({requested: true}), shell, document.activeElement === check ? check : null);
  });
  permit.addEventListener('click', (event) => {
    if (active || document.hidden || !event.isTrusted) return;
    perform(text.probe({requested: true}), text, permit);
  });
  input.addEventListener('input', () => {
    draftHint = text.writeDraft(input.value) ? '' : '这条文字太长或包含无效字符，请调整后再发送。';
    render();
  });
  send.addEventListener('click', (event) => {
    if (active || document.hidden || !event.isTrusted) return;
    draftHint = '';
    perform(text.send({requested: true}), text, send);
    render();
  });
  read.addEventListener('click', (event) => {
    if (active || document.hidden || !event.isTrusted) return;
    const command = text.read({requested: true});
    if (command) perform(command, text, read);
    else render(); // Handle an expiry between the last paint and this tap.
  });

  function suspend() {
    const pairingWasPending = active?.owner === pair;
    cancel();
    invite.value = hint = draftHint = '';
    if (pairingWasPending) text.close(); // no late or automatic redemption
    else text.suspend();
    render();
  }
  function exit() {
    cancel();
    text.close();
    invite.value = hint = draftHint = '';
    render();
  }
  // This fixture can explicitly model a known native invalidation. It is not
  // a product subscription or proof that a real phone receives native push.
  connector.onInvalidation?.((kind) => {
    if (kind === 'scope_changed') suspend();
    if (kind === 'revoked' && pair.view().paired) {
      cancel();
      invite.value = hint = draftHint = '';
      text.close({revoked: true});
      render();
    }
  });
  $('exit').addEventListener('click', exit);
  window.addEventListener('blur', suspend);
  window.addEventListener('focus', render);
  document.addEventListener('visibilitychange', () => { if (document.hidden) suspend(); });
  window.addEventListener('pagehide', exit);
  window.addEventListener('pageshow', render);
  render();
}
