'use strict';
const assert = require('node:assert/strict');
const { test } = require('node:test');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const wardrobe = require('../lib/wardrobe');
const choices = require('../lib/choices');
const daily = require('../lib/daily-plan');
const source = readFileSync(join(__dirname,'../pages/tomorrow/index.js'),'utf8');
const selectedCity = {name:'济南',latitude:36.67,longitude:117,timezone:'Asia/Shanghai'};
const meteo = {locationSource:'city',cityLabel:'济南',apparentMin:22,apparentMax:26,
  windMax:9,gustMax:12,rainChanceMax:10,precipitationTotal:0,windowLabel:'17:00–23:00'};

function mount(response = {status:'ready',weather:meteo}) {
  const memory = new Map([['tomorrow-wardrobe:city:v1',selectedCity]]);
  const calls = [];
  const clone = x => x === undefined ? undefined : structuredClone(x);
  const wx = {getStorageSync: key => clone(memory.get(key)),
    setStorageSync: (key,value) => memory.set(key,clone(value)),
    removeStorageSync: key => memory.delete(key),
    pageScrollTo: value => calls.push(['scroll',value.selector])};
  const sources = {
    '../../lib/wardrobe':wardrobe,'../../lib/choices':choices,'../../lib/daily-plan':daily,
    '../../lib/weather':{async loadTomorrow(_,options) {calls.push(['weather',options]);return response;},
      async loadToday(_,options) {calls.push(['today',options]);return {status:'ready',weather:{...meteo,horizon:'today'}};}},
  };
  let def;
  vm.runInNewContext(source,{wx,Page:x=>{def=x;},require:name=>{assert.ok(sources[name],name);return sources[name];}});
  const page={...def,data:clone(def.data),setData(next,callback) {Object.assign(this.data,next);callback?.();}};
  const store=choices.createChoiceStore(wx);
  const addFood=(venue, rating, changes={})=>store.save({kind:'food',city:'济南',district:'历下区',
    mall:'万象城',venue,detail:'砂锅鱼',rating,...changes});
  const addPlay=(venue, changes={})=>store.save({kind:'play',city:'济南',district:'历下区',
    mall:'万象城',venue,detail:'看展',rating:'liked',...changes});
  for(const [category,name] of [['上衣','合成针织衫'],['下装','合成直筒裤'],['鞋履','合成平底鞋']]) {
    wardrobe.saveGarment(wx,{category,name,color:'黑色',warmth:'适中'});
  }
  page.onLoad();
  return {wx,page,calls,store,addFood,addPlay};
}

async function atMall(scene, text = '明晚去历下区万象城') {
  scene.page.onShow();
  scene.page.onDayText({detail:{value:text}});
  await scene.page.decideDay();
  return structuredClone(scene.page.data.dayResult);
}

test('real native Page and local stores join precise city/mall, verified outfit and latest liked records', async () => {
  const s=mount();
  s.addFood('已改口合成餐厅','liked',{visitedAt:1});
  s.addFood('已改口合成餐厅','disliked',{visitedAt:2});
  s.addFood('同区其他商场餐厅','liked',{mall:'另外商场'});
  s.addFood('另一个城市同名商场餐厅','liked',{city:'青岛'});
  s.addFood('合成砂锅餐厅','liked');
  s.addPlay('合成展览');
  s.addPlay('不相干商场展览',{mall:'另外商场'});
  const result=await atMall(s);
  const items=Object.fromEntries(result.items.map(x=>[x.key,x]));
  assert.deepEqual(Object.keys(items).sort(),['clothes','food','play']);
  assert.equal(items.food.title,'合成砂锅餐厅');
  assert.equal(items.play.title,'合成展览');
  assert.match(items.clothes.title,/合成针织衫/);
  assert.equal(s.page.data.outfit.weatherUsed,true);
  assert.equal(s.page.data.outfit.items.length,3);
  assert.doesNotMatch(JSON.stringify(result),/附近|已改口|其他商场|另一个城市/);
  assert.equal(s.store.list().length,7);
  assert.ok(s.calls.some(([kind,w])=>kind==='weather' && w.city.name==='济南'));
});

test('weather error does not clear real curated place choices or show an invented outfit', async () => {
  const s=mount({status:'weather_unavailable'});
  s.addFood('合成砂锅餐厅','liked');
  s.addPlay('合成展览');
  const result=await atMall(s);
  assert.deepEqual(result.items.map(x=>x.key).sort(),['food','play']);
  assert.match(result.notice,/天气|预报/);
  assert.equal(s.store.list().length,2);
});

test('today uses the dedicated horizon in the real home and displays the matching itinerary', async () => {
  const s=mount();
  s.addFood('合成砂锅餐厅','liked');
  s.addPlay('合成展览');
  s.page.onShow();
  s.page.onDayText({detail:{value:'今晚去历下区万象城'}});
  await s.page.decideDay();
  assert.equal(s.page.data.dayHorizon,'today');
  assert.equal(s.page.data.weather.horizon,'today');
  assert.equal(s.page.data.dayResult.items.length,3);
  assert.match(s.page.data.dayResult.title,/今天/);
  assert.ok(s.calls.some(([key,opts])=>key==='today' && opts.outing.startHour===17));
});


test('home result excludes the newest aliased dislike and renders the full stored meal', async () => {
  const s=mount();
  s.addFood('合成已改口餐厅','liked',{visitedAt:1});
  s.addFood('合 成 已 改 口 餐 厅','disliked',{
    mall:'万 象 城',city:'济 南 市',detail:'砂 锅 鱼',visitedAt:2,
  });
  s.addFood('合成别的商场','liked',{mall:'万象城南区'});
  s.addFood('合成别的城市','liked',{city:'青岛'});
  const at='明晚去历下区万 象 城';
  let result=await atMall(s,at);
  assert.equal(result.items.find(x=>x.key==='food'),undefined);
  assert.match(result.notice,/还没有符合条件的喜欢记录/);

  const dish='青'+'UnbrokenName'.repeat(12).slice(0,138)+'汤';
  assert.equal(dish.length,140);
  s.addFood('合成长菜名餐厅','liked',{mall:'万 象 城',detail:dish,visitedAt:3});
  for (const context of [at, '明晚去历下区万象城']) {
    result=await atMall(s,context);
    const food=result.items.find(x=>x.key==='food');
    assert.equal(food.title,'合成长菜名餐厅');
    assert.ok(food.detail.startsWith(dish+' · '),food.detail);
    assert.doesNotMatch(JSON.stringify(result),/已改口|别的商场|别的城市/);
  }
});
