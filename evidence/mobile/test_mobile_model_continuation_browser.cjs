'use strict';

/*
 * TEST ONLY. Real Chromium -> literal-loopback TLS -> actual unmounted model
 * continuation fixture. This drives an inert fixture page (not product UI).
 *
 * NODE_PATH=/path/to/playwright/node_modules CHROME=/path/to/verified/chromium \
 *   node evidence/mobile/test_mobile_model_continuation_browser.cjs
 *
 * No HTTP owner controls, no Playwright request interception, no globally
 * bypassed certificate checks, no remote hosts or real accounts. The local
 * Python child's JSONL pipe is private to this test; never print its contents.
 */
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { isAbsolute, resolve } = require('node:path');
const { statSync } = require('node:fs');
const { createInterface } = require('node:readline');

const PAGE = '/fixture/mobile-model';
const SUBMIT = PAGE + '/submit';
const REPLY = PAGE + '/reply';
const COOKIE = '__Host-dot-mobile';
const CSRF = 'X-Dot-Mobile-Csrf';
const WIDTHS = [320, 390, 430];
const PROMPT = '合成用户的同一会话续聊请求：请回一条测试答复。';
const EXPECTED = '一条合成的手机续聊答复。';
const PRIVATE_SENTINELS = ['不可见的合成隔离内容', '不可见的合成记忆', '合成隔离线程'];
const OBJECT_ID = /^[a-f0-9]{32}$/;
const TOKEN = /^[A-Za-z0-9_-]{43}$/;
const CONSENT = /^[a-f0-9]{64}$/;
const EXPECTED_PIN = /^[A-Za-z0-9+/]{43}=$/;
const TEST_REPLY = '[data-guarded-test-reply]';
const REPO = resolve(__dirname, '..', '..');
const FIXTURE = resolve(__dirname, 'test_mobile_model_continuation_tls.py');
const DEADLINE_MS = 12000;

class TestFailure extends Error {}

function check(condition, label) {
    if (!condition) throw new TestFailure(label);
}

function exact(value, keys) {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        && Object.keys(value).length === keys.length
        && keys.every(key => Object.hasOwn(value, key));
}

function canonicalOrigin(value) {
    if (typeof value !== 'string' || !/^https:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(value)) {
        return false;
    }
    const port = Number(value.slice(value.lastIndexOf(':') + 1));
    return port <= 65535 && port !== 443;
}

function readyShape(value) {
    check(exact(value, ['kind', 'origin', 'spki', 'thread_id', 'other_thread_id'])
        && value.kind === 'ready' && canonicalOrigin(value.origin)
        && typeof value.spki === 'string' && EXPECTED_PIN.test(value.spki)
        && typeof value.thread_id === 'string' && OBJECT_ID.test(value.thread_id)
        && typeof value.other_thread_id === 'string' && OBJECT_ID.test(value.other_thread_id)
        && value.thread_id !== value.other_thread_id, 'invalid private fixture ready event');
    return value;
}

function pairedShape(value, thread) {
    check(exact(value, ['kind', 'device']) && value.kind === 'paired'
        && exact(value.device, ['device_id', 'thread_id', 'consent_reference',
                               'session_secret', 'csrf_secret']), 'invalid private fixture pair event');
    const device = value.device;
    check(device.thread_id === thread && typeof device.device_id === 'string'
        && OBJECT_ID.test(device.device_id)
        && typeof device.consent_reference === 'string' && CONSENT.test(device.consent_reference)
        && [device.session_secret, device.csrf_secret].every(token =>
            typeof token === 'string' && TOKEN.test(token)), 'invalid local fixture credentials shape');
    return device;
}

function noDisclosure(response, state, value) {
    check(exact(response, ['status', 'body', 'noStore', 'noCors'])
        && response.noStore === true && response.noCors === true, state + ' returned cache or CORS policy mismatch');
    if (state === 'denied') {
        check(response.status === 403 && exact(response.body, ['status'])
            && response.body.status === 'denied', 'denial exposed information or unexpectedly succeeded');
    } else if (state === 'submit') {
        check(response.status === 200 && exact(response.body, ['state'])
            && response.body.state === 'complete', 'submit leaked reply/history or lacked completion');
    } else {
        check(state === 'reply' && response.status === 200 && exact(response.body, ['text'])
            && response.body.text === value, 'reply leaked extra material or was not the exact synthetic reply');
    }
}

