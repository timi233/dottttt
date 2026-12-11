'use strict';
// Offline wx adapter, real Page lifecycle and production CommonJS modules. No
// real city, garment, location, network or device is accessed. Source I/O and
// fixture creation excluded; code evaluation and first synchronous paint path
// included. Node timing is not a WeChat engine paint or a phone cold launch.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {performance} = require('node:perf_hooks');
const {strict:assert} = require('node:assert');
const METRIC_ORIGIN='Page source evaluation through onLoad/onShow return (pre-onReady), or tap through dayResult setData';
const city={id:1,name:'济南',latitude:36.67,longitude:117,timezone:'Asia/Shanghai'};
function preload(root) {
  const files=new Map();
  for (const name of ['pages/tomorrow/index','lib/wardrobe','lib/choices','lib/daily-plan','lib/weather']) {
    files.set(name, fs.readFileSync(path.join(root,name+'.js'),'utf8'));
  }
  return files;
}
function fixture({garments=48,visits=72,savedCity=true}={}) {
  const now=Date.now();
  const memory = new Map(savedCity ? [['tomorrow-wardrobe:city:v1',city]] : []);
  memory.set('tomorrow-wardrobe.native.v1',{version:1,garments:Array.from({length:garments},(_,i)=>({
    id:'g_'+i,name:'合成衣物'+i,category:['上衣','下装','鞋履','外套'][i%4],
    color:'米色',warmth:i%4===3?'保暖':'适中',createdAt:now-i,updatedAt:now-i
  }))});
  const rows=Array.from({length:visits},(_,i)=>({
    id:'v_'+i, kind:i%2?'food':'play',city:city.name,district:'历下区',mall:'合成商场',
    venue:(i%2?'合成餐厅':'合成去处')+i,detail:i%2?'合成菜':'',rating:'liked',visitedAt:now-i
  }));
  return {memory,rows};
}
function hourly() {
  const sh=new Date(Date.now()+28800000), base=Date.UTC(sh.getUTCFullYear(),sh.getUTCMonth(),sh.getUTCDate())/1000-28800;
  const time=Array.from({length:48},(_,i)=>base+3600*i);
  return {statusCode:200,data:{timezone:'Asia/Shanghai',hourly:{time,
    apparent_temperature:time.map(()=>16),precipitation_probability:time.map(()=>15),
    wind_speed_10m:time.map(()=>6),wind_gusts_10m:time.map(()=>10),precipitation:time.map(()=>0)}}};
}
function scene(files,shape={}) {
  const {memory,rows}=fixture(shape);
  const modules=new Map(), trace={requires:[],reads:[],requests:[],results:[]};
  let spec;
  const wx={setStorageSync(){throw new Error('unexpected write in read-only fixture');},getStorageSync(key){trace.reads.push(key);return structuredClone(memory.get(key));},
    request(options){trace.requests.push(options);},pageScrollTo(){}};
  let offset=0; class FixtureDate extends Date {static now(){return Date.now()+offset;}}
  const context=vm.createContext({wx,Page:obj=>{spec=obj;},Date:FixtureDate});
  function load(id) {
    if (modules.has(id)) return modules.get(id).exports;
    if (!files.has(id)) throw new Error('unexpected module '+id);
    trace.requires.push(id);
    const mod={exports:{}}; modules.set(id,mod);
    vm.runInContext('(function(module,exports,require){'+files.get(id)+'\n})',context,{filename:id+'.js'})(
      mod,mod.exports,req=>load(path.posix.normalize(path.posix.join(path.posix.dirname(id),req))));
    return mod.exports;
  }
  // The saved choice key belongs to the matching base under comparison. Read
  // the exported key separately once, outside the timed Page VM / module cache.
  const keyMatch=files.get('lib/choices').match(/const CHOICE_STORAGE_KEY\s*=\s*['"]([^'"]+)['"]/);
  assert.ok(keyMatch); memory.set(keyMatch[1],{version:1,entries:rows});
  function launch() {
    const started=performance.now();
    load('pages/tomorrow/index');
    const page={...spec,data:structuredClone(spec.data),setData(next,cb) {
      Object.assign(this.data,next);
      if(next.dayResult) trace.results.push({time:performance.now(),keys:next.dayResult.items.map(x=>x.key),
        names:next.dayResult.items.filter(x=>x.key==='food'||x.key==='play').map(x=>x.title).join('|')});
      cb?.();
    }};
    page.onLoad();page.onShow();
    return {page,shell:performance.now()-started,started};
  }
  return {trace,launch,wx,memory,advanceClock(ms){offset+=ms;}};
}
const pct=(list,p)=>[...list].sort((a,b)=>a-b)[Math.max(0,Math.ceil(list.length*p)-1)];
async function sample(files, delayMs,shape={}) {
  const {trace,launch}=scene(files,shape);
  const {page,shell,started}=launch(), ioBeforeReady=[trace.requires.length-1,trace.reads.length,trace.requests.length];
  page.onReady?.();
  const tap=performance.now();
  const promise=page.decideDay();
  const n=trace.requests.length;
  if(n) setTimeout(()=>{for(const q of trace.requests.slice(0,n))q.success(hourly());},delayMs);
  await promise;
  const useful=trace.results.find(r=>r.keys.includes('food')&&r.keys.includes('play'));
  const final=trace.results.find(r=>r.keys.includes('clothes')&&r.keys.includes('food')&&r.keys.includes('play'));
  if(!useful || !final) throw new Error('fixture did not deliver food, outing and verified outfit');
  return {shellMs:shell, coldToLocalDecisionMs:useful.time-started, tapToLocalDecisionMs:useful.time-tap,
    tapToCompleteMs:final.time-tap, coldToCompleteMs:final.time-started,requests:n,ioBeforeReady};
}
async function main() {
  const args=process.argv.slice(2);
  if(args.length<1 || args.length>3) throw Error('node scripts/decision-entry-benchmark.cjs MINIPROGRAM_ROOT [controlled-latency-ms] [samples]');
  const files=preload(path.resolve(args[0])), delayMs=Number(args[1]??250), n=Number(args[2]??15);
  if(!Number.isInteger(delayMs)||delayMs<0||delayMs>8000||!Number.isInteger(n)||n<1||n>100) throw Error('out of range');
  const samples=[];
  for(let i=0;i<n;i++) samples.push(await sample(files,delayMs));
  const metrics={};
  for(const k of ['shellMs','coldToLocalDecisionMs','tapToLocalDecisionMs','tapToCompleteMs','coldToCompleteMs']) {
    const v=samples.map(s=>s[k]); metrics[k]={p50Ms:+pct(v,.5).toFixed(3),p95Ms:+pct(v,.95).toFixed(3)};
  }
  console.log(JSON.stringify({environment:'offline native Page logic in Node VM; not physical cold launch',node:process.version,
    scope:METRIC_ORIGIN,fixture:{garments:48,visits:72,delayMs,n},metrics,requests:[...new Set(samples.map(s=>s.requests))],
    beforeOnReady:{moduleEvaluations:samples[0].ioBeforeReady[0],storageReads:samples[0].ioBeforeReady[1],weatherRequests:samples[0].ioBeforeReady[2]}},null,2));
}
module.exports={preload,scene,hourly};
if(require.main===module) main().catch(e=>{console.error(e);process.exitCode=1;});
