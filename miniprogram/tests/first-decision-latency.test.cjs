'use strict';
const assert=require('node:assert/strict'),{test}=require('node:test'),path=require('node:path');
const {preload,scene,hourly}=require('../../scripts/decision-entry-benchmark.cjs');
const files=preload(path.join(__dirname,'..'));
const input=(page,value)=>page.onDayText({detail:{value}});
const local=result=>result.items.filter(x=>x.key!=='clothes').map(x=>x.key+':'+x.title).join('|');
const keys=result=>Array.from(result.items,x=>x.key);
function launch(shape) {const s=scene(files,shape);const env=s.launch();return {...s,...env};}

test('before first native onReady, no sync storage, domain module evaluation or network for new or large existing closet',()=>{
  for(const shape of [{garments:0,visits:0,savedCity:false},{garments:400,visits:1000}]) {
    const {page,trace}=launch(shape);
    assert.deepEqual(trace.requires,['pages/tomorrow/index']);assert.deepEqual(trace.reads,[]);assert.deepEqual(trace.requests,[]);
    assert.equal(page.data.dayBusy,false);
    page.onReady();assert.ok(trace.reads.length);
  }
});

test('real start + tap, never-resolving forecast: local meal/outing appear unlocked; parallel reroll shares request and is not redrawn on response',async()=>{
  const {page,trace}=launch(); page.onReady();
  const first=page.decideDay();
  assert.deepEqual(keys(page.data.dayResult),['food','play']);
  assert.equal(page.data.dayBusy,false);assert.equal(page.data.dayResult.weatherPending,true);
  const original=local(page.data.dayResult);
  // This second interaction works before we let the single live request return.
  const next=page.rerollDay(),rerolled=local(page.data.dayResult);
  assert.notEqual(rerolled,original);assert.equal(trace.requests.length,1);
  trace.requests[0].success(hourly());await Promise.all([first,next]);
  assert.equal(local(page.data.dayResult),rerolled);assert.deepEqual(keys(page.data.dayResult),['clothes','food','play']);
  assert.equal(page.data.dayResult.weatherPending,false);assert.equal(trace.requests.length,1);
  const oldCount=trace.results.length;
  await page.rerollDay();
  assert.equal(trace.requests.length,1);assert.equal(trace.results.length,oldCount+1);
  assert.deepEqual(keys(page.data.dayResult),['clothes','food','play']);
});

test('unsettled old horizon cannot replace current results or add old clothes after switch / edit',async()=>{
  const {page,trace}=launch();page.onReady();const old=page.decideDay();
  const switched=page.onDayHorizon({currentTarget:{dataset:{day:'today'}}});
  const current=page.decideDay();assert.equal(trace.requests.length,2);
  const selected=local(page.data.dayResult);
  trace.requests[0].success(hourly());await old;
  assert.equal(local(page.data.dayResult),selected);assert.equal(page.data.dayResult.weatherPending,true);
  input(page,'今晚在历下区');
  trace.requests[1].success(hourly());await Promise.all([current,switched]);
  assert.equal(page.data.dayResult,null);assert.equal(page.data.dayHorizon,'today');
});

test('actual request timeout keeps local selection, no weather-based outfit / loading forever; no city asks for no permission',async()=>{
  const {page,trace}=launch();page.onReady();const done=page.decideDay(),chosen=local(page.data.dayResult);
  trace.requests[0].fail({errMsg:'request:fail timeout'});await done;
  assert.equal(page.data.dayResult.weatherPending,false);assert.equal(local(page.data.dayResult),chosen);
  assert.deepEqual(keys(page.data.dayResult),['food','play']);
  const fresh=launch({garments:0,visits:0,savedCity:false});fresh.page.onReady();await fresh.page.decideDay();
  assert.equal(fresh.trace.requests.length,0);assert.equal(fresh.page.data.dayBusy,false);
  assert.equal(fresh.page.data.dayResult.items.length,0);assert.ok(fresh.page.data.dayResult.notice);
});

test('clearing a day text resets its special weather window and restores separately set outfit preference',async()=>{
  const {page,trace}=launch();page.onReady();
  const start=page.refreshWeather();trace.requests[0].success(hourly());await start;
  page.onPlan({detail:{value:'上午见客户'}});
  input(page,'明晚去历下区');let done=page.decideDay();
  trace.requests.at(-1).success(hourly());await done;
  assert.equal(page.data.weather.windowLabel,'17:00–23:00');
  input(page,'');done=page.decideDay();trace.requests.at(-1).success(hourly());await done;
  assert.equal(page.data.plan,'上午见客户');assert.equal(page.data.weather.windowLabel,'07:00–12:00');
});

test('returning after eight hours with failed weather removes old clothes immediately, never redraws the approved local selection',async()=>{
  const {page,trace,advanceClock}=launch();page.onReady();const first=page.decideDay();
  trace.requests[0].success(hourly());await first;
  assert.deepEqual(keys(page.data.dayResult),['clothes','food','play']);const kept=local(page.data.dayResult);
  page.onHide();advanceClock(8*3600000);page.onShow();
  assert.equal(trace.requests.length,2);assert.equal(page.data.weather,null);
  assert.deepEqual(keys(page.data.dayResult),['food','play']);assert.equal(local(page.data.dayResult),kept);
  const pending=page.refreshWeather();trace.requests[1].fail({errMsg:'request:fail timeout'});await pending;
  assert.equal(page.data.weatherStatus,'weather_unavailable');assert.equal(page.data.dayResult.weatherPending,false);
  assert.deepEqual(keys(page.data.dayResult),['food','play']);assert.equal(local(page.data.dayResult),kept);
});