function withTimeout(promise, label, ms = DEADLINE_MS) {
    let timer;
    return Promise.race([
        promise, new Promise((_, reject) => {
            timer = setTimeout(() => reject(new TestFailure(label)), ms);
        }),
    ]).finally(() => clearTimeout(timer));
}

class NativeFixture {
    constructor() {
        this.child = spawn(process.env.PYTHON || 'python3',
            ['-B', FIXTURE, '--pipe-fixture'], {
                cwd: REPO, env: { ...process.env, PYTHONPATH: REPO, PYTHONUNBUFFERED: '1' },
                stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
            });
        this.exited = new Promise(resolveExit => {
            this.child.once('close', (code, signal) => resolveExit({code, signal}));
            this.child.once('error', () => resolveExit({code: null, signal: null}));
        });
        // Drain but never log data from a process with synthetic credentials.
        this.child.stderr.resume();
        this.child.stdin.on('error', () => {});
        this.reader = createInterface({input: this.child.stdout, crlfDelay: Infinity});
        this.lines = this.reader[Symbol.asyncIterator]();
        this.closed = false;
    }

    async event(kind) {
        const item = await withTimeout(this.lines.next(), 'private fixture event timeout');
        check(!item.done && item.value.length < 4096, 'private fixture closed or sent an invalid event');
        let msg;
        try { msg = JSON.parse(item.value); }
        catch { throw new TestFailure('private fixture did not emit JSON'); }
        check(msg !== null && typeof msg === 'object' && msg.kind === kind,
              'unexpected private fixture event kind');
        return msg;
    }

    async command(action, kind) {
        check(!this.closed && this.child.stdin.writable, 'private fixture pipe unavailable');
        this.child.stdin.write(JSON.stringify(action) + '\n');
        return this.event(kind);
    }

    async pair(thread) {
        return pairedShape(await this.command({
            action: 'pair', thread_id: thread, grant_model: true,
        }, 'paired'), thread);
    }

    async close() {
        if (this.closed) return;
        let gracefully = false;
        try {
            if (this.child.exitCode === null && this.child.signalCode === null) {
                const event = await this.command({action: 'stop'}, 'stopped');
                gracefully = exact(event, ['kind']);
            }
        } finally {
            this.closed = true;
            this.child.stdin.end();
            this.reader.close();
            try {
                const status = await withTimeout(this.exited, 'fixture failed to exit', 3000);
                check(gracefully && status.code === 0, 'fixture shutdown or cleanup failed');
            } catch (error) {
                this.child.kill();
                await withTimeout(this.exited, 'fixture could not be reaped', 3000).catch(() => {});
                throw error;
            }
        }
    }
}

function packet(device, operation, overrides = {}) {
    return {
        thread_id: device.thread_id, operation_id: operation, prompt: PROMPT,
        consent_reference: device.consent_reference, ...overrides,
    };
}

async function attachPage(browser, ready, device, width, seen, approvedOrigins) {
    const context = await browser.newContext({
        viewport: {width, height: 820}, hasTouch: true, isMobile: true,
        serviceWorkers: 'block',
    });
    context.on('request', request => {
        try {
            const url = new URL(request.url());
            seen.push(approvedOrigins.has(url.origin) && !url.search && !url.hash
                && [PAGE, SUBMIT, REPLY, '/favicon.ico'].includes(url.pathname));
        } catch {
            seen.push(false);
        }
    });
    // Native-only fixture credentials, installed as an HttpOnly synthetic
    // cookie. The actual transport sees a browser cookie and exact Origin;
    // this intentionally does not rehearse production pairing or CSRF delivery.
    await context.addCookies([{
        name: COOKIE, value: device.session_secret, url: ready.origin + '/',
        secure: true, httpOnly: true, sameSite: 'Strict',
    }]);
    const page = await context.newPage();
    page.setDefaultTimeout(4500);
    await navigate(page, ready);
    return {context, page, width};
}

