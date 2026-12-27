// Optional, enrolled-only pairing controller. No DOM, fetch, browser storage,
// timers or default imports. A trusted adapter constructs this for its exact
// reviewed HTTPS origin and dispatches each returned command at most once.
// Supply the actual response URL/status and parsed JSON (or null on loss).
// Fresh verified handset/TLS, SQL commit and current final release fence belong
// to the listener. Client state is never an authorization.

const CLAIM = '/api/mobile/pair/claim';
const REDEEM = '/api/mobile/pair/redeem';
const CONFIRM = '/api/mobile/pair/confirm';
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
const ATTEMPT = /^[a-f0-9]{32}$/;
const CODE = /^[0-9]{6}$/;
const HEADER = Object.freeze({'Content-Type': 'application/json'});

const matches = (pattern, value) => typeof value === 'string' && pattern.exec(value)?.[0] === value;
const shape = (body, keys) => body !== null && typeof body === 'object' &&
  Object.getPrototypeOf(body) === Object.prototype &&
  Reflect.ownKeys(body).length === keys.length && keys.every((key) => Object.hasOwn(body, key));

function exactOrigin(value) {
  if (typeof value !== 'string' || !value.startsWith('https://')) return false;
  try {
    const url = new URL(value);
    return url.origin === value && Number(url.port) > 0 && /^[a-z0-9.-]+\.[a-z][a-z0-9-]*$/.test(url.hostname);
  } catch {
    return false;
  }
}

export function createEnrolledPairingCompletion({
  enabled = false,
  confirmed = false,
  secure = false,
  trustedOrigin,
  observedOrigin,
} = {}) {
  if (enabled !== true || confirmed !== true || secure !== true ||
      trustedOrigin !== observedOrigin || !exactOrigin(trustedOrigin)) return null;

  let state = 'invite';
  let pending = null;
  let claim = null;
  let code = null;
  let attempt = null;
  let notice = '';

  function view() {
    return Object.freeze({
      state, notice,
      code: state === 'compare' ? code : null,
      canClaim: state === 'invite',
      canRedeem: state === 'compare',
      canConfirmAgain: state === 'uncertain' && attempt !== null,
      paired: state === 'paired',
    });
  }

  function issue(path, fields) {
    const ref = Object.freeze({});
    const url = trustedOrigin + path;
    // The pending slot only retains the opaque receipt, not credentials.
    pending = {ref, path, url};
    notice = '';
    return Object.freeze({
      ref, url, timeoutMs: 6_000,
      options: Object.freeze({
        method: 'POST', credentials: 'same-origin', mode: 'same-origin',
        cache: 'no-store', redirect: 'error', headers: HEADER, body: JSON.stringify(fields),
      }),
    });
  }

  function begin(invite) {
    if (state !== 'invite' || !matches(TOKEN, invite)) return null;
    state = 'claiming';
    return issue(CLAIM, {invite});
  }

  function redeem() {
    if (state !== 'compare') return null;
    const fields = {claim};
    claim = code = null;
    state = 'redeeming';
    return issue(REDEEM, fields);
  }

  // Manual "继续确认这次配对", not a read-only status probe. On an exact
  // prepared row the listener may still perform the one durable activation.
  function confirmAgain() {
    if (state !== 'uncertain' || attempt === null) return null;
    state = 'confirming';
    return issue(CONFIRM, {attempt});
  }

  function complete(ref, observed) {
    if (pending === null || ref !== pending.ref) return null;
    const {path, url} = pending;
    pending = null;
    // A late callback from a retired view is ignored even if it claims to be
    // paired. Non-200 or absent/foreign receipts prove nothing about SQL.
    const body = observed?.url === url && observed.status === 200 ? observed.body : null;
    if (path === CLAIM) {
      if (shape(body, ['claim', 'code', 'attempt']) && matches(TOKEN, body.claim) &&
          matches(CODE, body.code) && matches(ATTEMPT, body.attempt)) {
        claim = body.claim;
        code = body.code;
        attempt = body.attempt;
        state = 'compare';
      } else {
        state = 'invite';
        notice = 'invite_unconfirmed';
      }
    } else if (path === REDEEM) {
      // Only the exact observed provisional receipt permits silent follow-
      // through. A missing receipt may have reached disk: never replay REDEEM
      // and never auto-activate an unknown candidate.
      if (shape(body, ['state', 'attempt']) && body.state === 'provisional' && body.attempt === attempt) {
        state = 'confirming';
        return issue(CONFIRM, {attempt});
      }
      state = 'uncertain';
      notice = 'redeem_unconfirmed';
    } else if (path === CONFIRM) {
      if (shape(body, ['state', 'attempt']) && body.state === 'paired' && body.attempt === attempt) {
        state = 'paired';
        attempt = null;
      } else {
        state = 'uncertain';
        notice = 'confirm_unconfirmed';
      }
    }
    return null;
  }

  function clear(next) {
    pending = claim = code = attempt = null;
    state = next;
    notice = '';
  }

  // Use close on pagehide/back, revoke/scope change, or abandonment; mounting
  // a new page makes a new controller. A compare/uncertain screen may also
  // discard its attempt explicitly, without clearing cookies or auto-retry.
  function close() { clear('closed'); }
  function discard() {
    if (state === 'compare' || state === 'uncertain') clear('invite');
  }

  return Object.freeze({view, begin, redeem, confirmAgain, complete, discard, close});
}

export const PAIRING_LABELS = Object.freeze({
    invite: '请先在电脑上生成新的邀请。',
    claiming: '正在核对这次邀请…',
    compare: '配对码已生成，还没有完成配对。',
    redeeming: '手机正在提交这次确认…',
    confirming: '手机正在确认结果，还没有完成配对。',
    uncertain: '还不能确认结果。可继续确认这次配对。如果电脑已核对旧配对并给了新邀请，也可以使用新邀请。',
    paired: '手机已收到这次配对的确认。',
    closed: '本页已结束，不会恢复或重发先前的请求。',
  });
