'use strict';
(() => {
 const $ = id => document.getElementById(id), E = window.WardrobeEngine, P = window.WardrobePhoto, W = window.WardrobeWeather, F = window.WardrobeWeatherFlow, S = window.WardrobeStylist, C = window.WardrobeCutout;
 const cat={top:'上衣',bottom:'下装',dress:'连衣裙',outer:'外套',shoes:'鞋'};
 const styles={casual:'日常',smart:'通勤',formal:'正式',sport:'运动'};
 const warm={light:'薄',medium:'适中',heavy:'厚'};
 const palette={'黑色':'#292b2a','白色':'#fffaf2','灰色':'#959a9b','米色':'#d6bd96','棕色':'#8a5e44','红色':'#ad483e','粉色':'#c798a4','橙色':'#c7773a','黄色':'#d5b660','绿色':'#68846e','蓝色':'#637f9c','紫色':'#8a7799'};
 const dataPhoto=/^data:image\/(?:jpeg|png|webp);base64,[a-zA-Z0-9+/=]+$/;
 const state={items:[],looks:[],place:null,weather:null,demo:false,rec:null,edit:null,preview:'',photoBusy:false,preference:'',lastAuto:null,weatherBusy:false,page:'tomorrow',edits:[],styling:false,models:{text:false,vision:false},modelMode:true,modelModeReady:false,visionBusy:false};
 const cutouts=new Map();
 let db, busySave=false, photos=0, weatherRev=0, searchRev=0, toastTimer, weatherTimer;
 const make=(tag,label,css)=>{const n=document.createElement(tag);if(label!=null)n.textContent=label;if(css)n.className=css;return n;};
 const button=(label,fn,cls='secondary')=>{const b=make('button',label,cls);b.type='button';b.addEventListener('click',fn);return b;};
 const msg=(label)=>{const t=$('toast');t.textContent=label;t.hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.hidden=true,4300);};
 const issue=(label)=>{const n=$('recommend-status');n.textContent=label;n.hidden=!label;};
 const uid=()=>globalThis.crypto.randomUUID?.()||Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
 function openDb(){
  return new Promise((resolve,reject)=>{const r=indexedDB.open('tomorrow-wardrobe-v1',1);
   r.onupgradeneeded=()=>{const d=r.result;d.createObjectStore('items',{keyPath:'id'});d.createObjectStore('looks',{keyPath:'id'});d.createObjectStore('settings');};
   r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);r.onblocked=()=>reject(new Error('请关闭其他衣橱页面再重试。'));
  });
 }
 function read(store,key){
  return new Promise((resolve,reject)=>{const s=db.transaction(store).objectStore(store),r=key===undefined?s.getAll():s.get(key);
   r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
 }
 function write(stores,fn){
  if(!db)return Promise.reject(new Error('当前浏览器未开放本机存储。'));
  return new Promise((resolve,reject)=>{const t=db.transaction(stores,'readwrite');
   t.oncomplete=resolve;t.onabort=t.onerror=()=>reject(t.error||new Error('本机保存失败。'));
   try{fn(name=>t.objectStore(name));}catch(e){t.abort();reject(e);}
  });
 }
 const put=(store,value,key)=>write([store],s=>key===undefined?s(store).put(value):s(store).put(value,key));
 const remove=(store,key)=>write([store],s=>s(store).delete(key));
 const localZone=()=>Intl.DateTimeFormat().resolvedOptions().timeZone;
 const dateInZone=(zone,offset=1)=>F.dateInZone(zone&&zone!=='auto'?zone:localZone(),offset);
 const flow=F.create({forecast:(p,r)=>W.forecast(p,r),
   save:record=>db?put('settings',record,'forecast'):undefined
 });
 const pages=['tomorrow','closet','journal','settings'];
 function selectPage(){
  const page=pages.includes(location.hash.slice(1))?location.hash.slice(1):'tomorrow';
  state.page=page;
  for(const name of pages)$(name).hidden=name!==page;
  for(const link of document.querySelectorAll('.dock a'))if(link.hash==='#'+page)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');
  if(page==='tomorrow'){restoreTomorrow();ensureWeather();}
  window.scrollTo(0,0);
 }
 function go(page){if(location.hash==='#'+page)selectPage();else location.hash=page;}
 window.addEventListener('hashchange',selectPage);
 function openEditor(){if(state.demo)exitDemo();go('closet');$('editor').open=true;requestAnimationFrame(()=>$('editor').scrollIntoView({block:'nearest'}));}
 $('start-closet').addEventListener('click',e=>{e.preventDefault();openEditor();});
 $('add-garment').addEventListener('click',openEditor);
 function showWeatherOptions(){go('tomorrow');$('weather-settings').open=true;requestAnimationFrame(()=>$('weather-settings').scrollIntoView({block:'nearest'}));}
 $('location-open').addEventListener('click',showWeatherOptions);
 $('open-weather-from-settings').addEventListener('click',showWeatherOptions);
 const demoItems=[
 ['t1','奶油色针织','top','米色','smart','medium'],['t2','白色棉T','top','白色','casual','light'],['t3','藏蓝运动长袖','top','蓝色','sport','medium'],
 ['b1','深灰直筒裤','bottom','灰色','smart','medium'],['b2','蓝色牛仔裤','bottom','蓝色','casual','medium'],['b3','黑色运动裤','bottom','黑色','sport','medium'],
 ['d1','绿色针织连衣裙','dress','绿色','smart','medium'],['o1','米色短风衣','outer','米色','smart','medium'],['o2','棕色厚外套','outer','棕色','casual','heavy'],
 ['s1','棕色平底乐福鞋','shoes','棕色','smart','medium'],['s2','白色运动鞋','shoes','白色','sport','light'],['s3','黑色高跟鞋','shoes','黑色','formal','light']
 ].map(([id,name,category,color,style,warmth],i)=>({id:'demo-'+id,name,category,color,style,warmth,demoAsset:i+1,available:true,heel:category==='shoes'?(id==='s3'?'high':'flat'):'',waterproof:false}));
 const visibleItems=()=>state.demo?demoItems:state.items;
 const lines={
  top:"M27 21 42 14c2 8 14 8 16 0l16 7 11 20-13 8-4-8v36H32V41l-4 8-13-8z",
  dress:"M39 14h8c1 7 5 7 6 0h8l6 20-8 15 16 33c-15 5-34 5-50 0l16-33-8-15z",
  outer:"M36 14 20 23 11 69l14 4 8-30-1 41h36l-1-41 8 30 14-4-9-46-16-9-14 19z M36 14l14 19 14-19M50 33v51",
  bottom:"M33 13h34l6 77H57L50 46l-7 44H27z M33 21h34",
  shoes:"M23 61c6 0 12 3 21 0l10-21c6 4 9 8 13 13 5 8 17 8 21 15 2 3 0 8-3 9H24c-8 0-10-11-1-16z M18 72h69"
 };
 function portrait(item,stage=false){
  const fig=make('div',null,'item-photo');
  if(item.demoAsset){
   const im=make('img');im.alt=item.name+'（示例图）';im.loading=stage?'eager':'lazy';im.src='./assets/demo-'+item.demoAsset+'.webp';fig.classList.add('demo-photo');fig.append(im);
  }else if(item.photo&&dataPhoto.test(item.photo)){
   const im=make('img');im.alt=item.name;im.loading=stage?'eager':'lazy';im.src=item.photo;fig.append(im);
   if(stage&&C){
    const key=item.id+'|'+item.modified;
    if(!cutouts.has(key)){
     if(cutouts.size>50)cutouts.delete(cutouts.keys().next().value);
     cutouts.set(key,Promise.resolve(C.fromPhoto(item.photo)).catch(()=>null));
    }
    cutouts.get(key).then(src=>{if(src&&dataPhoto.test(src)&&im.isConnected){im.src=src;fig.classList.add('is-cutout');}});
   }
  } else {
   const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),path=document.createElementNS(svg.namespaceURI,'path');
   svg.setAttribute('viewBox','0 0 100 100');svg.setAttribute('aria-hidden','true');
   path.setAttribute('d',lines[item.category]||lines.top);path.setAttribute('fill',palette[item.color]||'#aa8982');
   path.setAttribute('stroke','#67524b');path.setAttribute('stroke-opacity','.55');path.setAttribute('stroke-width','1.3');
   path.setAttribute('stroke-linejoin','round');svg.append(path);fig.append(svg);
   if(palette[item.color])fig.style.backgroundColor=palette[item.color]+'24';
  }
  return fig;
 }
 function tile(item,controls){
  const a=make('article',null,'item');a.append(portrait(item),make('strong',item.name),make('small',[cat[item.category],item.color,styles[item.style],warm[item.warmth],item.available===false?'暂不可穿':''].filter(Boolean).join(' · ')));if(controls)a.append(controls);return a;
 }
 const coverage=()=>{const cs=new Set(visibleItems().filter(i=>i.available!==false).map(i=>i.category));return cs.has('shoes')&&(cs.has('dress')||cs.has('top')&&cs.has('bottom'));};
 function homeState(){
  const n=visibleItems().length, ready=coverage(), showing=!!state.rec;
  $('home-empty').hidden=showing;
  $('home-intro').textContent=state.demo?'示例衣橱预览，不更改你的资料。':'从你已经拥有的衣服里，搭一套刚刚好。';
  $('quick-top').parentElement.hidden=!ready&&!state.demo;
  $('stylist-input').placeholder=n?'比如：换成平底鞋，其他别动':'比如：先试一套，或帮我拍件衣服';
 for(const q of document.querySelectorAll('.stylist-chips'))q.hidden=!n;
  const text=n?(ready?'先设置常用城市，天气和搭配之后都会自动准备。':'再添几件可穿的上衣、下装或连衣裙，以及一双鞋。'):'拍下常穿的几件和一双鞋，明日的搭配就有了起点。';
  $('feature-title').textContent=ready?(state.weather?'给熟悉的衣服，换个搭法。':'衣橱已就绪。'):'把喜欢的衣服，搭出新鲜感。';
  $('feature-text').textContent=state.weather&&ready?'从已入柜的单品里准备一套明日搭配。':text;
  const link=$('start-closet');link.textContent=ready&&!state.weather?'选择常用城市 ↗':n?'整理我的衣橱 ↗':'拍下第一件 ↗';
 }
 $('start-closet').addEventListener('click',e=>{
  if(coverage()&&!state.weather){e.preventDefault();e.stopImmediatePropagation();showWeatherOptions();}
 },true);
 function renderItems(){
  const f=$('filter').value,search=$('closet-search').value.trim().toLocaleLowerCase(),list=$('items'),items=visibleItems();
  $('closet-count').textContent=items.length+' 件'+(state.demo?' · 示例':'');
  $('closet-tools').hidden=!items.length;
  list.replaceChildren();
  const visible=items.filter(i=>(!f||i.category===f)&&[i.name,i.color,i.material,cat[i.category]].some(x=>x&&x.toLocaleLowerCase().includes(search)));
  if(!visible.length)list.append(make('p',items.length?'没找到符合这个筛选的单品。':'先拍一件最常穿的，再慢慢把衣橱装满。','empty'));
  visible.forEach(i=>{
   let controls=null;
   if(!state.demo){
    controls=make('div',null,'actions');
    const toggle=button(i.available===false?'恢复可穿':'暂不穿',async()=>{
     const changed={...i,available:i.available===false,modified:Date.now()};
     try{await put('items',changed);state.items=state.items.map(x=>x.id===i.id?changed:x);invalidate();renderItems();restoreTomorrow();msg(changed.available?'已恢复可穿。':'暂时不参与搭配。');}
     catch{msg('未能更新单品。');}
    },'text-btn availability');
    controls.append(button('编辑',()=>edit(i),'text-btn'),toggle);
   }
   list.append(tile(i,controls));
  });
  homeState();
 }
 function tomorrowDate(){
  return dateInZone(state.weather?.timezone||state.place?.timezone);
 }
 function refreshOutfit(){
  const r=state.rec,n=$('result');n.hidden=!r;homeState();
  if(!r)return;
  $('outfit-title').textContent=r.saved?'明天这套已留好':r.result.complete?'明日这一套':'可以先从这几件开始';
  $('result-kicker').textContent=r.saved?'YOUR SAVED LOOK':'YOUR LOOK';
  $('look-badge').textContent=state.demo?'示例衣橱':'已留好';
  $('look-badge').hidden=!r.saved&&!state.demo;
  $('reason').textContent=r.result.reason||'';
  $('warnings').replaceChildren(...(r.result.warnings||[]).map(v=>make('li',v)));
  const grid=$('look'), colours=$('studio-palette'),strip=$('studio-strip');
  const all=r.result.items;
  grid.dataset.dress=String(all.some(i=>i.category==='dress'));
  grid.dataset.outer=String(all.some(i=>i.category==='outer'));
  grid.dataset.count=String(all.length);
  grid.replaceChildren();strip.replaceChildren();colours.replaceChildren();
  for(const i of all){
   const b=button('',()=>openSwap(i),'studio-piece');
   b.dataset.slot=i.category;b.setAttribute('aria-label','只换这件：'+i.name);
   b.append(portrait(i,true),make('span',cat[i.category]||'单品','studio-label'));
   grid.append(b);
   const name=make('span',i.name,'studio-tag');strip.append(name);
   const hue=palette[i.color];
   if(hue){const d=make('span',null,'studio-swatch');d.style.backgroundColor=hue;d.title=i.color;d.setAttribute('aria-label',i.color);colours.append(d);}
  }
  if(r.saved&&r.entry&&all.length<r.entry.ids.length){
   const names=r.entry.names.filter((_,i)=>!all.some(x=>x.id===r.entry.ids[i]));
   for(const name of names)strip.append(make('span',name+'（已不在衣橱）','studio-tag'));
  }
  $('undo-look').hidden=!state.edits.length;

  $('save-look').hidden=state.demo||!r.result.complete||r.saved;
  $('share-look').hidden=state.demo||!r.result.complete;
 }
 function invalidate(){state.rec=null;state.lastAuto=null;state.edits=[];refreshOutfit();}
 function showSaved(){
  if(state.demo||state.rec)return false;
  const entry=state.looks.find(x=>x.date===tomorrowDate());
  if(!entry)return false;
  const items=entry.ids.map(id=>state.items.find(i=>i.id===id)).filter(Boolean);
  state.rec={saved:true,entry,result:{items,complete:true,reason:'这套搭配已经保存。想换个感觉，可以再搭一套。',warnings:items.some(x=>x.available===false)?['有一件单品目前标记为暂不可穿。']:[]}};
  refreshOutfit();return true;
 }
 function restoreTomorrow(){
  if(state.rec&&state.rec.entry&&state.rec.entry.date!==tomorrowDate())invalidate();
  if(state.rec&&!state.rec.saved&&state.rec.context?.date&&state.rec.context.date!==tomorrowDate()&&!state.demo)invalidate();
  if(showSaved())return;
  if((!state.rec||state.rec.auto&&state.rec.context&&['temp','low','high','rain','wind'].some(key=>state.rec.context[key]!==state.weather?.[key]))&&!state.demo&&state.weather&&coverage()&&state.weather.date===tomorrowDate())compute(true,{silent:true});
 }
 function depictWeather(w, cached){
  const wrapped=make('div',null,'weather-card');const mark=make('span',placeLabel(state.place)+' · 明日');
  const stats=[Math.round(w.low)+'–'+Math.round(w.high)+'° 体感','雨 '+Math.round(w.rain)+'%','风 '+Math.round(w.wind)+' km/h'];
  const a=make('a','Open-Meteo');a.href='https://open-meteo.com/';a.target='_blank';a.rel='noopener noreferrer';mark.append(' · ',a);
  wrapped.append(mark,make('strong',stats.join('  /  ')));
  if(cached.stale)wrapped.append(make('span','暂用 '+new Date(cached.fetchedAt).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})+' 的预报'));
  $('weather-result').replaceChildren(wrapped);
 }
 function absentWeather(label){
  $('weather-result').replaceChildren(make('span','明日天气','weather-idle'),make('strong',label));
 }
 function hours(){
  const a=$('start').value.split(':').map(Number),b=$('end').value.split(':').map(Number);
  if(!$('start').value||!$('end').value||a[0]*60+a[1]>b[0]*60+b[1])throw Error('请填写同一天内有效的出门与结束时间。');
  return {start:a[0],end:Math.min(23,b[0]+(b[1]>0?1:0))};
 }
 const placeLabel=p=>p?[p.name,p.admin,p.country].filter((x,i,a)=>x&&a.indexOf(x)===i).join(' · '):'';
 async function ensureWeather(force=false){
  if(!state.place||state.demo)return;
  const seq=++weatherRev,place=state.place;
  state.weatherBusy=true;
  if(!state.weather)absentWeather('正在准备明日天气');
  $('location-open').textContent='城市设置';
  try{
   const cached=await flow.refresh(place,hours(),{force});if(seq!==weatherRev)return;
   state.weather=cached.weather;depictWeather(state.weather,cached);
   $('weather-status').textContent=cached.stale?'暂时连不上天气服务，已注明上次预报时间。':'';
   if($('weather-settings').open&&document.activeElement?.closest('#city-options'))$('weather-settings').open=false;
   homeState();restoreTomorrow();
  }catch(e){
   if(seq!==weatherRev||e?.name==='AbortError')return;
   state.weather=null;absentWeather('天气暂时未更新');$('weather-status').textContent='连不上天气服务，稍后会自动重试。';
   if(state.rec&&!state.rec.saved)invalidate();
  }finally{if(seq===weatherRev)state.weatherBusy=false;}
 }
 function updatePlace(place){
  searchRev++;weatherRev++;flow.clear();state.place=place;state.weather=null;invalidate();
  $('city').value=place.name;$('saved-city').textContent='当前：'+placeLabel(place);
  $('city-options').replaceChildren();$('weather-settings').open=false;issue('');
  if(db){put('settings',place,'place').catch(()=>msg('城市已使用，但这次未能记住。'));}
  return ensureWeather();
 }
 $('weather-form').addEventListener('submit',async e=>{
  e.preventDefault();const query=$('city').value.trim();if(!query)return;
  const seq=++searchRev;$('city-options').replaceChildren();$('weather-status').textContent='正在查城市…';
  try{
   const places=await W.searchCity(query);if(seq!==searchRev)return;
   if(!places.length){$('weather-status').textContent='没找到这座城市，试试拼音。';return;}
   $('weather-status').textContent='选择相符的城市，之后不用再选。';
   for(const p of places)$('city-options').append(button(placeLabel(p),()=>updatePlace(p),'secondary city-choice'));
  }catch(e){if(seq===searchRev)$('weather-status').textContent=e.message;}
 });
 if(window.isSecureContext&&navigator.geolocation){
  $('use-location').hidden=false;
  $('use-location').addEventListener('click',()=>{
   if($('use-location').disabled)return;
   $('use-location').disabled=true;$('weather-status').textContent='正在定位…';
   const seq=++searchRev;
   navigator.geolocation.getCurrentPosition(pos=>{
    $('use-location').disabled=false;if(seq!==searchRev)return;
    updatePlace({name:'当前位置',latitude:+pos.coords.latitude.toFixed(3),longitude:+pos.coords.longitude.toFixed(3),timezone:'auto'});
   },()=>{$('use-location').disabled=false;if(seq===searchRev)$('weather-status').textContent='没有取得位置。选一次常用城市就好。';},{enableHighAccuracy:false,timeout:8000,maximumAge:1800000});
  });
 }
 for(const id of ['start','end'])$(id).addEventListener('change',()=>{
  try{hours();}
  catch(e){$('weather-status').textContent=e.message;return;}
  if(db)put('settings',{start:$('start').value,end:$('end').value},'hours').catch(()=>{});
  if(!state.place)return;
  weatherRev++;flow.clear();state.weather=null;invalidate();ensureWeather();
 });
 function compute(quick,{silent=false}={}){
  let w=state.demo?demoWeather():state.weather;
  if(!visibleItems().length||!w)return;
  const context={...w,text:'',occasion:'daily',mood:'calm',preference:state.preference};
  const opts={feedback:state.demo?[]:state.looks.filter(x=>x.feedback).slice(0,12).reverse().map(x=>({kind:x.feedback,temp:x.temp}))};
  const result=E.recommend(visibleItems(),context,opts);state.rec={context,opts,result,auto:silent};
  issue(state.demo?'示例穿搭，不会写入你的记录。':'');refreshOutfit();
  if(!silent){$('result').focus({preventScroll:true});$('result').scrollIntoView({block:'nearest'});}
 }
 document.addEventListener('visibilitychange',()=>{if(!document.hidden){restoreTomorrow();ensureWeather();}});
 window.addEventListener('online',()=>ensureWeather());
 weatherTimer=setInterval(()=>{if(!document.hidden){restoreTomorrow();ensureWeather();}},15*60*1000);
 function demoWeather(){
  const timezone=localZone();return {temp:15,low:11,high:20,rain:15,wind:13,date:dateInZone(timezone),timezone,label:'示例天气'};
 }
 function reply(text,next=[]){
  $('stylist-reply').textContent=text;
  const choices=$('stylist-next');choices.hidden=!next.length;
  choices.replaceChildren(...next.map(([label,act])=>button(label,act,'secondary')));
 }
 function applyLook(next,{remember=true}={}){
  if(remember&&state.rec)state.edits=[...state.edits.slice(-11),state.rec];
  state.rec=next;refreshOutfit();
 }
 async function modelCall(path,payload,photo=false){
  const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),photo?48000:33000);
  const headers={'Content-Type':'application/json','X-Wardrobe-Client':'wardrobe-v1'};
  if(photo)headers['X-Wardrobe-Photo-Consent']='this-photo';
  try{
   const res=await fetch('/api/model/'+path,{method:'POST',headers,body:JSON.stringify(payload),signal:controller.signal,cache:'no-store',credentials:'same-origin'});
   if(!res.ok)throw Error('模型暂时没有响应。');
   const doc=await res.json();
   if(!doc?.result||typeof doc.result!=='object'||Array.isArray(doc.result))throw Error('模型结果未通过校验。');
   return doc.result;
  }finally{clearTimeout(timer);}
 }
 function modelStatus(text){
  const el=$('model-indicator');el.textContent=text;el.hidden=!text;
 }
 function refreshModelControls(){
  const s=state.models;
  $('model-config-status').textContent=s.text||s.vision?'服务端已配置：语言 '+(s.text?'开':'关')+' · 视觉 '+(s.vision?'开':'关')+'。':'未配置模型，使用本机规则。';
  $('language-switch-row').hidden=!s.text||!state.modelModeReady;$('use-language-model').checked=state.modelMode;
  $('vision-opt-in').hidden=!s.vision;
  $('vision-tools').hidden=!s.vision||!/^data:image\/jpeg;base64,/i.test(state.preview);
 }
 async function loadModelSettings(){
  try{
   const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),3000);
   let ret;
   try{ret=await fetch('/api/model/capabilities',{cache:'no-store',credentials:'same-origin',signal:ctrl.signal});}
   finally{clearTimeout(timer);}
   if(ret?.ok){const answer=await ret.json();state.models={text:answer.text===true,vision:answer.vision===true};}
  }catch{/* Config lookup never blocks offline UI. */}
  refreshModelControls();
 }
 const modelPrefKey='wardrobe-text-model-v1';
 const fastModelPref=()=>{try{return localStorage.getItem(modelPrefKey);}catch{return null;}};
 $('use-language-model').addEventListener('change',async()=>{
  state.modelMode=$('use-language-model').checked;state.modelModeReady=true;
  try{localStorage.setItem(modelPrefKey,state.modelMode?'on':'off');}catch{}
  if(db)try{await put('settings',state.modelMode,'modelMode');}catch{}
  modelStatus(state.modelMode?'语言模型会参与下次理解。':'这台设备改用本机规则。');
 });
 function keepOnly(text){
  return /其他|其它|其余|剩下|别的/.test(text)&&/别动|不动|别改|不改|不换|别换|照旧|原样|不变|保留|一样|不调整|都留/.test(text);
 }
 function administrative(text){
  return /保存|存到|存进|留作|留好|删|清空|发给|告诉她|发微信|分享|撤回|换回来|不要记|别记/i.test(text);
 }
 function mentionedSlots(text){
  const aliases={shoes:/鞋|脚下|脚上|踮脚|累脚|跟脚/,outer:/外套|外搭|外面那层|风衣|大衣|夹克/,
    top:/上衣|上半身|衬衫|毛衣|针织衫|打底|T恤/i,bottom:/下装|下半身|裤/ ,dress:/连衣裙|裙装|裙子/};
  return Object.keys(aliases).filter(key=>aliases[key].test(text));
 }
 async function delegatedPlan(text,local,original){
  if(!state.models.text||!state.modelMode||!state.modelModeReady||administrative(text))return local;
  const prior=original?.context||{},outfit=(original?.result.items||[]).map(({category,name,color,style,warmth,heel})=>{
   const item={category};
   if(typeof name==='string'&&!/[<>]|:\/\/|\bwww\./i.test(name)&&!/[\p{Cc}\p{Cf}]/u.test(name))item.name=name.slice(0,78);
   if(Object.hasOwn(palette,color))item.color=color;
   if(Object.hasOwn(styles,style))item.style=style;
   if(Object.hasOwn(warm,warmth))item.warmth=warmth;
   if(['flat','low','high'].includes(heel))item.heel=heel;
   return item;
  });
  try{
   const ai=await modelCall('intent',{text,prior:{text:(prior.text||'').slice(0,320),occasion:prior.occasion||'daily',mood:prior.mood||'calm'},outfit});
   if(!['recommend','swap','clarify'].includes(ai.kind))throw Error('bad intent');
   modelStatus('语言模型理解 · 本机核对搭配');
   if(ai.kind==='clarify')return local.kind==='swap'&&local.category?local:{kind:'help',reply:ai.reason||ai.text||'你想只换一件，还是把整套重新搭？'};
   const forced=local.kind==='swap'&&local.category;
   if(forced&&(ai.kind!=='swap'||ai.category!==local.category)){modelStatus('模型建议的范围不同 · 只按你指定的单品调整');return local;}
   const keep=Boolean(forced||local.keep||keepOnly(text)||ai.keep);
   const kind=forced?'swap':ai.kind,category=forced?local.category:ai.category;
   if(keep&&kind!=='swap')return {kind:'help',reply:'其他单品会保留。你想换上衣、下装、外套还是鞋？'};
   if(kind==='swap'&&!Object.hasOwn(cat,category))return {kind:'help',reply:'请说要换哪一件，或者直接点那件。'};
   if(kind==='swap'&&!forced&&!mentionedSlots(text).includes(category)){
    modelStatus('模型猜了一个未指定的单品 · 未采用');
    if(local.kind==='recommend'&&!keepOnly(text))return local;
    return {kind:'help',reply:'你想换整套，还是只动某件？我先把原搭配保留。'};
   }
   const asText=[local.text,ai.text].filter((s,i,a)=>typeof s==='string'&&s.trim()&&a.indexOf(s)===i).join('；').slice(0,700);
   const criteria={...ai.criteria,...local.criteria};
   if(criteria.colors&&criteria.avoidColors)criteria.colors=criteria.colors.filter(x=>!criteria.avoidColors.includes(x));
   return {...local,...ai,kind,category,keep,text:asText,criteria,reply:ai.reason,fromModel:true};
  }catch{
   modelStatus('模型暂未返回 · 已切回本机规则');
   return local;
  }
 }
 function contextFor(r,plan){
  const weather=plan?.weather||(state.demo?demoWeather():state.weather);
  if(!weather)return null;
  return {...weather,text:plan?.text??(r?.context?.text||''),occasion:plan?.occasion||r?.context?.occasion||'daily',
    mood:plan?.mood||r?.context?.mood||'calm',preference:state.preference};
 }
 function coreOptions(r){
  return r?.opts||{feedback:state.demo?[]:state.looks.filter(x=>x.feedback).slice(0,12).reverse().map(x=>({kind:x.feedback,temp:x.temp}))};
 }
 function matches(item,current,c={}){
  const levels={light:0,medium:1,heavy:2};
  if(c.heel==='flat'&&!(item.heel==='flat'||!item.heel&&/平底|运动鞋|球鞋|跑鞋|乐福鞋|帆布鞋|板鞋/.test(item.name)))return false;
  if(c.heel==='low'&&!(item.heel==='low'||!item.heel&&/低跟/.test(item.name)))return false;
  if(c.heel==='high'&&!(item.heel==='high'||!item.heel&&/高跟|细跟/.test(item.name)))return false;
  if(c.waterproof===true&&item.waterproof!==true)return false;
  if(c.windproof===true&&item.windproof!==true&&(!/防风|风衣|冲锋衣/.test(item.name)||/不防风/.test(item.name)))return false;
  if(c.trainers===true&&!/运动鞋|跑鞋|训练鞋|健身鞋|球鞋|sneaker|trainer/i.test(item.name))return false;
  if(c.warmthDelta&&Math.sign(levels[item.warmth]-levels[current?.warmth])!==Math.sign(c.warmthDelta))return false;
  if(c.style&&c.style!==item.style)return false;
  if(c.colors?.length&&!c.colors.some(x=>item.color.includes(x)))return false;
  if(c.avoidColors?.some(x=>item.color.includes(x)))return false;
  return true;
 }
 function candidates(current,plan,only=null){
  const r=state.rec,context=contextFor(r,plan);
  if(!r||!context||!current)return [];
  const locks=Object.fromEntries(r.result.items.filter(x=>x.category!==current.category).map(x=>[x.category,x.id]));
  const pool=visibleItems().filter(i=>i.category===current.category&&i.id!==current.id&&i.available!==false&&(!only||i.id===only)&&matches(i,current,plan?.criteria));
  const opts=coreOptions(r);
  return pool.map(i=>{
   const result=E.recommend(visibleItems(),context,{...opts,locks:{...locks,[i.category]:i.id},excludeIds:[current.id],swapCategory:i.category});
   const exact=result.items.length===r.result.items.length&&result.items.some(x=>x.category===i.category&&x.id===i.id)&&Object.entries(locks).every(([key,id])=>result.items.some(x=>x.category===key&&x.id===id));
   return exact?{context,opts,result,item:i,auto:false}:null;
  }).filter(Boolean).sort((a,b)=>b.result.score-a.result.score).slice(0,12);
 }
 function applySwap(choice,current){
  applyLook({...choice,saved:false,entry:null});
  reply('换成了'+choice.item.name+'。其他单品保留，想改回来可以撤回。');
  $('swap-sheet').close();
  const b=Array.from($('look').children).find(x=>x.dataset.slot===current.category);
  if(b){b.dataset.changed='true';b.focus({preventScroll:true});}
 }
 function openSwap(i){
  if(!state.rec)return;
  const sheet=$('swap-sheet'),list=$('swap-list');
  $('swap-title').textContent='换一件'+cat[i.category];
  const results=candidates(i,null);
  $('swap-note').textContent=results.length?'从你已有的衣服里挑一件，其他单品不会动。':'现在没有合适的替代件，原来的搭配不变。';
  list.replaceChildren();
  for(const next of results){
   const b=button('',()=>applySwap(next,i),'swap-choice');
   b.append(portrait(next.item,true),make('strong',next.item.name),make('small',[next.item.color,warm[next.item.warmth]].join(' · ')));
   list.append(b);
  }
  if(!sheet.open)sheet.showModal();
 }
 $('swap-close').addEventListener('click',()=>$('swap-sheet').close());
 $('swap-sheet').addEventListener('click',e=>{if(e.target===$('swap-sheet')){
  const bounds=e.target.getBoundingClientRect();
  if(e.clientX<bounds.left||e.clientX>bounds.right||e.clientY<bounds.top||e.clientY>bounds.bottom)e.target.close();
 }});
 function undo(category){
  const prev=state.edits.at(-1);
  if(!prev){reply('还没有可以撤回的调整。');return;}
  if(category&&state.rec){
   const cur=state.rec.result.items.find(i=>i.category===category);
   const earlier=[...state.edits].reverse().find(r=>r.result.items.some(i=>i.category===category&&i.id!==cur?.id));
   const old=earlier?.result.items.find(i=>i.category===category);
   const choice=cur&&old?candidates(cur,{text:earlier?.context?.text||'',occasion:state.rec.context?.occasion},old.id)[0]:null;
   if(choice){applySwap(choice,cur);return;}
   reply('找不到这件的上一个可用版本，没有动原搭配。');return;
  }
  state.edits.pop();state.rec=prev;refreshOutfit();reply('已恢复到上一步。');
 }
 $('undo-look').addEventListener('click',()=>undo());
 function wholeLook(previous,context,opts,change,pool=visibleItems()){
  const first=E.recommend(pool,context,opts);
  if(!change||!previous||!first.complete)return first;
  const old=previous.result.items.map(i=>i.id);
  if(first.items.some(i=>!old.includes(i.id)))return first;
  const anchor=previous.result.items;
  const attempts=[];
  if(anchor.length>1)for(let i=0;i<anchor.length;i++)for(let j=i+1;j<anchor.length;j++)attempts.push([anchor[i].id,anchor[j].id]);
  attempts.push(...anchor.map(i=>[i.id]));
  for(const excludeIds of attempts){
   const next=E.recommend(pool,context,{...opts,excludeIds});
   if(next.complete&&next.items.some(i=>!old.includes(i.id)))return next;
  }
  return first;
 }
 function hintedPeriod(text){
  const choices=[['早上',/(?:明早|明晨|早上|上午|晨跑)/,{start:7,end:11}],
                 ['下午',/(?:明天下午|下午|午后)/,{start:12,end:17}],
                 ['傍晚到晚上',/(?:明晚|晚上|傍晚|夜里|晚饭)/,{start:17,end:23}]];
  if(/白天.*(?:晚上|明晚|夜里)|从.*到|一整天/.test(text))return null;
  const hits=choices.filter(([,regex])=>regex.test(text));
  return hits.length===1?{label:hits[0][0],range:hits[0][2]}:null;
 }
 async function style(text){
  if(state.styling||typeof text!=='string'||!text.trim())return;
  if(/^(先)?(试(一)?套|看(个|一下)?示例|试试示例)/.test(text)){enterDemo();return;}
  if(/^(想|要|帮我|我想|去)?(拍照|拍件衣服|拍一件|新衣入柜|添加衣服)/.test(text)){openEditor();return;}
  if(/^(明天)?(天气(怎么样|如何|怎样)?|会下雨吗)[？?]?\s*$/.test(text.trim())){
   if(!state.place&&!state.demo){reply('还没记住你常去的城市，选一次就好。');showWeatherOptions();return;}
   if(!state.weather&&!state.demo)await ensureWeather();
   const w=state.demo?demoWeather():state.weather;
   reply(w?(state.demo?'示例天气：':'明天出门：')+'体感 '+Math.round(w.low)+'–'+Math.round(w.high)+'°，降雨 '+w.rain+'%，风 '+Math.round(w.wind)+' km/h。':'这会儿拿不到有效天气，不替你猜。');return;
  }
  let p={...S.plan(text,state.rec?.context||{},state.rec?.result.items||[])};
  modelStatus('');
  if(administrative(text)&&(p.kind==='help'||p.kind==='unknown')){reply(p.reply||'没有改动。保存或撤回需要明确指令。');return;}
  if(p.kind==='undo'){undo(p.category);return;}
  if(p.kind==='save'){
   if(state.demo){reply('这是示例。我不会把不属于你的衣服存进日记。');return;}
   if(!state.rec?.result.complete){reply('先搭出一套再留好。');return;}
   if(state.rec.saved){reply('这套已经留在日记了。');return;}
   saveLook();return;
  }
  state.styling=true;
  try{
   if(!visibleItems().length){reply('我还没见过你的衣服。可以先用示例试搭，或拍下几件常穿的。',[['先试一套',enterDemo],['拍件衣服',openEditor]]);return;}
   if(!state.demo&&!state.place){reply('第一次先告诉我常用城市，以后天气都自动查。',[['选常用城市',showWeatherOptions]]);return;}
   if(!state.demo&&!state.weather)await ensureWeather();
   const r=state.rec;
   p=await delegatedPlan(text,p,r);
   if(state.rec!==r){reply('这会儿搭配已经变化，没有套用旧建议。');return;}
   if(p.kind==='help'||p.kind==='unknown'){reply(p.reply||'可以直接说去哪儿，或者要换哪件。');return;}
   const period=hintedPeriod(text);
   if(period&&!state.demo&&state.weather){
    reply('看看'+period.label+'出门时的天气。');
    try{
     const same=state.place, weather=await W.forecast(same,period.range);
     if(state.place===same&&F.dateInZone(weather.timezone)===weather.date){p.weather=weather;p.period=period.label;}
    }catch{/* Standard validated forecast remains; no invented hourly detail. */}
   }
   if(state.rec!==r){reply('这会儿搭配已经变化，没有套用旧建议。');return;}
   const context=contextFor(r,p);
   if(!context){reply('暂时没有有效天气，原搭配没有改。');return;}
   if(p.kind==='swap'){
    const current=r?.result.items.find(i=>i.category===p.category);
    if(!current){reply(p.reply||'这套里还没有那件，可以说「帮我搭一套」。');return;}
    const options=candidates(current,p);
    if(!options.length){reply('衣橱里没有符合这个要求的'+cat[p.category]+'，我没有动其他衣服。');return;}
    applySwap(options[0],current);return;
   }
   const opts=coreOptions(r),change=p.kind==='recommend'&&/换(一整|整|一)套|换个搭法/.test(text);
   const c=p.criteria||{};
   if(c.warmthDelta===1)context.preference='cold-sensitive';
   if(c.warmthDelta===-1)context.preference='warm-sensitive';
   const pool=visibleItems().filter(i=>
    !(c.avoidColors||[]).some(x=>i.color.includes(x))&&
    (i.category!=='shoes'||matches(i,null,{heel:c.heel,waterproof:c.waterproof,trainers:c.trainers}))&&
    (i.category!=='outer'||matches(i,null,{windproof:c.windproof})));
   let result=wholeLook(r,context,opts,change,pool);
   if(c.colors?.length&&!result.items.some(i=>c.colors.some(x=>i.color.includes(x)))){
    const anchors=pool.filter(i=>c.colors.some(x=>i.color.includes(x))&&i.available!==false).slice(0,16);
    const candidate=anchors.map(i=>E.recommend(pool,context,{...opts,locks:{[i.category]:i.id}})).filter(x=>x.complete).sort((a,b)=>b.score-a.score)[0];
    if(!candidate){reply('衣橱里暂时凑不出包含这个颜色的完整搭配。');return;}
    result=candidate;
   }
   if(r&&(!result.items.length||!result.complete&&r.result.complete)){reply('衣橱暂时凑不齐这个要求，原搭配没有动。');return;}
   if(change&&r&&result.items.every(i=>r.result.items.some(j=>j.id===i.id))){reply('目前没凑出另一套完整搭配。可以只说要换哪一件。');return;}
   applyLook({context,opts,result,auto:false});
   reply(result.complete?(p.period?'按'+p.period+'的体感和你的安排搭好了。':'按你的新安排搭好了。')+'觉得哪件不对，点它就能换。':'先搭出了这些，缺少的单品我在搭配下面标明了。');
  }finally{state.styling=false;}
 }
 $('stylist-form').addEventListener('submit',e=>{e.preventDefault();const fld=$('stylist-input'),value=fld.value.trim();if(value){fld.value='';style(value);}});
 document.querySelectorAll('[data-intent]').forEach(b=>b.addEventListener('click',()=>style(b.dataset.intent)));
 $('quick-top').addEventListener('click',()=>style('换一整套'));
 function exitDemo(){
  state.demo=false;$('trial').hidden=false;$('end-demo').hidden=true;invalidate();issue('');renderItems();restoreTomorrow();ensureWeather();reply('直接说安排，或者点一件衣服换掉。');
 }
 function enterDemo(){
  state.demo=true;$('trial').hidden=true;$('end-demo').hidden=false;invalidate();renderItems();compute(true,{silent:true});
  reply('这是示例。可以试试「换成平底鞋」，不会存进你的衣橱。');
 }
 $('demo').addEventListener('click',enterDemo);
 $('end-demo').addEventListener('click',exitDemo);
 // Keep a separate record of what this photo suggested. Retakes may replace
 // suggestions, but never fields the person touched, even when cleared on purpose.
 const photoFields={'g-name':'','g-cat':'','g-color':'','g-style':'casual','g-warmth':''};
 const photoDraft=new Map(), touchedTags=new Set();
 for(const id of Object.keys(photoFields))for(const event of ['input','change'])
  $(id).addEventListener(event,()=>{touchedTags.add(id);photoDraft.delete(id);});
 function photoTag(id,value){
  const field=$(id), previous=photoDraft.get(id);
  if(!value||touchedTags.has(id)||((state.edit||field.value!==photoFields[id])&&field.value!==previous))return false;
  field.value=value;
  if(field.value!==value)return false;
  photoDraft.set(id,value);return true;
 }
 function clearPhotoTags(){
  for(const [id,val] of photoDraft)if($(id).value===val)$(id).value=photoFields[id];
  photoDraft.clear();shoeFields();
 }
 function preview(value){
  state.preview=value||'';state.visionBusy=false;$('vision-status').textContent='';
  $('vision-scan').disabled=false;refreshModelControls();
  const n=$('preview');n.replaceChildren();n.hidden=!value;
  if(value){const p=make('img');p.alt='入柜照片预览';p.src=value;n.append(p);}
 }
 function stopVision(){
  state.visionBusy=false;$('vision-scan').disabled=false;
 }
 async function loadPhoto(file){
  if(!file)return;
  const consent=$('vision-next').checked&&state.models.vision;
  $('vision-next').checked=false;
  const seq=++photos;stopVision();$('vision-status').textContent='';
  state.photoBusy=true;$('vision-scan').disabled=true;$('photo-status').textContent='正在处理照片…';
  let scan=false;
  try{
   const result=await P.analyze(file);if(seq!==photos)return;
   if(!dataPhoto.test(result.dataUrl)||result.dataUrl.length>700000)throw Error('照片太大，请换一张或先裁剪。');
   clearPhotoTags();preview(result.dataUrl);
   const localColor=photoTag('g-color',result.color);
   $('photo-status').textContent=(localColor?'已自动填写主色：'+result.color+'。':($('g-color').value?'已保留你填写的颜色。':'主色不确定，请核对。'))+
    (state.models.vision?'':' 未接入视觉模型，品类和厚薄可手选，或写个名称让衣橱提取标签。');
   scan=consent;
  }catch(e){if(seq===photos)$('photo-status').textContent=e.message||'读取失败，请换一张照片。';}
  finally{if(seq===photos){state.photoBusy=false;$('vision-scan').disabled=false;}}
  if(scan&&seq===photos)void scanVision();
 }
 for(const id of ['camera','photo'])$(id).addEventListener('change',e=>{loadPhoto(e.target.files?.[0]);e.target.value='';});
 async function scanVision(){
  const image=state.preview,seq=photos,btn=$('vision-scan');
  if(state.photoBusy||state.visionBusy||!state.models.vision||!/^data:image\/jpeg;base64,/i.test(image))return;
  state.visionBusy=true;btn.disabled=true;$('vision-status').textContent='正在识别这张照片…';
  try{
   const result=await modelCall('vision',{image},true);
   if(seq!==photos||image!==state.preview)return;
   const insufficient=typeof result.confidence==='number'&&result.confidence<.55;
   const updates=insufficient?[]:[
    ['g-name',typeof result.name==='string'?result.name.trim().slice(0,70):'','名称'],
    ['g-cat',Object.hasOwn(cat,result.category)?result.category:'','品类'],
    ['g-color',Object.hasOwn(palette,result.color)?result.color:'','颜色'],
    ['g-style',Object.hasOwn(styles,result.style)?result.style:'','风格'],
    ['g-warmth',Object.hasOwn(warm,result.warmth)?result.warmth:'','厚薄']
   ];
   const filled=updates.filter(([id,val])=>photoTag(id,val)).map(([, ,label])=>label);
   if(filled.includes('风格'))$('extra-tags').open=true;
   shoeFields();
   $('vision-status').textContent=filled.length?'已填写：'+filled.join('、')+'。核对后保存，厚薄只是估计。':
    updates.some(([,val])=>val)?'已保留你填写的标签。':'这张照片没有识别出可靠的标签，现有内容已保留。';
  }catch{
   if(seq===photos&&image===state.preview)$('vision-status').textContent='视觉模型暂时没能识别，现有内容已保留，可重试或填写。';
  }finally{if(seq===photos&&image===state.preview)stopVision();}
 }
 $('vision-scan').addEventListener('click',scanVision);
 function suggestTags(){
  const from=(P?.parseLabel||(()=>({})))($('g-name').value+'\n'+$('label-text').value);
  const suggestions=[];
  if(from.category&&!$('g-cat').value&&cat[from.category]){$('g-cat').value=from.category;suggestions.push(cat[from.category]);}
  if(from.style&&styles[from.style]&&!state.edit&&!touchedTags.has('g-style')&&!photoDraft.has('g-style')&&$('g-style').value==='casual'){$('g-style').value=from.style;suggestions.push(styles[from.style]);}
  if(from.material&&!$('g-material').value){$('g-material').value=String(from.material).slice(0,120);suggestions.push(from.material);}
  if(!$('g-warmth').value){
    const name=$('g-name').value+' '+$('label-text').value;
    const hint=/厚|加绒|抓绒|羽绒|棉服|摇粒绒/.test(name)?'heavy':/薄|轻薄|背心|短袖|吊带/.test(name)?'light':null;
    if(hint){$('g-warmth').value=hint;suggestions.push('厚薄建议：'+warm[hint]);}
  }
  shoeFields();
  $('label-status').textContent=suggestions.length?'已建议：'+suggestions.join(' / ')+'。核对后再保存。':'没有新的可确认标签。材质本身不能决定厚薄，请按实物确认。';
 }
 $('suggest-tags').addEventListener('click',suggestTags);
 $('g-name').addEventListener('change',()=>{if(!state.edit&&$('g-name').value.trim())suggestTags();});
 $('label-photo').addEventListener('change',async e=>{
  const file=e.target.files?.[0];e.target.value='';if(!file)return;
  const seq=photos;$('label-status').textContent='正在尝试读取洗标…';
  try{const r=await P.detectLabel(file);if(seq!==photos)return;
   if(r.supported&&r.text){$('label-text').value=r.text.slice(0,700);suggestTags();}
   else $('label-status').textContent=r.supported?'没读出清楚的文字，请粘贴或手填。':'此浏览器没有拍照文字识别。iPhone 可从照片复制洗标文字，再粘贴到这里。';
  }catch(e){if(seq===photos)$('label-status').textContent=e.message||'未能读取洗标，可手填。';}
 });
 function shoeFields(){$('shoe-tags').hidden=$('g-cat').value!=='shoes';}
 $('g-cat').addEventListener('change',shoeFields);
 function resetEdit(){
  ++photos;state.photoBusy=false;state.edit=null;photoDraft.clear();touchedTags.clear();$('garment-form').reset();$('extra-tags').open=false;preview('');shoeFields();$('editor-title').textContent='拍照入柜';$('reset-edit').textContent='收起';$('label-status').textContent='';$('photo-status').textContent='尽量让衣服占满中间，底色简单，颜色识别更准。';
  $('delete-item')?.remove();
 }
 $('reset-edit').addEventListener('click',()=>{resetEdit();$('editor').open=false;});
 function edit(i){
  resetEdit();state.edit=i.id;$('editor').open=true;$('editor-title').textContent='编辑 · '+i.name;$('reset-edit').textContent='取消编辑';
  for(const [key,id] of [['name','g-name'],['category','g-cat'],['color','g-color'],['style','g-style'],['warmth','g-warmth'],['bought','g-date'],['material','g-material']])$(id).value=i[key]||'';
  $('g-available').checked=i.available!==false;$('g-heel').value=i.heel||'';$('g-water').checked=!!i.waterproof;preview(i.photo);shoeFields();
  const del=button('删除单品',async()=>{if(!confirm('从衣橱删除「'+i.name+'」？已保存的搭配仍会保留名称。'))return;
   try{await remove('items',i.id);state.items=state.items.filter(x=>x.id!==i.id);resetEdit();renderItems();invalidate();msg('已删除。');}catch{msg('删除未成功。');}},'text-btn danger');
  del.id='delete-item';$('reset-edit').after(del);$('editor').scrollIntoView({block:'start'});$('g-name').focus({preventScroll:true});
 }
 $('garment-form').addEventListener('submit',async e=>{
  e.preventDefault();
  if(state.demo){msg('先退出示例，再保存自己的衣服。');return;}
  if(state.photoBusy||state.visionBusy){msg('照片还在处理，稍等一下再保存。');return;}
  if(busySave)return;
  const str=id=>$(id).value.trim(),name=str('g-name'),color=str('g-color'),category=str('g-cat');
  if(!color){msg('先确认颜色，就能保存。');return;}
  if(!state.edit&&state.items.length>=180){msg('已到试用版的 180 件上限。');return;}
  const item={id:state.edit||uid(),name:name||color+(cat[category]||'单品'),category,color,style:str('g-style'),warmth:str('g-warmth'),bought:str('g-date'),material:str('g-material'),available:$('g-available').checked,photo:state.preview,heel:category==='shoes'?str('g-heel'):'',waterproof:category==='shoes'&&$('g-water').checked,modified:Date.now()};
  busySave=true;
  try{await put('items',item);state.items=[item,...state.items.filter(x=>x.id!==item.id)];resetEdit();invalidate();renderItems();restoreTomorrow();msg('已收进衣橱：'+item.name);}
  catch{msg('没有保存，可能是浏览器没有空间。照片仍在表单里。');}
  finally{busySave=false;}
 });
 $('filter').addEventListener('change',renderItems);
 $('closet-search').addEventListener('input',renderItems);
 function renderHistory(){
  const list=$('history');list.replaceChildren();
  if(!state.looks.length){list.append(make('p','还没有保存的真实搭配。','empty'));return;}
  for(const entry of state.looks){
   const row=make('article',null,'history-entry'),at=make('strong',entry.date);
   row.append(at,make('span',Math.round(entry.temp)+' °C 体感','tag'));
   const album=make('div',null,'journal-photos');
   for(const id of entry.ids){const item=state.items.find(x=>x.id===id);if(item)album.append(portrait(item));}
   if(album.childElementCount)row.append(album);
   row.append(make('p',entry.names.join(' ＋ ')));
   const group=make('div',null,'actions');
   for(const [key,label] of [['cold','偏冷'],['ok','刚好'],['warm','偏热']]){
    const b=button(label,async()=>{const updated={...entry,feedback:entry.feedback===key?null:key};
     try{await put('looks',updated);state.looks=state.looks.map(x=>x.id===entry.id?updated:x);renderHistory();msg(updated.feedback?'已记录体感。':'已移除这次反馈。');}catch{msg('未能保存体感。');}});
    b.setAttribute('aria-pressed',String(entry.feedback===key));group.append(b);
   }
   group.append(button('删除记录',async()=>{if(!confirm('删除这条搭配及体感反馈？'))return;
    try{await remove('looks',entry.id);state.looks=state.looks.filter(x=>x.id!==entry.id);if(state.rec?.entry?.id===entry.id)invalidate();renderHistory();restoreTomorrow();msg('已删除搭配记录。');}catch{msg('未能删除。');}},'text-btn danger'));
   row.append(group);list.append(row);
  }
 }
 async function saveLook(){
  const r=state.rec;
  if(!r||r.saved||state.demo||!r.result.complete||$('save-look').disabled)return;
  const date=r.context.date||dateInZone(r.context.timezone),ids=r.result.items.map(x=>x.id);
  if(state.looks.some(x=>x.date===date&&x.ids.join('|')===ids.join('|'))){msg('这套搭配已保存。');return;}
  if(state.looks.length>=150){msg('记录已满，请先移除一条旧搭配。');return;}
  const entry={id:uid(),date,ids,names:r.result.items.map(x=>x.name),temp:r.context.temp,feedback:null,saved:Date.now()};
  $('save-look').disabled=true;
  try{await put('looks',entry);state.looks=[entry,...state.looks];state.rec=null;state.edits=[];restoreTomorrow();renderHistory();reply('明天这套已留好，打开就能看到。');msg('已留下这套明日搭配。');}
  catch{msg('保存搭配失败，请检查本机存储。');}
  finally{$('save-look').disabled=false;}
 }
 $('save-look').addEventListener('click',saveLook);
 $('share-look').addEventListener('click',async()=>{
  const r=state.rec;if(!r||!r.result.complete||state.demo)return;
  const text='明日穿搭 · '+(r.entry?.date||r.context?.date||tomorrowDate())+'\n'+(r.entry?.names||r.result.items.map(i=>i.name)).join(' ＋ ');
  try{
   if(navigator.share){await navigator.share({title:'明日穿搭',text});return;}
   if(navigator.clipboard){await navigator.clipboard.writeText(text);msg('搭配已复制。');return;}
  }catch(e){if(e?.name==='AbortError')return;}
  downloadBlob(new Blob([text],{type:'text/plain'}),'明日穿搭.txt');
 });
 $('thermal').addEventListener('change',async()=>{
  state.preference=$('thermal').value;
  try{if(db)await put('settings',state.preference,'thermal');}catch{msg('这次未能记住偏好。');}
  if(state.rec&&!state.rec.saved)invalidate();restoreTomorrow();
 });
 function downloadBlob(blob,name){
  const url=URL.createObjectURL(blob),a=make('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
 }
 $('export').addEventListener('click',()=>{
  if(!db){msg('无法访问本机衣橱。');return;}
  const data=JSON.stringify({format:'tomorrow-wardrobe',version:1,items:state.items,looks:state.looks});
  downloadBlob(new Blob([data],{type:'application/json'}),'明日衣橱备份-'+dateInZone(undefined,0)+'.json');
 });
 const clean=(v,n)=>typeof v==='string'?v.slice(0,n):'';
 function validateBackup(data){
  if(data?.format!=='tomorrow-wardrobe'||data.version!==1||!Array.isArray(data.items)||!Array.isArray(data.looks)||data.items.length>180||data.looks.length>150)throw Error('这不是受支持的衣橱备份。');
  const seen=new Set();
  const id=v=>{if(typeof v!=='string'||!/^[a-zA-Z0-9_-]{1,80}$/.test(v)||seen.has(v))throw Error('备份记录编号无效或重复。');seen.add(v);return v;};
  const items=data.items.map(i=>{
   const safeId=id(i?.id);
   if(!Object.hasOwn(cat,i.category)||!Object.hasOwn(styles,i.style)||!Object.hasOwn(warm,i.warmth)||!clean(i.name,70).trim()||!clean(i.color,24).trim()||(i.photo&&(typeof i.photo!=='string'||i.photo.length>700000||!dataPhoto.test(i.photo))))throw Error('备份含不支持的单品或照片。');
   return {id:safeId,name:clean(i.name,70),category:i.category,color:clean(i.color,24),style:i.style,warmth:i.warmth,bought:clean(i.bought,10),material:clean(i.material,120),available:i.available!==false,photo:i.photo||'',heel:['high','flat','low'].includes(i.heel)?i.heel:'',waterproof:i.waterproof===true,modified:Number.isFinite(i.modified)?i.modified:0};
  });
  seen.clear();
  const looks=data.looks.map(i=>{
   const safeId=id(i?.id);
   if(!/^\d{4}-\d{2}-\d{2}$/.test(i.date)||!Number.isFinite(i.temp)||!Array.isArray(i.ids)||!Array.isArray(i.names)||i.ids.length!==i.names.length||i.names.length<2||i.names.length>5||i.names.some(x=>typeof x!=='string'||!x.trim()))throw Error('备份的穿搭记录不完整。');
   return {id:safeId,date:i.date,temp:i.temp,names:i.names.map(x=>clean(x,70)),ids:i.ids.map(x=>clean(x,80)),feedback:['cold','ok','warm'].includes(i.feedback)?i.feedback:null,saved:Number.isFinite(i.saved)?i.saved:0};
  });
  return {items,looks};
 }
 $('import').addEventListener('change',async e=>{
  const file=e.target.files?.[0];e.target.value='';if(!file)return;
  try{if(file.size>45*1024*1024)throw Error('备份太大，请选 45 MB 以下的文件。');
   const {items,looks}=validateBackup(JSON.parse(await file.text()));
   if(!confirm('导入 '+items.length+' 件衣服、'+looks.length+' 条穿搭？这会覆盖当前浏览器的衣橱和穿搭记录。'))return;
   await write(['items','looks'],s=>{s('items').clear();s('looks').clear();for(const i of items)s('items').put(i);for(const x of looks)s('looks').put(x);});
   state.items=items.sort((a,b)=>b.modified-a.modified);state.looks=looks.sort((a,b)=>b.saved-a.saved);resetEdit();invalidate();renderItems();renderHistory();restoreTomorrow();msg('备份恢复完成。');
  }catch(e){msg('未导入：'+(e.message||'文件不可读。'));}
 });
 (async()=>{
  selectPage();renderItems();renderHistory();loadModelSettings();
  try{
   db=await openDb();
   const [items,looks,place,hoursSettings,forecast,thermal,modelMode]=await Promise.all([read('items'),read('looks'),read('settings','place'),read('settings','hours'),read('settings','forecast'),read('settings','thermal'),read('settings','modelMode')]);
   state.items=items.sort((a,b)=>b.modified-a.modified);state.looks=looks.sort((a,b)=>b.saved-a.saved);state.place=place||null;
   const quickPref=fastModelPref();state.modelMode=quickPref===null?modelMode!==false:quickPref==='on';state.modelModeReady=true;refreshModelControls();
   state.preference=['cold-sensitive','warm-sensitive'].includes(thermal)?thermal:'';$('thermal').value=state.preference;
   if(hoursSettings){$('start').value=hoursSettings.start;$('end').value=hoursSettings.end;}
   if(forecast)flow.restore(forecast);
   if(place){$('city').value=place.name;$('saved-city').textContent='当前：'+placeLabel(place);}
   renderItems();renderHistory();restoreTomorrow();ensureWeather();
  }catch{state.modelMode=false;state.modelModeReady=true;refreshModelControls();msg('浏览器没有开放本机存储。可以预览示例，但不能保存衣橱。');}
 })();
})();