async function navigate(page, ready) {
    const got = await page.goto(ready.origin + PAGE, {waitUntil: 'domcontentloaded'});
    check(got && got.status() === 200, 'inert HTTPS fixture document was unavailable');
    check(await page.evaluate(async () =>
        isSecureContext && document.cookie === '' && localStorage.length === 0
        && sessionStorage.length === 0 && (!globalThis.caches || (await caches.keys()).length === 0)),
    'secure, storage-free test browser expected');
    check(await page.locator(TEST_REPLY).count() === 0,
          'navigated document unexpectedly persisted the response');
}

async function resizeTestSurface(page, width) {
    // Keep this evidence surface clearly separate from product UI. On the
    // inert document, use a minimal responsive output node for visibility QA.
    const shape = await page.evaluate(() => {
        let viewport = document.querySelector('meta[name=viewport]');
        if (!viewport) {
            viewport = document.createElement('meta');
            viewport.name = 'viewport';
            viewport.content = 'width=device-width, initial-scale=1';
            document.head.append(viewport);
        }
        let pane = document.querySelector('[data-guarded-test-reply]');
        if (!pane) {
            pane = document.createElement('pre');
            pane.setAttribute('data-guarded-test-reply', '');
            pane.style.whiteSpace = 'pre-wrap';
            pane.style.overflowWrap = 'anywhere';
            pane.hidden = true;
            document.body.append(pane);
        }
        return [screen.width, innerWidth, document.documentElement.scrollWidth];
    });
    check(shape[0] === width && shape[1] === width && shape[2] <= width,
          'fixture viewport does not match the requested phone width');
}

async function send(client, endpoint, device, payload, {render = false, csrf = device.csrf_secret} = {}) {
    return client.page.evaluate(async ({endpoint, payload, csrf, csrfHeader, render}) => {
        const panel = document.querySelector('[data-guarded-test-reply]');
        if (render) {
            panel.hidden = true;
            panel.replaceChildren();
        }
        const answer = await fetch(endpoint, {
            method: 'POST', mode: 'same-origin', credentials: 'same-origin',
            redirect: 'error', cache: 'no-store', headers: {
                'Content-Type': 'application/json', [csrfHeader]: csrf,
            }, body: JSON.stringify(payload),
        });
        const body = await answer.json();
        if (render && answer.status === 200 && body && typeof body.text === 'string'
            && Object.keys(body).length === 1 && body.text.length <= 16000) {
            // Deliberately inert text, not HTML.
            panel.textContent = body.text;
            panel.hidden = false;
        }
        return {
            status: answer.status, body, noStore: answer.headers.get('cache-control') === 'no-store',
            noCors: !answer.headers.has('access-control-allow-origin'),
        };
    }, {endpoint, payload, csrf, csrfHeader: CSRF, render});
}

async function viewOnly(client, expected, forbidden) {
    const output = client.page.locator(TEST_REPLY);
    const actual = await output.textContent();
    check((await output.isVisible()) === Boolean(expected) && actual === (expected || ''),
          'visible mobile reply did not match guarded wire state');
    check(await output.count() === 1, 'more than one rendered response node');
    const ui = await client.page.locator('body').innerText();
    check(forbidden.every(piece => typeof piece === 'string' && !ui.includes(piece)),
          'fixture UI unexpectedly contained a private token or source prompt');
    check(await client.page.evaluate(() =>
        document.cookie === '' && localStorage.length === 0 && sessionStorage.length === 0
        && document.documentElement.scrollWidth <= innerWidth), 'reply overflow or persisted private browser state');
}

function secretsOf(...devices) {
    return devices.flatMap(device => [
        device.device_id, device.consent_reference, device.session_secret, device.csrf_secret,
    ]);
}

