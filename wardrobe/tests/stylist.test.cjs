'use strict';
const {test}=require('node:test');
const A=require('node:assert/strict');
let S;try{S=require('./stylist.js')}catch(e){if(e.code!=='MODULE_NOT_FOUND')throw e;S=require('../stylist.js')}
const fit=['top','bottom','outer','shoes'].map(category=>({id:'owned-'+category,category}));
const plan=(text,p={})=>S.plan(text,p,fit);
test('衣橱微调：鞋换平底，保留其余，拒绝编造衣服',()=>{
  for(const text of ['换成平底鞋','不穿高跟鞋','只换鞋，换平底的']) {
    const p=plan(text); A.equal(p.kind,'swap');A.equal(p.category,'shoes');A.equal(p.keep,true);A.equal(p.criteria.heel,'flat');A.equal('items' in p,false);
  }
});
test('厚一点是对当前外套的比较，不是给出绝对温度',()=>{
  const intent=plan('外套厚一点，其他别动');A.equal(intent.category,'outer');A.equal(intent.criteria.warmthDelta,1);A.equal(intent.kind,'swap');A.equal(intent.keep,true);
  A.equal(plan('外套薄一些').criteria.warmthDelta,-1);
});
test('临时约会，保持单件微调，没有任何单品时不编造',()=>{
  const intent=plan('明晚有约会，其他先别动',{text:'日常，怕冷',occasion:'daily'});A.equal(intent.occasion,'date');A.equal(intent.kind,'swap');A.equal(intent.category,'outer');A.match(intent.text,/怕冷/);A.doesNotMatch(intent.text,/日常/);
  A.equal(S.plan('明晚约会，其他先别动',{},[]).kind,'help');
});
test('确认和取消确认不同，询问与间接提及不会覆盖保存',()=>{
  for(const text of ['就这套','那明天就穿这身吧！','保存这套','好，就这套吧']) A.equal(plan(text).kind,'save',text);
  for(const text of ['先别保存','保存了吗','不要就这套','如果合适再保存','别收藏','我不想保存这套','先不用撤销','为什么不能保存']) A.notEqual(plan(text).kind,'save',text);
});
test('一件撤回与整套撤回不混淆',()=>{
  A.equal(plan('撤回').kind,'undo');A.equal(plan('撤回').category,null);
  A.equal(plan('把鞋换回来').kind,'undo');A.equal(plan('把鞋换回来').category,'shoes');A.equal(plan('把鞋换回来').keep,true);
  A.equal(plan('不要换回去').kind,'help');
});
test('心情与前次情景可组合，明确改计划移除过时场景',()=>{
  const one=plan('明天上班');const two=plan('舒服一点',one);A.equal(two.kind,'recommend');A.equal(two.occasion,'work');A.equal(two.mood,'comfort');A.match(two.text,/上班/);
  const three=plan('不是上班，改成约会',two);A.equal(three.occasion,'date');A.equal(three.mood,'comfort');A.match(three.text,/舒服/);
  const reset=plan('从头搭，明天徒步',three);A.equal(reset.occasion,'sport');A.equal(reset.mood,null);A.doesNotMatch(reset.text,/上班|舒服|约会/);
});
test('重新搭一套不等于遗忘安排；不明确不动',()=>{
  const prior=plan('明晚见客户');const next=plan('换一整套',prior);A.equal(next.kind,'recommend');A.equal(next.keep,false);A.equal(next.occasion,'work');
  for(const text of ['你好','先等等','我上次存过吗','哈哈哈','买一双运动鞋','换一条项链','鞋先别动']) A.ok(['help','unknown'].includes(plan(text).kind),text);
  A.equal(plan('只换鞋和外套').kind,'help');
});
test('色系与面料要求为可核对的条件，切分藏蓝与蓝、正负颜色',()=>{
  const p=plan('外套换成藏蓝色，不要白色，要防水').criteria; A.deepEqual(p.colors,['navy']);A.deepEqual(p.avoidColors,['white']);A.equal(p.waterproof,true);
  A.equal(plan('外套不用防水').criteria.waterproof,undefined);
});
test('抗空输入、异常参数和过长内容，不改持久状态',()=>{
  A.equal(S.plan(null,null,null).kind,'help');const p=Object.freeze({text:'上班',occasion:'work',mood:null});const outfit=Object.freeze(fit.slice());
  const x=S.plan('外套厚一点',p,outfit);A.equal(p.text,'上班');A.equal(x.occasion,'work');A.ok(S.plan('穿什么'.repeat(2000),{},outfit).text.length<=560);
});
test('拒绝某种穿法不应误作交换单品，混合指令只更换指明单品',()=>{
  A.equal(plan('不要换成平底鞋').kind,'help');
  A.equal(plan('不穿外套').kind,'recommend');
  A.equal(plan('不穿连衣裙').kind,'recommend');
  A.equal(plan('鞋别动，只换外套').category,'outer');
  A.equal(plan('鞋别动，只换外套').keep,true);
});
