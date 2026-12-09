'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
// Supports running beside the module during development or from wardrobe/tests/.
const path = require('node:path');
const modulePath = [path.join(__dirname,'../weather-flow.js'),path.join(__dirname,'weather-flow.js')]
  .find(p => fs.existsSync(p));
const {create,placeKey,dateInZone,validCache,FRESH_MS,MAX_AGE_MS}=require(modulePath);
const city = {name:'合成甲城',latitude:35,longitude:115,timezone:'Asia/Shanghai'};
const second = {name:'合成乙城',latitude:36,longitude:116,timezone:'Asia/Shanghai'};
const early = Date.parse('2030-05-01T03:00:00Z');
const bounds = {start:8,end:19};
const data=(now=early,zone=city.timezone,range=bounds)=>({
  source:'Open-Meteo',date:dateInZone(zone,1,now),timezone:zone,
  start:range.start,end:range.end,temp:20,low:16,high:25,rain:30,wind:8
});
const saved=(now=early,place=city,range=bounds)=>({
  weather:data(now,place.timezone==='auto'?'Asia/Shanghai':place.timezone,range),key:placeKey(place,range),
  fetchedAt:now,cached:false,stale:false
});
function deferred(){let resolve,reject;const promise=new Promise((y,n)=>{resolve=y;reject=n;});return {promise,resolve,reject};}
test('target-city calendar tomorrow is independent of host and daylight savings',()=>{
  const midnight=Date.parse('2030-01-01T16:01:00Z');
  assert.equal(dateInZone('Asia/Shanghai',1,midnight),'2030-01-03');
  assert.equal(dateInZone('America/New_York',1,midnight),'2030-01-02');
  assert.equal(dateInZone('America/New_York',1,Date.parse('2026-11-01T04:30:00Z')),'2026-11-02');
  assert.throws(()=>dateInZone('not/a-zone',1,midnight));
});
test('warm cache gives immediate weather without request; force really refreshes; save is serializable', async()=>{
  let t=early,calls=0;const updates=[],records=[];
  const c=create({now:()=>t,forecast:async()=>{calls++;return data(t);},onUpdate:x=>updates.push(x),save:x=>records.push(x)});
  const result=await c.refresh(city);
  assert.equal(result.cached,false);
  assert.equal(records.length,1);
  t+=5*60e3;
  const local=await c.refresh(city,bounds);
  assert.equal(local.cached,true);assert.equal(local.stale,false);assert.equal(calls,1);
  const fresh=await c.refresh(city,bounds,{force:true});
  assert.equal(fresh.fetchedAt,t);assert.equal(calls,2);assert.equal(updates.length,3);assert.equal(records.length,2);
  const another=create({forecast:async()=>{throw Error('should not be used')},now:()=>t});
  another.restore(JSON.parse(JSON.stringify(records[1])));
  assert.equal((await another.refresh(city)).stale,false);
  // UI mutation of the returned result cannot poison the coordinator's cached weather.
  fresh.weather.temp=-25;assert.equal((await c.refresh(city)).weather.temp,20);
});
test('same request is single-flight, and A → B → A neither duplicates A nor leaks B',async()=>{
  const a=deferred(),b=deferred(),calls=[],puts=[],notices=[];
  const c=create({forecast:p=>{calls.push(p.name);return p===city?a.promise:(p.name===city.name?a.promise:b.promise);},
    now:()=>early,save:x=>puts.push(x),onUpdate:x=>notices.push(x)});
  const p1=c.refresh(city),pSame=c.refresh(city,bounds,{force:true});
  assert.equal(p1,pSame);
  const old=assert.rejects(p1,{name:'AbortError'});
  const pb=c.refresh(second),oldB=assert.rejects(pb,{name:'AbortError'}),pa=c.refresh(city);
  a.resolve(data());await old;await pa;
  b.resolve(data());await oldB;
  assert.deepEqual(calls,[city.name,second.name]);assert.equal(puts.length,1);
  assert.equal(notices.length,1);assert.equal(notices[0].key,placeKey(city));
});
test('same-day fallback is marked stale and ages out after six hours, even if maxAge is excessive',async()=>{
  let t=early+FRESH_MS+1,calls=0;
  const c=create({now:()=>t,forecast:async()=>{calls++;throw Error('offline');}});
  c.restore(saved());
  const result=await c.refresh(city);
  assert.equal(result.stale,true);assert.equal(result.cached,true);assert.equal(result.fetchedAt,early);
  t=early+MAX_AGE_MS+1;
  assert.equal(validCache(saved(),{place:city,now:t,maxAge:24*3600e3}),false);
  await assert.rejects(c.refresh(city),/offline/);assert.equal(calls,2);
});
test('near-midnight weather cannot silently roll to a new forecast date (known or auto timezone)',async()=>{
  let t=Date.parse('2030-05-01T15:59:00Z');
  const pending=deferred(),c=create({now:()=>t,forecast:()=>pending.promise});
  const gps={...city,timezone:'auto'},record=saved(t,gps);c.restore(record);
  assert.equal((await c.refresh(gps)).cached,true);
  const forced=c.refresh(gps,bounds,{force:true});
  t+=2*60e3;pending.resolve(record.weather);
  await assert.rejects(forced,/过期/);
  assert.equal(validCache(record,{place:gps,now:t}),false);
});
test('invalid, future-dated, wrong-city, or wrong-range data is never offered as fallback',async()=>{
  const r=saved();
  for(const mutated of [
    {...r,fetchedAt:early+1},{...r,key:placeKey(second)},
    {...r,weather:{...r.weather,temp:99}},{...r,weather:{...r.weather,rain:null}},
    {...r,weather:{...r.weather,timezone:'invalid/zone'}},{...r,weather:{...r.weather,start:9}}
  ]) assert.equal(validCache(mutated,{place:city,range:bounds,now:early}),false);
  assert.equal(validCache(r,{place:city,range:{start:5,end:8},now:early}),false);
  let calls=0;const c=create({now:()=>early,forecast:async()=>{calls++;return {};}});c.restore(r);
  await assert.rejects(c.refresh(second),/数据不完整/);
  await assert.rejects(c.refresh({...city,latitude:91}));
  await assert.rejects(c.refresh(city,{start:19,end:8}));
  assert.equal(calls,1);
});
test('clear invalidates outstanding refresh; old result is neither rendered nor saved',async()=>{
  const p=deferred(),notifications=[],writes=[];
  const c=create({now:()=>early,forecast:()=>p.promise,onUpdate:x=>notifications.push(x),save:x=>writes.push(x)});
  const old=c.refresh(city),err=assert.rejects(old,{name:'AbortError'});c.clear();p.resolve(data());await err;
  assert.deepEqual(notifications,[]);assert.deepEqual(writes,[]);
});
test('save/onUpdate failures never turn an otherwise valid forecast into an outage',async()=>{
  const c=create({now:()=>early,forecast:async()=>data(),onUpdate(){throw Error('view')},save(){throw Error('quota')}});
  assert.equal((await c.refresh(city)).weather.temp,20);
  assert.equal((await c.refresh(city)).cached,true);
});
