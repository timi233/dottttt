'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {CHOICE_STORAGE_KEY,createChoiceStore,drawChoice}=require('../lib/choices');

const memory=()=>{
  let saved, readError=false, writeError=false;
  const copy=v=>v===undefined?undefined:JSON.parse(JSON.stringify(v));
  return {
    wx:{
      getStorageSync(k){ assert.equal(k,CHOICE_STORAGE_KEY); if(readError)throw Error('read error'); return copy(saved); },
      setStorageSync(k,data){ assert.equal(k,CHOICE_STORAGE_KEY); if(writeError)throw Error('quota'); saved=copy(data); }
    }, raw:()=>copy(saved), setRaw:v=>saved=copy(v),
    readError:()=>readError=true, writeError:()=>writeError=true
  };
};
const food=(detail,extra)=>Object.assign({kind:'food',city:'济南市',mall:'恒隆广场',district:'历下区',venue:'餐厅甲',detail,rating:'liked',visitedAt:100},extra);
const play=(venue,extra)=>Object.assign({kind:'play',city:'济南',district:'历下区',venue,detail:'',rating:'liked',visitedAt:100},extra);
const byMall={kind:'food',city:'济南',mall:'恒隆广场'};
const cityPlay={kind:'play',city:'济南市'};
const first=()=>0, last=()=>0.9999999;
const failIfDraw=()=>{ throw Error('unexpected random'); };

test('two local views re-read new records, preserve date and edit a single row',()=>{
  const m=memory(), a=createChoiceStore(m.wx), b=createChoiceStore(m.wx);
  assert.deepEqual(a.list(),[]);
  const created=a.save(food('小馄饨',{visitedAt:'2024-02-29',outside:'never persist'}));
  assert.match(created.id,/^choice_/);
  assert.equal(created.visitedAt,new Date(2024,1,29,12).getTime());
  assert.equal(Object.hasOwn(created,'outside'),false);
  assert.deepEqual(b.list('food'),[created]);
  const edited=b.save({id:created.id,rating:'disliked'});
  assert.equal(edited.visitedAt,created.visitedAt);
  assert.equal(edited.detail,created.detail);
  assert.equal(a.list('food').length,1);
  assert.equal(drawChoice(a.list(),byMall),null);
  assert.equal(a.remove(created.id),true);
  assert.equal(a.remove(created.id),false);
  assert.deepEqual(b.list(),[]);
  assert.throws(()=>b.save({id:created.id,rating:'liked'}),/找不到/);
});

test('accepts only honest required values and never invents food location',()=>{
  const a=createChoiceStore(memory().wx);
  assert.throws(()=>a.save(food('牛肉饭',{mall:'　 '})),/商场/);
  assert.throws(()=>a.save(food('牛肉饭',{venue:''})),/餐厅/);
  assert.throws(()=>a.save(food('　 ')),/吃了什么/);
  assert.throws(()=>a.save(play('美术馆',{district:''})),/区县/);
  assert.throws(()=>a.save(play('美术馆',{city:''})),/城市/);
  assert.throws(()=>a.save(play('美术馆',{rating:'neutral'})),/好玩/);
  assert.throws(()=>a.save(food('汤',{visitedAt:'2026-02-29'})),/日期/);
  assert.throws(()=>a.list('weather'),/类型/);
  assert.deepEqual(a.list(),[]);
});

test('normalize fullwidth/ascii letters, NFKC, case and Chinese site whitespace',()=>{
  const a=createChoiceStore(memory().wx);
  const b=a.save(food('牛 肉 饭',{city:' 济 南 市   ',mall:'　 ＭＩＸＣ　Ｂｌｏｃｋ ',venue:'  ＴＥＡ  店'}));
  assert.equal(b.mall,'MIXC Block');
  assert.equal(b.venue,'TEA 店');
  assert.equal(drawChoice(a.list(),{kind:'food',city:'济南',mall:'mixc  block'},failIfDraw).id,b.id);
  assert.equal(drawChoice(a.list(),{kind:'food',city:'济南市',mall:'另一座商场'}),null);
  assert.equal(drawChoice(a.list(),{kind:'food',city:'青岛市',mall:'mixc block'}),null);
  assert.equal(drawChoice(a.list(),{kind:'food',city:'济南市'}),null);
});

test('latest visit controls the dish, preserving earlier history and unrelated dishes',()=>{
  const a=createChoiceStore(memory().wx);
  const firstVisit=a.save(food('牛肉饭',{visitedAt:100}));
  const other=a.save(food('锅贴',{visitedAt:150}));
  const bad=a.save(food('牛 肉 饭',{visitedAt:200,rating:'disliked',city:' 济 南 '}));
  assert.deepEqual(a.list('food').map(e=>e.id),[bad.id,other.id,firstVisit.id]);
  assert.equal(drawChoice(a.list(),byMall,failIfDraw).id,other.id);
  a.save({id:firstVisit.id,rating:'liked'});
  assert.equal(drawChoice(a.list(),byMall,failIfDraw).id,other.id);
  const later=a.save(food('牛肉饭',{visitedAt:300}));
  assert.equal(drawChoice(a.list(),byMall,first).id,later.id);
  assert.equal(drawChoice(a.list(),byMall,last).id,other.id);
  assert.equal(a.list().length,4);
});

