# Manual native staging: isolated acceptance and next gates

`run_staged_operator_acceptance.py` is only for disposable local synthetic QA.
It drives the stock phone pairing screens in cached Chromium (mobile viewport),
then uses the product's actual same-origin browser HTTPS API for an operation
whose exact ID and text were independently selected by the local test operator.
No browser SEND interception, forged proof, private runtime method override,
owner callback set masquerading as a permission, or transferred native object.

The real coordinator and desktop Backend run in one isolated product process.
The desktop uses the genuine one-use opaque coordinator stage, actual installed
source runtime review, actual pinned outbound mTLS, and real SQLite/desktop API.
The actual native per-operation review function is exercised once for each
independent ledger with a synthetic terminal, including display of exact scope
and full prompt, blank cancellation, and the literal `APPROVE`. A separate
loopback synthetic provider counts executions; it is not model-quality proof.

A passing run checks all of the following:

- A successfully paired browser still has no right to send while the desktop
  scope is only staged, before native approval; no DB rows or model calls.
- A pending operation cannot dispatch. Cancelling it in both local ledgers
  still denies the request and leaves both conversations and the model alone.
- Confirming both rights on a fresh exact operation does not extend to a changed
  prompt or operation ID. Exactly the independently chosen request runs.
- One pending replay and one post-acknowledgment replay are accepted only
  idempotently. There is one current-only model request and one durable attempt.
  The original reply and its acknowledgment cross the real HTTPS routes; the
  selected desktop conversation matches and the other conversation is untouched.
- Exact pair retirement denies old browser bootstrap and old reply access;
  closing the product process does not change the already stored exact turn.

## The remaining separate-process and stock-composer gates

No executable in this test has verified an independently deployed coordinator
and desktop *native activation*. The stage token is an in-process object. A
trusted operator control protocol must establish the authenticated intended
six-label scope before the desktop's own generation exists, relay an exact
single-use post-review activation and acknowledgment under bounded time,
then stop both ends on revoke/closed control or lost acknowledgment. Check
wrong scope/credentials, expiry, cancellation while waiting, duplicate or
first-poll guessing, loss in each direction, and re-opened desktop process.
Use an actual supported operator entry point; do not reconstruct the private
route or transfer Python object/pickle identities simply to make a test pass.

The stock composer still generates its own operation ID at first SEND. This
pilot has no application inbox in which such an untrusted proposal can become
visible for independent human review. For that acceptance, normal stock SEND
must stage an untrusted proposal without committing to a desktop conversation
or promising delivery. Both operator roles must be able to inspect and refuse
that exact current proposal; only a deliberate exact grant may admit and read
it. Disconnects, changed draft, stale prompt, repeated submission, placement of
text in browser history/storage, wrong pairing and release after revoke remain
independent negative controls. Do not use the relay's access to browser cookies
or a Playwright request hook as the missing trust decision.

Synthetic fixture success is not real phone/Windows testing, enrollment on a
production network, real-model assessment, or license/release clearance.