async function scenario() {
    const chromiumPath = process.env.CHROME;
    check(typeof chromiumPath === 'string' && isAbsolute(chromiumPath)
        && statSync(chromiumPath).isFile(), 'CHROME must point to the verified local Chromium executable');
    const fixture = new NativeFixture();
    let browser;
    let primaryFailure;
    try {
        const start = readyShape(await fixture.event('ready'));
        const {chromium} = require('playwright');
        browser = await chromium.launch({
            executablePath: chromiumPath, headless: true, timeout: DEADLINE_MS,
            args: ['--disable-background-networking', '--disable-quic',
                '--ignore-certificate-errors-spki-list=' + start.spki],
        });
        const a = await fixture.pair(start.thread_id);
        const b = await fixture.pair(start.thread_id);
        check(a.device_id !== b.device_id && a.session_secret !== b.session_secret,
            'independent same-thread synthetic devices expected');
        const leaked = [PROMPT, ...PRIVATE_SENTINELS, ...secretsOf(a, b)];
        const op = randomUUID();
        const pathsAllowed = new Set([start.origin]);
        const requests = [];
        const entries = [];
        for (const width of WIDTHS) {
            const client = await attachPage(browser, start, a, width, requests, pathsAllowed);
            entries.push(client);
            await resizeTestSurface(client.page, width);
            // The exact unchanged UUID is intentionally retransmitted at 390
            // and 430; this must never start another operation or duplicate a reply.
            noDisclosure(await send(client, SUBMIT, a, packet(a, op)), 'submit');
            noDisclosure(await send(client, REPLY, a, packet(a, op), {render: true}), 'reply', EXPECTED);
            await viewOnly(client, EXPECTED, leaked);
        }

        const primary = entries[0];
        noDisclosure(await send(primary, SUBMIT, a, packet(a, op, {prompt: PROMPT + ' 改写'})), 'denied');
        noDisclosure(await send(primary, REPLY, a, packet(a, op, {prompt: PROMPT + ' 改写'}), {render: true}), 'denied');
        await viewOnly(primary, null, leaked);
        noDisclosure(await send(primary, REPLY, a, packet(a, op, {title: '未获允许的额外标题'}),
            {render: true}), 'denied');
        noDisclosure(await send(primary, REPLY, a,
            packet(a, op, {thread_id: start.other_thread_id}), {render: true}), 'denied');
        noDisclosure(await send(primary, REPLY, a, packet(a, op), {render: true, csrf: b.csrf_secret}), 'denied');

        const other = await attachPage(browser, start, b, 390, requests, pathsAllowed);
        await resizeTestSurface(other.page, 390);
        noDisclosure(await send(other, REPLY, b, packet(b, op), {render: true}), 'denied');
        noDisclosure(await send(other, REPLY, b,
            packet(b, op, {consent_reference: a.consent_reference}), {render: true}), 'denied');
        await viewOnly(other, null, leaked);
        // Confirm the denied requests did not disturb the original authority.
        noDisclosure(await send(primary, REPLY, a, packet(a, op), {render: true}), 'reply', EXPECTED);
        await viewOnly(primary, EXPECTED, leaked);

        const beforeRevoke = await fixture.command({
            action: 'audit', thread_id: start.thread_id,
        }, 'audit');
        check(exact(beforeRevoke, ['kind', 'provider_calls', 'reply_rows'])
            && beforeRevoke.provider_calls === 1 && beforeRevoke.reply_rows === 1,
            'same-operation replays did not leave exactly one provider invocation and reply');

        const revoked = await fixture.command({
            action: 'revoke', device_id: a.device_id, thread_id: a.thread_id,
        }, 'revoked');
        check(exact(revoked, ['kind', 'ok']) && revoked.ok === true, 'native revocation did not succeed');
        for (const client of entries) {
            noDisclosure(await send(client, REPLY, a, packet(a, op), {render: true}), 'denied');
            await viewOnly(client, null, leaked);
        }
        await navigate(primary.page, start);
        await resizeTestSurface(primary.page, primary.width);
        noDisclosure(await send(primary, REPLY, a, packet(a, op), {render: true}), 'denied');
        await viewOnly(primary, null, leaked);

        // Independent thread/turn: its grant is live before restart, so a
        // later denial cannot be explained by the explicit revoke above.
        const acrossRestart = await fixture.pair(start.other_thread_id);
        const restartOp = randomUUID();
        const restartClient = await attachPage(browser, start, acrossRestart, 390, requests, pathsAllowed);
        await resizeTestSurface(restartClient.page, restartClient.width);
        noDisclosure(await send(restartClient, SUBMIT, acrossRestart, packet(acrossRestart, restartOp)), 'submit');
        noDisclosure(await send(restartClient, REPLY, acrossRestart, packet(acrossRestart, restartOp),
            {render: true}), 'reply', EXPECTED);
        await viewOnly(restartClient, EXPECTED, [PROMPT, ...PRIVATE_SENTINELS, ...secretsOf(acrossRestart)]);

        const restarted = readyShape(await fixture.command({action: 'restart'}, 'ready'));
        check(restarted.spki === start.spki && restarted.thread_id === start.thread_id
            && restarted.other_thread_id === start.other_thread_id && restarted.origin !== start.origin,
            'restart did not reopen the same disposable workspace on a new route identity');
        pathsAllowed.add(restarted.origin);
        // Leave the old cookie untouched; only the fixture process restarted.
        await navigate(restartClient.page, restarted);
        await resizeTestSurface(restartClient.page, restartClient.width);
        noDisclosure(await send(restartClient, REPLY, acrossRestart, packet(acrossRestart, restartOp),
            {render: true}), 'denied');
        await viewOnly(restartClient, null, [PROMPT, ...PRIVATE_SENTINELS, ...secretsOf(acrossRestart)]);
        // Re-pairing to the same thread still must not recover the old reply.
        const fresh = await fixture.pair(restarted.other_thread_id);
        check(fresh.session_secret !== acrossRestart.session_secret,
              'fresh same-thread session unexpectedly reused a prior token');
        const freshClient = await attachPage(browser, restarted, fresh, 430, requests, pathsAllowed);
        await resizeTestSurface(freshClient.page, freshClient.width);
        noDisclosure(await send(freshClient, REPLY, fresh, packet(fresh, restartOp), {render: true}), 'denied');
        await viewOnly(freshClient, null, [PROMPT, ...PRIVATE_SENTINELS, ...secretsOf(acrossRestart, fresh)]);
        const afterRestart = await fixture.command({
            action: 'audit', thread_id: restarted.other_thread_id,
        }, 'audit');
        check(exact(afterRestart, ['kind', 'provider_calls', 'reply_rows'])
            && afterRestart.provider_calls === 0 && afterRestart.reply_rows === 1,
            'restart replayed or dropped the completed desktop reply');
        check(requests.length >= 20 && requests.every(Boolean),
              'browser attempted an unexpected, external, or secret-bearing navigation');
    } catch (error) {
        primaryFailure = error;
        throw error;
    } finally {
        try {
            try { if (browser) await browser.close(); }
            finally { await fixture.close(); }
        } catch (cleanupFailure) {
            if (!primaryFailure) throw cleanupFailure;
        }
    }
}