test('same-day opposing ratings respect the most recent explicit save',()=>{
  const a=createChoiceStore(memory().wx);
  const now=a.save(food('浓汤',{visitedAt:'2024-01-22'}));
  const reversal=a.save(food('浓汤',{visitedAt:'2024-01-22',rating:'disliked'}));
  assert.deepEqual(a.list().map(e=>e.id),[reversal.id,now.id]);
  assert.equal(drawChoice(a.list(),byMall),null);
  a.save({id:reversal.id,rating:'liked'});
  assert.equal(drawChoice(a.list(),byMall,failIfDraw).id,reversal.id);
});

test('repeated venue/dish visits do not add lottery weight',()=>{
  const a=createChoiceStore(memory().wx);
  const b=a.save(food('沙拉',{venue:'餐厅乙',visitedAt:20}));
  a.save(food('拉面',{visitedAt:55}));
  a.save(food('拉 面',{visitedAt:60}));
  const c=a.save(food('拉面',{visitedAt:80}));
  assert.equal(drawChoice(a.list(),byMall,()=>0.49).id,c.id);
  assert.equal(drawChoice(a.list(),byMall,()=>0.5).id,b.id);
});

test('exclude the previous candidate even after a newer visit ID; only one can repeat',()=>{
  const a=createChoiceStore(memory().wx);
  const old=a.save(food('米饭',{visitedAt:100}));
  const other=a.save(food('牛肉面',{visitedAt:150}));
  const current=a.save(food('米 饭',{visitedAt:200}));
  assert.equal(drawChoice(a.list(),Object.assign({},byMall,{excludeId:old.id}),failIfDraw).id,other.id);
  a.remove(other.id);
  assert.equal(drawChoice(a.list(),Object.assign({},byMall,{excludeId:old.id}),failIfDraw).id,current.id);
  assert.equal(drawChoice([],byMall,failIfDraw),null);
});

test('play pools stay within the city, optionally district, even for identical venue names',()=>{
  const a=createChoiceStore(memory().wx);
  const east=a.save(play('美术馆',{visitedAt:120}));
  const west=a.save(play('美术馆',{district:'槐荫',visitedAt:180}));
  a.save(play('美术馆',{city:'青岛市',district:'市南区',visitedAt:222}));
  a.save(play('美 术 馆',{district:' 历 下 ',rating:'disliked',detail:'排队太久',visitedAt:250}));
  assert.equal(drawChoice(a.list(),cityPlay,failIfDraw).id,west.id);
  assert.equal(drawChoice(a.list(),Object.assign({},cityPlay,{district:'历下'}),failIfDraw),null);
  assert.equal(drawChoice(a.list(),Object.assign({},cityPlay,{district:'槐荫区'}),failIfDraw).id,west.id);
  assert.equal(drawChoice(a.list(),Object.assign({},cityPlay,{district:'市南区'}),failIfDraw),null);
  const aNew=a.save(play('美术馆',{visitedAt:300,detail:'换了新展，喜欢'}));
  assert.notEqual(aNew.id,east.id);
  assert.equal(drawChoice(a.list(),cityPlay,last).id,west.id);
  assert.equal(drawChoice(a.list(),cityPlay,first).id,aNew.id);
});

test('malformed external rows never feed a draw; corruption and quota do not erase stored history',()=>{
  const m=memory(), a=createChoiceStore(m.wx);
  const ok=a.save(food('咖啡'));
  const other=a.save(food('吐司'));
  const prior=m.raw();
  assert.equal(drawChoice([null,food('未入库'),ok,{id:'bad',kind:'food'}],byMall,failIfDraw).id,ok.id);
  assert.throws(()=>drawChoice([ok,other],byMall,()=>1),/随机值无效/);
  m.writeError();
  assert.throws(()=>a.save({id:ok.id,rating:'disliked'}),/未保存/);
  assert.deepEqual(m.raw(),prior);
  m.setRaw({version:1,entries:[ok,ok]});
  assert.throws(()=>a.list(),/格式异常/);
  assert.throws(()=>a.remove(ok.id),/格式异常/);
  m.readError();
  assert.throws(()=>a.list(),/读取失败/);
});

test('optional outing mall is retained and identical venue labels at distinct malls are not merged',()=>{
  const {wx}=memory();
  const a=createChoiceStore(wx);
  const east=a.save(play('同名展览',{mall:'甲商场',visitedAt:200}));
  a.save(play('同名展览',{mall:'乙商场',visitedAt:201}));
  a.save(play('同名展览',{mall:'甲商场',rating:'disliked',visitedAt:202}));
  const stored=a.list('play').find(x=>x.id===east.id);
  assert.equal(stored.mall,'甲商场');
  assert.equal(drawChoice(a.list('play'),{kind:'play',city:'济南',district:'历下区'},()=>0).mall,'乙商场');
});
