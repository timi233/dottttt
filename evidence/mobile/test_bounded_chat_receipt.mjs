import test from 'node:test';
import assert from 'node:assert/strict';
import {readChatReceipt} from './bounded_chat_receipt.mjs';
import {createEnrolledTextTurn} from '../../mobile_enrolled_text_turn.mjs';

const root = 'https://phone.test.invalid:9443';
const url = root + '/api/mobile/enrolled/chat/';
const op = '11111111-2222-4333-8444-555555555555', grant = 'a'.repeat(32);
const enc = new TextEncoder();
const cmd = {url:url+'reply', options:{body:JSON.stringify({operation_id:op})}};
const body = text => JSON.stringify({state:'complete', operation_id:op, text});
function wire(raw, opts={}) {
  const bytes = typeof raw === 'string' ? enc.encode(raw) : raw;
  const chunks = (opts.chunks || [bytes]).slice(), log = [];
  const headers = new Headers({'Content-Length':String(bytes.length), 'Content-Type':'application/json',
    'Cache-Control':'no-store', ...opts.headers});
  const r = {url:cmd.url,status:200,type:'basic',redirected:false,bodyUsed:false,headers,
    body:{getReader(){log.push('lock'); return {
      async read(){ if (opts.fault && !chunks.length) throw Error(); return chunks.length ?
        {done:false,value:chunks.shift()} : {done:true}; },
      cancel(){log.push('cancel')}, releaseLock(){log.push('release')},
    };}}, ...opts.meta};
  return {r,log};
}

test('UTF-8 character across chunks, exact byte boundary, split receipt consumed once', async () => {
  const raw = body('中。🚀'), bytes = enc.encode(raw);
  const {r,log} = wire(bytes,{chunks:[...bytes].map(b=>Uint8Array.of(b))});
  assert.deepEqual(await readChatReceipt(root,cmd,r),{url:cmd.url,status:200,body:JSON.parse(raw)});
  assert.deepEqual(log,['lock','release']);
  const s = raw.replace('中。🚀', '中。🚀'+'x'.repeat(8192-bytes.length));
  assert.equal(enc.encode(s).length,8192);
  assert.equal((await readChatReceipt(root,cmd,wire(s).r)).body.text,JSON.parse(s).text);
  const over = wire(s.replace('🚀','🚀x')); assert.equal(await readChatReceipt(root,cmd,over.r),null);
  assert.deepEqual(over.log,[]);
});

test('wrong origin/path/status/cache/type/length/encoding rejected before body read',async()=>{
  for(const meta of [{url:cmd.url+'?x'}, {url:cmd.url+'/other'}, {status:204},
    {type:'cors'}, {redirected:true}, {bodyUsed:true}]) {
    const {r,log}=wire(body('晴'),{meta}); assert.equal(await readChatReceipt(root,cmd,r),null); assert.deepEqual(log,[]);
  }
  for (const headers of [{'Cache-Control':'public'},{'Content-Type':'text/plain'},{'Content-Encoding':'gzip'},
    {'Content-Length':'0'},{'Content-Length':'01'},{'Content-Length':'8193'}]) {
    const {r,log}=wire(body('晴'),{headers});assert.equal(await readChatReceipt(root,cmd,r),null);assert.deepEqual(log,[]);
  }
  for(const origin of ['http://phone.test.invalid:9443', root+'/', 'https://other.test.invalid:9443']) {
    assert.equal(await readChatReceipt(origin,cmd,wire(body('晴')).r),null);
  }
  for(const path of ['ack','send?retry=1','../chat/reply','reply/']) {
    const {r,log}=wire('{}',{meta:{url:url+path}});assert.equal(await readChatReceipt(root,{url:r.url},r),null);assert.deepEqual(log,[]);
  }
});

test('short, excess, empty chunk, broken stream, BOM, malformed UTF-8, JSON and duplicate keys fail closed',async()=>{
  const raw=body('中'), bytes=enc.encode(raw);
  for(const [input,opts] of [
    [raw,{headers:{'Content-Length':String(bytes.length+1)}}],
    [raw,{headers:{'Content-Length':String(bytes.length-1)}}],
    [raw,{chunks:[new Uint8Array(),bytes]}],[raw,{chunks:[bytes],fault:true}],
    [Uint8Array.of(255),{}],['\ufeff'+raw,{}],['[1]',{}],['{',{}],
    ['{"state":"pending","state":"complete"}',{}],
  ]) {
    const {r,log}=wire(input,opts);assert.equal(await readChatReceipt(root,cmd,r),null);assert.deepEqual(log,['lock','cancel','release']);
  }
});

test('small registered control receipts stay small; expanded budget is exact read only', async()=>{
  for(const action of ['bootstrap','send','reply']) {
    const command={url:url+action,options:{body:'{}'}};
    const small=wire('{}',{meta:{url:command.url}}); assert.deepEqual((await readChatReceipt(root,command,small.r)).body,{});
    const big=wire(body('字'.repeat(170)),{meta:{url:command.url}});assert.equal(await readChatReceipt(root,command,big.r),null);assert.deepEqual(big.log,[]);
  }
  for(const payload of [undefined, '{"operation_id":"wrong"}', cmd.options.body+'\n']) {
    const {r,log}=wire(body('字')); assert.equal(await readChatReceipt(root,{url:cmd.url,options:{body:payload}},r),null);assert.deepEqual(log,[]);
  }
});

test('real controller owns schema, authorization, per-operation binding and delivery',async()=>{
  const time=1797420000000;
  const owner=createEnrolledTextTurn({enabled:true,confirmed:true,secure:true,trustedOrigin:root,observedOrigin:root},
    {wall:()=>time,monotonic:()=>50,newId:()=>op});
  const scope=owner.scope,pair=scope.pairing;
  const direct=(c,q,p)=>c.complete(q.ref,{url:q.url,status:200,body:p});
  direct(pair,pair.begin('i'.repeat(43)),{claim:'c'.repeat(43),code:'071321',attempt:grant});
  direct(pair,direct(pair,pair.redeem(),{state:'provisional',attempt:grant}),{state:'paired',attempt:grant});
  async function observe(c,q,p) {
    const w=wire(JSON.stringify(p),{meta:{url:q.url}});
    c.complete(q.ref,await readChatReceipt(root,q,w.r));
  }
  await observe(scope,scope.check({requested:true}),{state:'scope_ready',thread_id:'d'.repeat(32),expires_at:time/1000+60});
  assert.equal(owner.view().showComposer,false);
  await observe(owner,owner.probe({requested:true}),{state:'send_ready',grant,expires_at:time/1000+30});
  owner.writeDraft('一条消息');
  const send=owner.send({requested:true});owner.complete(send.ref,null);
  assert.equal(owner.view().phase,'send_unknown');
  await observe(owner,owner.read({requested:true}),{state:'complete',operation_id:'other',text:'错行'});
  assert.equal(owner.view().reply,'');
  await observe(owner,owner.read({requested:true}),{state:'complete',operation_id:op,text:'不是允许的形状',extra:1});
  assert.equal(owner.view().reply,'');
  const reply='多字节回复。🚀'.repeat(100);
  await observe(owner,owner.read({requested:true}),{state:'complete',operation_id:op,text:reply});
  assert.equal(owner.view().reply,reply);assert.equal(owner.view().phase,'received');
  owner.close({revoked:true});assert.equal(owner.view().reply,'');
});