function logicSelfTest() {
    check(canonicalOrigin('https://127.0.0.1:51235')
        && !canonicalOrigin('https://localhost:51235')
        && !canonicalOrigin('https://127.0.0.1:65536')
        && !canonicalOrigin('https://127.0.0.1:51235/?x=bad'), 'loopback input classification');
    noDisclosure({status: 403, body: {status: 'denied'}, noStore: true, noCors: true}, 'denied');
    noDisclosure({status: 200, body: {state: 'complete'}, noStore: true, noCors: true}, 'submit');
    noDisclosure({status: 200, body: {text: EXPECTED}, noStore: true, noCors: true}, 'reply', EXPECTED);
    let rejectedLeak = false;
    try {
        noDisclosure({status: 200, body: {text: EXPECTED, history: ['private']}, noStore: true, noCors: true},
            'reply', EXPECTED);
    } catch (error) { rejectedLeak = error instanceof TestFailure; }
    check(rejectedLeak, 'test parser accepted raw history');
}

if (process.argv.includes('--logic-self-test')) {
    logicSelfTest();
    console.log('Mobile model browser fixture: local validation helpers passed (no browser or TLS run).');
} else {
    scenario().then(() => {
        console.log('Chromium loopback mobile continuation: passed at 320 / 390 / 430 px.');
    }, failure => {
        // A Playwright/stdio exception may name private input. Only our fixed
        // failure labels are allowed to leave this test.
        const label = failure instanceof TestFailure ? failure.message : 'browser or fixture execution failed';
        console.error('Mobile model browser fixture: ' + label);
        process.exitCode = 1;
    });
}
