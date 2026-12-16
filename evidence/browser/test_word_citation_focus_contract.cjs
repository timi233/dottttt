'use strict';
// No browser install or service: exercise the exact Workbench source handlers
// with a small focus/DOM double and explicitly controlled same-origin replies.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const web = readFileSync(join(__dirname, '..', '..', 'web.html'), 'utf8');
const start = web.indexOf('function clearSourcePreview(){');
const end = web.indexOf('function drawXlsxCitations(');
assert(start >= 0 && end > start, 'Workbench source handlers');

function fixture() {
  const document = { activeElement: null };
  class Element {
    constructor(tag) {
      this.tag = tag;
      this.children = [];
      this.attrs = new Map();
      this.classList = { toggle() {} };
      this.open = false;
      this.hidden = true;
      this.isConnected = false;
      this.nextElementSibling = this;
    }
    focus() { document.activeElement = this; }
    scrollIntoView() { this.scrolled = true; }
    before() {}
    after() {}
    addEventListener() {}
    setAttribute(key, value) { this.attrs.set(key, value); }
    getAttribute(key) { return this.attrs.get(key); }
    append(...items) {
      for (const item of items) if (item instanceof Element) item.isConnected = true;
      this.children.push(...items);
    }
    replaceChildren(...items) {
      for (const child of this.children) if (child instanceof Element) child.isConnected = false;
      this.children = [];
      this.append(...items);
    }
    querySelector(selector) {
      assert.equal(selector, '[aria-expanded="true"]');
      for (const item of this.children) {
        if (!(item instanceof Element)) continue;
        const hit = item.getAttribute('aria-expanded') === 'true' ? item : item.querySelector(selector);
        if (hit) return hit;
      }
      return null;
    }
    set textContent(text) { this.replaceChildren(text); }
    get textContent() {
      return this.children.map(c => c instanceof Element ? c.textContent : c).join('');
    }
  }
  const nodes = new Map();
  const el = (id) => {
    if (!nodes.has(id)) {
      const node = new Element(id);
      node.isConnected = true;
      nodes.set(id, node);
    }
    return nodes.get(id);
  };
  document.createElement = (tag) => new Element(tag);
  const calls = [];
  const ctx = vm.createContext({
    document, el, AbortController, sourceOpeners: [], sourceSet: '', wordCitationKey: '',
    xlsxCitationKey: '', sourceReturn: null, previewGeneration: 0, previewController: null,
    isWorkbook: name => name.endsWith('.xlsx'),
    fetch: (url, options) => new Promise(resolve => calls.push({ url, options, resolve })),
  });
  vm.runInContext(web.slice(start, end), ctx, { filename: 'web.html/source-handlers' });
  return {
    el, calls, document,
    show(task) { ctx.selected = task.batch_id; ctx.drawSources(task, false); ctx.drawWordCitations(task, false); },
    citations() { return el('wordCitationLinks').children; },
    async send(index, text) {
      // Deliver even if aborted, to check the task/generation fence too.
      calls[index].resolve({ ok: true, json: async () => ({ kind: 'docx', text }) });
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

function task(letter) {
  const id = letter.repeat(32);
  const files = ['c', 'e'].map(sha => ({ filename: '交接.docx', sha256: sha.repeat(64) }));
  return { batch_id: id, state: 'complete', result: {
    mode: 'literal-fields', text: '逐份原文核对', files,
    word_citations: { task_id: id, sources: [
      { attachment: 1, paragraph: 2, quote: '负责人：北组', sha256: files[0].sha256 },
      { attachment: 2, paragraph: 3, quote: '负责人：南组', sha256: files[1].sha256 },
    ] },
  } };
}

const second = '正文第 1 段：南组交接\n\n正文第 2 段：补充\n\n正文第 3 段：负责人：南组';
const mark = h => h.el('sourceBody').children.find(n => n?.tag === 'mark');

test('same-named Word sources open by slot, focus exact paragraph and return to citation', async () => {
  const h = fixture(), t = task('a'), before = JSON.stringify(t.result);
  h.show(t);
  const [north, south] = h.citations();
  assert.equal(north.textContent, '查看附件 1 · 正文第 2 段');
  assert.equal(south.textContent, '查看附件 2 · 正文第 3 段');
  south.focus(); south.onclick();
  assert.equal(h.calls[0].url, '/api/tasks/' + t.batch_id + '/sources/1');
  assert.equal(h.calls[0].options.mode, 'same-origin');
  await h.send(0, second);
  assert.equal(mark(h).textContent, '正文第 3 段：负责人：南组');
  assert.equal(h.document.activeElement, mark(h));
  assert.ok(mark(h).scrolled);
  assert.equal(h.el('sourceName').textContent, '附件 2 · 交接.docx');
  h.el('sourceClose').focus(); h.el('sourceClose').onclick();
  assert.equal(h.document.activeElement, south);
  assert.equal(h.el('sourcePreview').hidden, true);
  assert.equal(JSON.stringify(t.result), before);
});

test('a completed Word citation does not steal focus after the user moves', async () => {
  const h = fixture();
  h.show(task('a'));
  const south = h.citations()[1], other = h.el('downloadResult');
  south.focus(); south.onclick();
  other.focus();
  await h.send(0, second);
  assert.equal(h.el('sourceBody').hidden, false);
  assert.equal(mark(h).textContent, '正文第 3 段：负责人：南组');
  assert.equal(h.document.activeElement, other);
  assert.equal(mark(h).scrolled, undefined);
});

test('task switch invalidates old citation callbacks and late previews', async () => {
  const h = fixture();
  h.show(task('a'));
  const stale = h.citations()[1];
  stale.focus(); stale.onclick();
  h.show(task('b'));
  assert.equal(h.calls[0].options.signal.aborted, true);
  stale.onclick();
  assert.equal(h.calls.length, 1);
  await h.send(0, second);
  assert.equal(h.el('sourcePreview').hidden, true);
  assert.equal(h.el('sourceBody').textContent, '');
  assert.equal(h.citations().length, 2);
});

test('same-file proof changes cancel the old request and retire its button even after restoration', async () => {
  const h = fixture(), t = task('a');
  h.show(t);
  const stale = h.citations()[1];
  stale.focus(); stale.onclick();
  const narrowed = task('a');
  narrowed.result.word_citations.sources.pop();
  h.show(narrowed);
  assert.equal(h.calls[0].options.signal.aborted, true);
  assert.equal(h.citations().length, 1);
  stale.onclick();
  h.show(t);
  stale.onclick();
  assert.equal(h.calls.length, 1);
  await h.send(0, second);
  assert.equal(h.el('sourcePreview').hidden, true);
  assert.equal(h.el('sourceBody').textContent, '');
  assert.equal(h.citations().length, 2);
});
