const assert = require('node:assert/strict');
const test = require('node:test');
const { interpret, recommend } = require('../engine.js');

const garment = (id,category,name,color='白色',style='smart',warmth='medium',extra={}) =>
  ({id,category,name,color,style,warmth,material:'',available:true,...extra});
const closet = [
  garment('top-a','top','薄针织','白色'),
  garment('top-b','top','薄衬衣','米色','smart','light'),
  garment('top-heavy','top','厚毛衣','棕色','casual','heavy'),
  garment('bottom','bottom','直筒裤','灰色'),
  garment('skirt','bottom','半身裙','紫色','smart','light'),
  garment('coat','outer','风衣','卡其','smart','light'),
  garment('puffy','outer','羽绒服','黑色','casual','heavy'),
  garment('shoe-flats','shoes','平底乐福鞋','黑色'),
  garment('shoe-high','shoes','细高跟鞋','米色','formal'),
  garment('shoe-unknown','shoes','浅杏一号','米色','formal'),
  garment('shoe-rain','shoes','通勤短靴','棕色','smart','medium',{waterproof:true,heel:'flat'}),
  garment('shoe-unavailable','shoes','防水平底短靴','黑色','smart','medium',{available:false}),
];
const ctx = {temp:15,low:10,high:21,rain:10,wind:10,occasion:'daily'};
const ids = r => r.items.map(x=>x.id);

test('一键推荐是衣橱里的完整分层，而不是虚构单品',()=>{
  const r = recommend(closet,ctx);
  assert.equal(r.complete,true);
  assert.deepEqual(r.items.map(i=>i.category),['top','bottom','outer','shoes']);
  assert(ids(r).every(id=>closet.some(i=>i.id===id&&i.available)));
  assert.match(r.reason,/外套/);
});

test('理解通勤兼约会和不要高跟；不将不明鞋款当成平底',()=>{
  const text = '明天见客户，晚上约会，不想穿高跟鞋，想舒服一点。';
  const p = interpret(text);
  assert.deepEqual(p.occasions,['work','date']);
  assert.equal(p.mood,'comfort');
  assert.equal(p.restrictions.noHeels,true);
  const r = recommend(closet,{...ctx,text});
  assert.equal(r.complete,true);
  assert.match(r.reason,/见客户和约会/);
  assert(!ids(r).includes('shoe-high'));
  assert(!ids(r).includes('shoe-unknown'));
});

test('锁住其他单品，只换上衣且不改变结构',()=>{
  const before = recommend(closet,ctx);
  const old = before.items.find(x=>x.category==='top');
  const rest = before.items.filter(x=>x.id!==old.id);
  const after = recommend(closet,ctx,{
    locks:Object.fromEntries(rest.map(x=>[x.category,x.id])),
    excludeIds:[old.id]
  });
  assert.equal(after.complete,true);
  assert.notEqual(after.items.find(x=>x.category==='top').id,old.id);
  assert(rest.every(x=>ids(after).includes(x.id)));
});

test('无备选或锁定冲突时返回明确信号而不悄悄改搭配',()=>{
  const original = closet.filter(i=>i.id!=='top-b' && i.id!=='top-heavy');
  const r = recommend(original,ctx,{locks:{bottom:'bottom'},excludeIds:['top-a']});
  assert.equal(r.complete,false);
  assert.deepEqual(r.items,[]);
  assert.match(r.reason,/原搭配未替换/);
  const collision = recommend(closet,{...ctx,text:'不穿高跟鞋'}, {locks:{shoes:'shoe-high'}});
  assert.deepEqual(collision.missing,['shoes']);
});

test('冷天需要更厚层，明确无外套时不会悄悄加回来',()=>{
  const r = recommend(closet,{...ctx,temp:3,low:1,high:7});
  assert(ids(r).includes('puffy'));
  assert(ids(r).includes('top-heavy'));
  const no = recommend(closet,{...ctx,temp:3,low:1,high:7,text:'不穿外套'});
  assert(!no.items.some(x=>x.category==='outer'));
  assert(no.warnings.some(x=>x.includes('可能偏冷')));
});

test('下雨选确认防水的鞋；没有时诚实标记',()=>{
  const wet={...ctx,rain:85,wind:36};
  assert(ids(recommend(closet,wet)).includes('shoe-rain'));
  const r = recommend(closet.filter(x=>x.id!=='shoe-rain'),wet);
  assert(r.warnings.some(x=>x.includes('防水性未确认')));
});

test('不粉饰缺项、缺温度或尚未实现的配饰要求',()=>{
  const r=recommend([closet[0]],{text:'不要戴耳环'});
  assert.deepEqual(r.missing,['bottom','shoes']);
  assert.equal(r.complete,false);
  assert(r.warnings.some(x=>/温度/.test(x)));
  assert(r.warnings.some(x=>/配饰/.test(x)));
  assert(recommend([],{}).warnings.some(x=>/先入柜/.test(x)));
});

test('提高或降低适温选择时只参考相近温度的最近反馈',()=>{
  const before = recommend(closet,{...ctx,temp:21,low:21,high:21});
  const wrong = recommend(closet,{...ctx,temp:21,low:21,high:21},{feedback:[
    {kind:'cold',temp:-5},{kind:'cold',temp:0}
  ]});
  const right = recommend(closet,{...ctx,temp:21,low:21,high:21},{feedback:[
    {kind:'cold',temp:20},{kind:'cold',temp:21}
  ]});
  assert.deepEqual(ids(before),ids(wrong));
  assert.equal(right.context.thermalOffset,3);
  assert.match(right.reason,/反馈/);
});

test('裙装需求和场合否定按具体要求处理',()=>{
  assert.equal(interpret('不去运动，明天上班').occasion,'work');
  const dress=garment('dress','dress','针织连衣裙','米色');
  const want=recommend([...closet,dress],{...ctx,text:'今天想穿裙子'});
  assert(want.items.some(x=>x.id==='dress'||x.id==='skirt'));
  const avoid=recommend([...closet,dress],{...ctx,text:'今天不想穿裙子'});
  assert(!avoid.items.some(x=>x.id==='dress'||x.id==='skirt'));
});

test('同一输入稳定，有货再荐，脏数据不崩溃',()=>{
  const extra = [null,{},garment('top-a','shoes','重复')];
  const a = recommend([...closet,...extra],ctx);
  assert.deepEqual(a,recommend([...closet,...extra],ctx));
  assert(!ids(a).includes('shoe-unavailable'));
  assert.equal(recommend(null,{temp:Infinity,rain:-1}).complete,false);
});
