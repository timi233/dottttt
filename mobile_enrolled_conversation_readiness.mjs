import {createEnrolledPairingCompletion} from './mobile_enrolled_pairing_completion.mjs';

// Source-only adapter. It owns the genuine pairing controller; callers cannot
// pass a "paired" flag or substitute a stock receipt. No network/DOM/storage,
// navigation, background refresh or conversation capability.
const BOOT = '/api/mobile/enrolled/chat/bootstrap';
const REQUEST_MS = 6_000;
const MAX_SCOPE_S = 120; // EnrolledConversationOwner.grant protocol limit.
const UUID = /^[a-f0-9]{32}$/;
const HEADERS = Object.freeze({
  'Content-Type': 'application/json', 'x-dot-mobile-enrolled-bootstrap': 'v1',
});
const TEXT = Object.freeze({
  closed: '',
  unpaired: '请先完成配对。配对本身不会分享会话。',
  idle: '在电脑上选定并分享一条会话后，再来检查。',
  checking: '正在检查这次分享…',
  ready: '本次检查确认了电脑选定的会话。这里不能查看会话内容或发送消息。',
  expired: '本次检查结果已过期，可以再检查一次。',
  unavailable: '这次没能确认。请在电脑上看看会话是否仍在分享，再来检查。',
});

function matchesReceipt(body, now) {
  return body !== null && typeof body === 'object' &&
    Object.getPrototypeOf(body) === Object.prototype && Reflect.ownKeys(body).length === 3 &&
    ['state', 'thread_id', 'expires_at'].every((k) => Object.hasOwn(body, k)) &&
    body.state === 'scope_ready' && typeof body.thread_id === 'string' &&
    UUID.exec(body.thread_id)?.[0] === body.thread_id && Number.isSafeInteger(body.expires_at) &&
    body.expires_at * 1000 > now && body.expires_at <= Math.floor(now / 1000) + MAX_SCOPE_S;
}

// A future explicitly opted-in view can:
// - use pairing as its usual enrolled-only pairing controller;
// - invoke check({requested: true}) only from the check button's user event;
// - dispatch the returned command exactly once, completing it with the actual
//   response URL/status and parsed JSON, or null on loss;
// - invalidate on background/window change, close on logout/revoke; cancel its
//   own fetch on those events and render no cached success on resume;
// - re-render when validForMs elapses (a local UI timer, not another request).
export function createEnrolledConversationReadiness(
  config = {}, {wall = Date.now, monotonic = () => performance.now(), desktopDisplayClock = false} = {},
) {
  if (config === null || typeof config !== 'object' ||
      typeof wall !== 'function' || typeof monotonic !== 'function') return null;
  const pairing = createEnrolledPairingCompletion(config);
  if (pairing === null) return null;
  const url = config.trustedOrigin + BOOT;
  let pending = null;
  let receipt = null;
  let state = 'idle';
  let lastWall = -Infinity;
  let lastMono = -Infinity;

  function sample() {
    const w = wall(), m = monotonic();
    if (!Number.isSafeInteger(w) || w < 0 || !Number.isFinite(m) || m < 0) return null;
    if (w < lastWall || m < lastMono) return null; // no resurrection on clock rollback
    lastWall = w;
    lastMono = m;
    return {w, m};
  }

  function invalidate() {
    pending = receipt = null;
    state = 'idle';
  }

  function close() {
    invalidate();
    pairing.close();
  }

  function visible(at) {
    const pairView = pairing.view();
    if (!pairView.paired) {
      invalidate();
      return pairView.state === 'closed' ? 'closed' : 'unpaired';
    }
    if (pending && (!at || pending.wall <= at.w || pending.mono <= at.m)) {
      pending = null;
      state = 'unavailable';
    }
    if (receipt && (!at || receipt.wall <= at.w || receipt.mono <= at.m)) {
      receipt = null;
      state = 'expired';
    }
    return state;
  }

  function view() {
    const at = sample();
    const active = visible(at);
    const canCheck = ['idle', 'ready', 'expired', 'unavailable'].includes(active);
    return Object.freeze({
      state: active, message: TEXT[active], canCheck,
      checkLabel: canCheck ? '检查电脑分享' : null,
      validForMs: receipt ? Math.min(receipt.wall - at.w, receipt.mono - at.m) : 0,
    });
  }

  function check({requested = false} = {}) {
    if (requested !== true) return null;
    const at = sample();
    const active = visible(at);
    if (active === 'closed' || active === 'unpaired' || active === 'checking' || !at) return null;
    const ref = Object.freeze({});
    pending = {ref, wall: at.w + REQUEST_MS, mono: at.m + REQUEST_MS};
    receipt = null; // A new explicit check supersedes the old receipt.
    state = 'checking';
    return Object.freeze({
      ref, url, timeoutMs: REQUEST_MS,
      options: Object.freeze({
        method: 'POST', credentials: 'same-origin', mode: 'same-origin',
        cache: 'no-store', redirect: 'error', headers: HEADERS, body: '{}',
      }),
    });
  }

  function complete(ref, observed) {
    const at = sample();
    if (visible(at) !== 'checking' || pending === null || ref !== pending.ref) return;
    const sent = pending;
    pending = null;
    const body = observed?.url === url && observed.status === 200 ? observed.body : null;
    // Only the shipped metadata-only status opts in. Do not change the
    // separate text pilot's scope or turn authorization semantics.
    let now = at.w, wallStart = at.w, monoStart = at.m, uncertainty = 0;
    if (desktopDisplayClock === true) {
      const date = observed?.date;
      now = typeof date === 'string' && date.length === 29 ? Date.parse(date) : NaN;
      if (!Number.isFinite(now) || new Date(now).toUTCString() !== date) {
        state = 'unavailable';
        return;
      }
      // HTTP Date has whole-second precision. Start BOTH countdowns at the
      // gesture, not delivery: network time and suspension cannot extend it.
      wallStart = sent.wall - REQUEST_MS;
      monoStart = sent.mono - REQUEST_MS;
      uncertainty = 1000;
    }
    if (!matchesReceipt(body, now)) {
      state = 'unavailable';
      return;
    }
    // Validate the exact UUID's shape but retain only a local display deadline.
    // No ID enters view state, encoded links, a request body, or storage.
    const remaining = body.expires_at * 1000 - now - uncertainty;
    const until = {wall:wallStart + remaining, mono:monoStart + remaining};
    if (until.wall <= at.w || until.mono <= at.m) {
      state = 'expired';
      return;
    }
    receipt = until;
    state = 'ready';
  }

  return Object.freeze({pairing, view, check, complete, invalidate, close});
}
