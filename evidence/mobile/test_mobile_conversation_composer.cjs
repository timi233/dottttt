'use strict';

/* Component QA on a synthetic local page, not model or transport acceptance.
 * Run: node evidence/mobile/test_mobile_conversation_composer.cjs --state-only
 * Then with NODE_PATH and verified CHROME, omit --state-only for actual Chromium.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {resolve} = require('node:path');

const root = resolve(__dirname, '../..');
const location = 'https://mobile-composer-fixture.invalid/';
const INPUT = '再接着上一条：请告诉我下一步。';
const ANSWER = '可见的是一条合成回复。<img src="https://must-not-load.invalid/">';
const ID = '71e5dfd0-b026-4d39-9b21-b4b6be4963ed';

function defer() {
  let resolveValue;
  const promise = new Promise(resolve => { resolveValue = resolve; });
  return { promise, resolve: resolveValue };
}

function fixture(create, options = {}) {
  const calls = [];
  const consent = Object.freeze({fixtureMarker: 'opaque-test-consent'});
  let live = true, notify = null;
  const revoke = () => { live = false; notify?.(); };
  const controller = create({newId: () => ID});
  const transport = {
    isPaired: cap => live && cap === consent,
    subscribeRevocation(cap, callback) {
      assert.equal(cap, consent);
      notify = callback;
      return () => { notify = null; };
    },
    async submit(request) {
      calls.push(['submit', request]);
      return options.submit ? options.submit(request) : {state: 'complete'};
    },
    async readReply(request) {
      calls.push(['read', request]);
      return options.read ? options.read(request) : {text: ANSWER};
    },
  };
  const link = {enabled: true, capability: consent, transport};
  return {calls, transport, consent, controller, link, revoke, lose() { live = false; }};
}

async function stateCases({createMobileComposerState: create, SEND_NOT_STARTED}) {
  {
    const f = fixture(create);
    assert.equal(f.controller.connect(null), false);
    assert.equal(f.controller.connect({...f.link, enabled: 1}), false);
    assert.equal(f.controller.connect({...f.link, capability: {}}), false);
    assert.equal(f.controller.getView().phase, 'locked');
    assert.equal(f.controller.writeDraft(INPUT), false);
    assert.equal(await f.controller.send(), false);
    assert.equal(f.calls.length, 0);
  }
  {
    const unit = defer();
    const f = fixture(create, { submit: () => unit.promise });
    assert.equal(f.controller.connect(f.link), true);
    assert.equal(f.controller.writeDraft(INPUT), true);
    const current = f.controller.send();
    assert.equal(f.controller.getView().phase, 'sending');
    assert.equal(await f.controller.send(), false);
    unit.resolve({state: 'complete'});
    assert.equal(await current, true);
    assert.deepEqual(f.calls.map(([action, r]) => [action, r.operationId, r.text]),
      [['submit', ID, INPUT], ['read', ID, INPUT]]);
    assert.equal(f.calls[0][1].capability, f.consent);
    assert.equal(Object.isFrozen(f.calls[0][1]), true);
    assert.equal(f.controller.getView().reply, ANSWER);
    assert.equal(f.controller.getView().previousReply, '');
    assert.equal(f.controller.newMessage(), true);
    assert.equal(f.controller.getView().reply, '');
    assert.equal(f.controller.getView().question, '');
    assert.equal(f.controller.getView().previousReply, ANSWER);
    f.controller.writeDraft('新的合成问题');
    f.controller.clearPreviousReply();
    assert.equal(f.controller.getView().previousReply, '');
    assert.equal(f.controller.getView().draft, '新的合成问题');
    assert.equal(f.calls.length, 2);
  }
  {
    const f = fixture(create, {submit: () => ({state:'running'})});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    assert.equal(await f.controller.send(), false);
    assert.equal(f.controller.getView().phase, 'waiting');
    assert.deepEqual(f.calls.map(c => c[0]), ['submit']);
    await new Promise(resolve => setTimeout(resolve, 4));
    assert.equal(f.calls.length, 1);
    assert.equal(await f.controller.retry(), false);
    assert.equal(await f.controller.checkReply(), true);
    assert.deepEqual(f.calls.map(c => c[0]), ['submit','read']);
  }
  {
    let first = true;
    const f = fixture(create, {submit() {
      if (first) { first = false; throw new Error('private-stdio-transport-detail'); }
      return {state: 'complete'};
    }});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    assert.equal(await f.controller.send(), false);
    assert.equal(f.controller.getView().phase, 'uncertain');
    assert.equal(JSON.stringify(f.controller.getView()).includes('private-stdio-transport-detail'), false);
    assert.equal(f.calls.length, 1);
    assert.equal(await f.controller.retry(), true);
    assert.equal(f.calls[0][1].operationId, f.calls[1][1].operationId);
    assert.equal(f.calls[0][1].text, f.calls[1][1].text);
  }
  {
    const pending = defer(), f = fixture(create, {read: () => pending.promise});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    const sent = f.controller.send();
    await Promise.resolve();
    assert.equal(f.controller.getView().phase, 'checking');
    f.revoke();
    assert.equal(f.calls.at(-1)[1].signal.aborted, true);
    for (const field of ['question','reply','draft']) assert.equal(f.controller.getView()[field], '');
    assert.equal(f.controller.getView().phase, 'revoked');
    const other = fixture(create);
    assert.equal(f.controller.connect(other.link), true); // replacement in the running component
    f.controller.writeDraft('A genuine new draft stays');
    pending.resolve({text: ANSWER});
    assert.equal(await sent, false);
    assert.equal(f.controller.getView().reply, '');
    assert.equal(f.controller.getView().draft, 'A genuine new draft stays');
  }
  {
    const pending = defer(), f = fixture(create, {submit: () => pending.promise});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    const sent = f.controller.send();
    f.lose(); // no notification yet; fresh proof is still checked before returning any data
    pending.resolve({state:'complete'});
    assert.equal(await sent, false);
    assert.equal(f.calls.length, 1);
    assert.equal(f.controller.getView().phase, 'revoked');
    assert.equal(f.controller.getView().question, '');
  }
  {
    const f = fixture(create);
    f.controller.connect(f.link);
    for (const replacement of ['🐸'.repeat(8001), '日'.repeat(8001), 'a\0b', '\udc00']) {
      assert.equal(f.controller.writeDraft(INPUT), true);
      assert.equal(f.controller.writeDraft(replacement), false);
      assert.equal(f.controller.getView().draftIssue, replacement.length > 8000 ? 'length' : 'invalid');
      assert.equal(f.controller.getView().draft, '');
      assert.equal(f.controller.getView().canSend, false);
      assert.equal(f.controller.offerRecovery(ID), false);
      assert.equal(await f.controller.send(), false);
      assert.equal(f.calls.length, 0);
    }
    f.revoke();
    assert.equal(f.controller.getView().draftIssue, null);
    assert.equal(f.controller.getView().draft, '');
  }
  {
    for (const reply of [
      {text: ANSWER, title:'must not paint'}, {text: '日'.repeat(16000)}, {text:'\ud800'},
      {get text() {throw new Error('do not execute getters');}}, {text:'\u0000'},
    ]) {
      const f = fixture(create, {read: () => reply});
      f.controller.connect(f.link);
      assert.equal(f.controller.writeDraft('\udc00'), false);
      assert.equal(f.controller.writeDraft('x'.repeat(8001)), false);
      f.controller.writeDraft(INPUT);
      assert.equal(await f.controller.send(), false);
      assert.equal(f.controller.getView().reply, '');
    }
  }
  {
    const f = fixture(create, {read: () => ({status:'denied'})});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    await f.controller.send();
    assert.equal(f.controller.getView().phase, 'revoked');
    assert.equal(f.controller.getView().question, '');
    f.controller.destroy();
    assert.equal(f.controller.connect(f.link), false);
    assert.equal(f.controller.writeDraft(INPUT), false);
  }
  {
    const f = fixture(create);
    let removed = 0;
    const transport = {...f.transport, subscribeRevocation(_, callback) {
      callback(); // consent lost during listener attachment
      return () => { ++removed; };
    }};
    assert.equal(f.controller.connect({ ...f.link, transport }), false);
    assert.equal(removed, 1);
    assert.equal(f.calls.length, 0);
    assert.equal(f.controller.getView().phase, 'revoked');
  }
  {
    for (const name of ['offline', 'model_unavailable', 'expired']) {
      const f = fixture(create, {submit: () => ({status:name})});
      f.controller.connect(f.link);
      f.controller.writeDraft(INPUT);
      assert.equal(await f.controller.send(), false);
      assert.equal(f.controller.getView().phase, name==='expired' ? 'revoked' : name);
      assert.equal(f.controller.getView().question, name==='expired' ? '' : INPUT);
      assert.equal(f.calls.length,1);
    }
  }
  {
    assert.equal(typeof SEND_NOT_STARTED, 'symbol');
    const f = fixture(create, {submit: () => SEND_NOT_STARTED});
    f.controller.connect(f.link);
    f.controller.writeDraft(INPUT);
    assert.equal(await f.controller.send(), false);
    assert.equal(f.controller.getView().phase, 'unsent');
    assert.equal(f.controller.getView().draft, INPUT);
    assert.equal(f.controller.getView().question, '');
    assert.equal(await f.controller.retry(), false);
    assert.equal(await f.controller.checkReply(), false);
    assert.equal(f.calls.length, 1);
    assert.equal(f.controller.writeDraft('仅本页可见的修改'), true);
    assert.equal(f.controller.getView().canSend, true);
    f.revoke();
    assert.equal(f.controller.getView().draft, '');
    assert.equal(f.controller.getView().phase, 'revoked');
  }
  {
    // An untrusted payload, a read, or any retry may not turn an existing
    // operation back into an editable draft with a new operation ID.
    for (const options of [
      {submit: () => ({status:'not_started'})},
      {read: () => SEND_NOT_STARTED},
    ]) {
      const f = fixture(create, options);
      f.controller.connect(f.link);
      f.controller.writeDraft(INPUT);
      assert.equal(await f.controller.send(), false);
      const id = f.calls[0][1].operationId;
      f.transport.submit = async request => {
        assert.equal(request.operationId, id);
        return SEND_NOT_STARTED;
      };
      assert.equal(await f.controller.retry(), false);
      assert.equal(f.controller.getView().draft, '');
      assert.equal(f.controller.getView().question, INPUT);
      assert.equal(f.controller.getView().phase, options.read ? 'read_interrupted' : 'uncertain');
      assert.equal(f.controller.writeDraft('不应打开编辑器'), false);
    }
  }
  {
    for (const state of ['complete', 'pending', 'running']) {
      const f = fixture(create, {submit: () => ({state}), read() { throw Error('synthetic interruption'); }});
      f.controller.connect(f.link);
      f.controller.writeDraft(INPUT);
      assert.equal(await f.controller.send(), false);
      if (state !== 'complete') assert.equal(await f.controller.checkReply(), false);
      assert.equal(f.controller.getView().phase, 'read_interrupted');
      assert.equal(await f.controller.retry(), false);
      assert.equal(f.controller.writeDraft('不能重发'), false);
      f.transport.readReply = async () => ({status:'offline'});
      assert.equal(await f.controller.checkReply(), false);
      assert.equal(f.controller.getView().phase, 'read_interrupted');
      assert.equal(await f.controller.retry(), false);
      assert.deepEqual(f.calls.map(c => c[0]), ['submit','read']);
      f.transport.readReply = async request => {
        assert.equal(request.operationId, ID);
        assert.equal(request.text, INPUT);
        return {text: ANSWER};
      };
      assert.equal(await f.controller.checkReply(), true);
      assert.equal(f.controller.getView().reply, ANSWER);
      assert.equal(f.controller.newMessage(), true);
      assert.equal(f.controller.getView().phase, 'ready');
      assert.equal(f.controller.getView().previousReply, ANSWER);
      f.revoke();
      assert.equal(f.controller.getView().previousReply, '');
      assert.equal(f.controller.getView().phase, 'revoked');
    }
  }
  console.log('Mobile composer: 14 state/lifecycle cases passed.');
}

async function browserCases(source, css) {
  const chrome = process.env.CHROME;
  if (!chrome) throw new Error('CHROME must name the verified local Chromium executable');
  const {chromium} = require('playwright');
  const browser = await chromium.launch({executablePath:chrome, headless:true});
  const src = 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
  try {
    for (const width of [320,390,430,1280]) {
      const context = await browser.newContext({viewport:{width,height:860},isMobile:width<720,
        hasTouch:width<720,serviceWorkers:'block'});
      const attempted = [];
      try {
        await context.route('**/*', async route => {
          attempted.push(route.request().url());
          if (route.request().url() !== location) return route.abort();
          return route.fulfill({status:200,contentType:'text/html; charset=utf-8',
            body:'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><main id="mount"></main></html>'});
        });
        const page = await context.newPage();
        page.setDefaultTimeout(4000);
        let errors = 0;
        page.on('pageerror', () => { errors += 1; });
        const mount = async () => {
          await page.goto(location);
          await page.addStyleTag({content:'body{margin:0}'+css});
          await page.evaluate(async ({src, answer}) => {
            const api=await import(src);
            const composer=api.mountMobileConversationComposer(document.querySelector('#mount'));
            const capability=Object.freeze({synthetic:true});
            let notify=null, live=true, deferred=null;
            const evidence={sent:0,read:0};
            window.composerFixture={
              connect: () => composer.connect({enabled:true,capability,transport:{
                isPaired: cap => live && cap===capability,
                subscribeRevocation(cap, listener) {notify=listener;return () => {notify=null;};},
                submit() {evidence.sent++;return {state:'complete'};},
                readReply() {
                  evidence.read++;
                  if (evidence.read===2) return new Promise(resolve => {deferred=resolve;});
                  return {text:answer};
                },
              }}),
              revoke() {live=false;notify?.();deferred?.({text:'Never repaint' });},
              counts: () => [evidence.sent,evidence.read],
            };
          }, {src, answer:ANSWER});
        };
        await mount();
        const input = page.getByRole('textbox',{name:'想接着说点什么？'});
        const send = page.getByRole('button',{name:'发送',exact:true});
        const state = page.locator('[data-el=state]');
        assert.equal(await input.isDisabled(),true);
        assert.equal(await send.isDisabled(),true);
        assert.equal(await state.textContent(),'尚未连接');
        assert.deepEqual(await page.evaluate(() => window.composerFixture.counts()),[0,0]);

        assert.equal(await page.evaluate(() => window.composerFixture.connect()),true);
        assert.equal(await input.isEnabled(),true);
        assert.ok((await send.boundingBox()).height>=44);
        await input.focus();
        assert.equal(await input.evaluate(node => document.activeElement===node),true);
        if(width>=720) {
          // A real browser key path is a separate expectation. CDP insertText
          // (used by locator.fill) supplies no actual characters in this fixture.
          await input.press('a');
          assert.equal(await input.inputValue(),'a','desktop native ASCII key did not reach the composer');
          assert.equal(await send.isEnabled(),true);
        }

        // Linux headless has no real Chinese IME. Reproduce the candidate and
        // the committed Unicode DOM/input events, then use real browser keys
        // and the mobile touch target. This is not proof of actual iOS IME.
        await input.evaluate((node,value) => {
          node.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true,data:''}));
          node.value=value;
          node.dispatchEvent(new InputEvent('input',{bubbles:true,data:value,
            isComposing:true,inputType:'insertCompositionText'}));
        },INPUT);
        await input.press('Control+Enter');
        assert.deepEqual(await page.evaluate(() => window.composerFixture.counts()),[0,0]);
        await input.evaluate((node,value) => {
          node.value=value;
          node.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:value}));
          node.dispatchEvent(new InputEvent('input',{bubbles:true,data:value,
            isComposing:false,inputType:'insertText'}));
        },INPUT);
        assert.equal(await input.inputValue(),INPUT);
        assert.equal(await send.isEnabled(),true);
        if(width<720) await send.tap(); else await input.press('Control+Enter');
        await page.waitForFunction(() => document.querySelector('[data-el=state]').textContent==='已收到回复');
        assert.equal(await page.locator('[data-el=reply]').innerText(),ANSWER);
        assert.equal(await page.locator('[data-el=reply] img').count(),0);
        assert.equal(await page.locator('[data-el=replyBlock]:visible').count(),1);
        assert.deepEqual(await page.evaluate(() => window.composerFixture.counts()),[1,1]);
        assert.equal(await page.evaluate(w => innerWidth===w && document.documentElement.scrollWidth<=w,width),true);
        assert.equal(await page.evaluate(() => localStorage.length===0 && sessionStorage.length===0),true);
        await page.getByRole('button',{name:'继续提问'}).click();
        assert.equal(await input.evaluate(node => document.activeElement===node),true);
        await input.evaluate((node,value) => {
          node.value=value;
          node.dispatchEvent(new InputEvent('input',{bubbles:true,data:value,inputType:'insertText'}));
        },'新的合成问题');
        assert.equal(await send.isEnabled(),true);
        if(width<720) await send.tap(); else await send.click();
        await page.waitForFunction(() => window.composerFixture.counts()[1]===2);
        await page.evaluate(() => window.composerFixture.revoke());
        await page.waitForFunction(() => document.querySelector('[data-el=state]').textContent==='连接已断开');
        assert.equal(await input.inputValue(),'');
        assert.equal(await page.locator('[data-el=question]').textContent(),'');
        assert.equal(await page.locator('[data-el=reply]').textContent(),'');
        assert.equal(await page.locator('[data-el=replyBlock]').isVisible(),false);
        assert.equal(await send.isDisabled(),true);
        await mount(); // clean new document, no draft/reply assumed from initial page
        assert.equal(await input.inputValue(),'');
        assert.equal(await input.isDisabled(),true);
        assert.equal(await page.locator('[data-el=reply]').textContent(),'');
        assert.deepEqual(attempted,[location,location]);
        assert.equal(errors,0);
        console.log('Mobile composer: Chromium '+width+'px passed.');
      } finally { await context.close(); }
    }
  } finally { await browser.close(); }
}

async function main() {
  const source=fs.readFileSync(resolve(root,'mobile_conversation_composer.mjs'),'utf8');
  const api=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
  await stateCases(api);
  if (!process.argv.includes('--state-only')) {
    await browserCases(source,fs.readFileSync(resolve(root,'mobile_conversation_composer.css'),'utf8'));
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode=1;
});
