#!/usr/bin/env node
'use strict'
// QA-only. No dependency, external request, app telemetry, credentials, device or user data.
const fs=require('node:fs'), path=require('node:path'), vm=require('node:vm'), crypto=require('node:crypto')
const {performance}=require('node:perf_hooks'), assert=require('node:assert/strict')
const root=path.resolve(process.argv[2]||'miniprogram'), reps=Number(process.argv[3]||20), delay=Number(process.argv[4]||180)
assert.ok(Number.isInteger(reps)&&reps>=1&&reps<=200 && Number.isFinite(delay)&&delay>=1&&delay<=10000)
const read=p=>fs.readFileSync(path.join(root,p),'utf8')
const manifest=JSON.parse(read('app.json')), home=manifest.pages[0], wxml=read(home+'.wxml')
assert.match(wxml,/bindtap="decideDay"/,'update this runner if the actual entry action changes')
const strict=process.argv.includes('--expect-nonblocking')
const hash=crypto.createHash('sha256')
for(const p of ['app.json','app.js',home+'.js',home+'.wxml',...fs.readdirSync(path.join(root,'lib')).filter(x=>x.endsWith('.js')).sort().map(x=>'lib/'+x)]) hash.update(p).update('\0').update(read(p)).update('\0')
const codehash=hash.digest('hex'), sleep=ms=>new Promise(r=>setTimeout(r,ms))
const city={name:'济南',latitude:36.67,longitude:117,timezone:'Asia/Shanghai',id:1}
const fixtures={
 'tomorrow-wardrobe:city:v1':city,
 'tomorrow-wardrobe.native.v1':{version:1,garments:['上衣','下装','鞋履'].map((category,i)=>({id:'g'+i,name:'合成'+category, category,color:'黑色',warmth:'适中'}))},
 'tomorrow-wardrobe.choices.v1':{version:1,entries:['food','play'].map((kind,i)=>({id:'c'+i,kind,city:'济南',district:'历下区',mall:'万象城',venue:i?'合成展馆':'合成餐厅',detail:i?'看展':'砂锅鱼',rating:'liked',visitedAt:1760000000000}))}
}
const now=Date.now(), H=3600000, first=Math.floor(now/H)*H-12*H
const hourly={time:Array.from({length:60},(_,i)=>(first+i*H)/1000)}
for(const [k,v] of Object.entries({apparent_temperature:22,precipitation_probability:10,precipitation:0,wind_speed_10m:8,wind_gusts_10m:16})) hourly[k]=hourly.time.map(()=>v)
const payload={statusCode:200,data:{timezone:'Asia/Shanghai',hourly}}
function session(kind) {
 let violations=[]; let def,app,ctx, current, pending=0,requests=0,responses=0,reads=0, answer
 const files=new Map(), memory=new Map(kind==='empty'?[]:Object.entries(structuredClone(fixtures)))
 const trace={}; let begin,tap, mode=kind
 const wx={getStorageSync(k){reads++;return structuredClone(memory.get(k)??'')},
   setStorageSync(k,v){memory.set(k,structuredClone(v))}, removeStorageSync(k){memory.delete(k)},
   getStorage({key,success,fail}){const v=memory.get(key);queueMicrotask(()=> v===undefined ? fail?.({errMsg:'missing'}) : success?.({data:structuredClone(v)}))},
   request(o){assert.equal(o.url,'https://api.open-meteo.com/v1/forecast');pending++;requests++
     setTimeout(()=>{pending--; responses++; if(mode==='offline')o.fail({errMsg:'request:fail'});else o.success(structuredClone(payload))},delay);return {abort(){}} },
   nextTick(cb){setImmediate(cb)}, pageScrollTo(){}, showToast(){}, getSetting({success}){success({authSetting:{}})}
 }
 const realm={wx,App(o){app=o},getApp(){return app},Page(o){def=o}, Date,Intl, console,setTimeout,clearTimeout,setInterval,clearInterval,queueMicrotask,performance}
 ctx=vm.createContext(realm)
 function mod(rel){
   if(!rel.endsWith('.js'))rel+='.js'
   if(files.has(rel))return files.get(rel).exports
   const m={exports:{}};files.set(rel,m)
   const load=x=>{assert.ok(x.startsWith('.'));return mod(path.posix.normalize(path.posix.join(path.posix.dirname(rel),x)))}
   vm.runInContext('(function(require,module,exports){'+read(rel)+'\n})',ctx,{filename:rel})(load,m,m.exports);return m.exports
 }
 function init(){
   const o={scene:1001,path:home,query:{}}
   mod('app.js');app.onLaunch?.(o);app.onShow?.(o);mod(home)
   current={...def,data:structuredClone(def.data),setData(next,cb){Object.assign(this.data,next);sample(Object.hasOwn(next,'dayResult'));cb?.()}}
   return current
 }
 function sample(published=false){
   if(!current)return
   const state=current.data, keys=(state.dayResult?.items||[]).map(it=>it.key)
   const t=performance.now()
   if(state.weatherStatus==='ready' && trace.forecastReadyAbs===undefined)trace.forecastReadyAbs=t-begin
   if(published && tap!=null && keys.includes('food')&&keys.includes('play')&&trace.localPlacesAfterTap===undefined) {
     trace.localPlacesAfterTap=t-tap
     trace.e2eLocalLogic=t-begin
     trace.localBeforeWeather=state.weatherStatus!=='ready'
     trace.localBeforeFirstTransportResponse=responses===0
   }
   if(published && tap!=null && state.dayResult && !state.dayBusy && trace.resultAfterTap===undefined)trace.resultAfterTap=t-tap
   if(published && keys.includes('clothes') && state.weatherStatus!=='ready')violations.push('Outfit claimed without current forecast')
   if(published && keys.length)answer=state.dayResult
 }
 async function run(warm){
   Object.keys(trace).forEach(k=>delete trace[k]);answer=undefined;tap=null
   const requestStart=requests,readStart=reads
   begin=performance.now()
   if(!warm){const p=init();p.onLoad?.({});p.onShow?.();p.onReady?.()}else{current.onHide?.();app.onHide?.();app.onShow?.({scene:1001,path:home,query:{}});current.onShow?.()}
   trace.entryHandlersReturned=performance.now()-begin;trace.tapHandlerCallable=!current.data.dayBusy && typeof current.decideDay==='function'
   assert.equal(trace.tapHandlerCallable,true)
   tap=performance.now()
   const op=Promise.resolve(current.decideDay())
   sample()
   await op
   await new Promise(r=>setImmediate(r))
   const end=performance.now()+delay*2+1500
   let stable=0
   while(stable<2){
     sample()
     const s=current.data
     const ready=kind==='empty' ? s.dayResult!=null : mode==='offline' ? s.weatherStatus==='weather_unavailable' && answer : s.weatherStatus==='ready' && answer && answer.items.some(x=>x.key==='clothes')
     if(ready&&pending===0)stable++;else stable=0
     if(performance.now()>end)throw new Error('Entry failed eventual evidence check '+JSON.stringify({kind,warm,weather:s.weatherStatus,answer,busy:s.dayBusy}))
     if(stable<2)await sleep(5)
   }
   const state=current.data
   if(kind==='empty'){assert.ok(!state.dayResult.items.length);assert.equal(requests,0)}
   else {
     const items=Object.fromEntries(answer.items.map(i=>[i.key,i.title]))
     assert.equal(items.food,'合成餐厅');assert.equal(items.play,'合成展馆')
     if(mode==='offline')assert.equal(items.clothes,undefined)
     else assert.ok(items.clothes)
   }
   assert.deepEqual(violations,[])
   assert.ok(trace.resultAfterTap!==undefined)
   return {...trace,requests:requests-requestStart,storageReads:reads-readStart}
 }
 return {run,exit(){current?.onUnload?.()}}
}
const summary=rows=>{
 const out={n:rows.length}
 for(const key of Object.keys(rows[0])){
   if(typeof rows[0][key]==='boolean'){out[key]={true:rows.filter(x=>x[key]).length,false:rows.filter(x=>x[key]===false).length}; continue}
   const ns=rows.map(x=>x[key]).filter(Number.isFinite).sort((a,b)=>a-b)
   const q=p=>Number(ns[Math.ceil(ns.length*p)-1].toFixed(2))
   out[key]={n:ns.length,p50:q(.5),p90:q(.9),p95:q(.95),min:q(1/ns.length),max:q(1)}
 }
 return out
}
;(async()=>{
 const rows={coldKnownCity:[],warmSamePage:[],offlineKnownCity:[],noCityNoHistory:[]}
 for(let i=0;i<reps;i++){
   const online=session('online')
   rows.coldKnownCity.push(await online.run(false))
   rows.warmSamePage.push(await online.run(true));online.exit()
   for(const [key,mode] of [['offlineKnownCity','offline'],['noCityNoHistory','empty']]){
     const s=session(mode);rows[key].push(await s.run(false));s.exit()
   }
 }
 const checks={singleColdRequest:['coldKnownCity','offlineKnownCity'].every(k=>rows[k].every(x=>x.requests===1)),coldLocalBeforeTransport:['coldKnownCity','offlineKnownCity'].every(k=>rows[k].every(x=>x.localBeforeFirstTransportResponse===true)),warmNoRequest:rows.warmSamePage.every(x=>x.requests===0),emptyNoRequest:rows.noCityNoHistory.every(x=>x.requests===0)}
 console.log(JSON.stringify({scheme:1,checks,codehash,node:process.version,samplesPerPath:reps,syntheticTransportDelayMs:delay,platform:process.platform,units:'ms except counts and bools',measures:'real Page/App/library handlers in fresh Node VM with immediate setData, fixed offline transport and synthetic wx. Entry starts before app/page evaluation; tap immediately after onShow/onReady; warm = same Page, no package download. No native first paint or physical-device launch is measured.',results:Object.fromEntries(Object.entries(rows).map(([k,v])=>[k,summary(v)])),raw:rows},null,2))
 if(strict && Object.values(checks).includes(false)){console.error('Nonblocking invariants failed:',checks);process.exitCode=1}
})().catch(e=>{console.error(e);process.exitCode=1})
