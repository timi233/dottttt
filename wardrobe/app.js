'use strict';
(() => {
 const $ = id => document.getElementById(id), E = window.WardrobeEngine, P = window.WardrobePhoto, W = window.WardrobeWeather;
 const cat={top:'上衣',bottom:'下装',dress:'连衣裙',outer:'外套',shoes:'鞋'};
 const styles={casual:'日常',smart:'通勤',formal:'正式',sport:'运动'};
 const warm={light:'薄',medium:'适中',heavy:'厚'};
 const palette={'黑色':'#292b2a','白色':'#fffaf2','灰色':'#959a9b','米色':'#d6bd96','棕色':'#8a5e44','红色':'#ad483e','粉色':'#c798a4','橙色':'#c7773a','黄色':'#d5b660','绿色':'#68846e','蓝色':'#637f9c','紫色':'#8a7799'};
 const dataPhoto=/^data:image\/(?:jpeg|png|webp);base64,[a-zA-Z0-9+/=]+$/;
 const state={items:[],looks:[],place:null,weather:null,demo:false,rec:null,edit:null,preview:'',photoBusy:false};
 let db, busySave=false, photos=0, weatherRev=0, toastTimer;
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
 function dateInZone(zone,offset=1){
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const get=k=>Number(parts.find(x=>x.type===k)?.value);
  return new Date(Date.UTC(get('year'),get('month')-1,get('day')+offset)).toISOString().slice(0,10);
 }
 const demoItems=[
 ['t1','奶油色针织','top','米色','smart','medium'],['t2','白色棉T','top','白色','casual','light'],['t3','藏蓝运动长袖','top','蓝色','sport','medium'],
 ['b1','深灰直筒裤','bottom','灰色','smart','medium'],['b2','蓝色牛仔裤','bottom','蓝色','casual','medium'],['b3','黑色运动裤','bottom','黑色','sport','medium'],
 ['d1','绿色针织连衣裙','dress','绿色','smart','medium'],['o1','米色短风衣','outer','米色','smart','medium'],['o2','棕色厚外套','outer','棕色','casual','heavy'],
 ['s1','棕色平底乐福鞋','shoes','棕色','smart','medium'],['s2','白色运动鞋','shoes','白色','sport','light'],['s3','黑色高跟鞋','shoes','黑色','formal','light']
 ].map(([id,name,category,color,style,warmth])=>({id:'demo-'+id,name,category,color,style,warmth,available:true,heel:category==='shoes'?(id==='s3'?'high':'flat'):'',waterproof:false}));
 const visibleItems=()=>state.demo?demoItems:state.items;
 function portrait(item){
  const fig=make('div',null,'item-photo');
  if(item.photo&&dataPhoto.test(item.photo)){const im=make('img');im.alt=item.name;im.loading='lazy';im.src=item.photo;fig.append(im);}
  else {const v=make('span',cat[item.category]||'衣');v.setAttribute('aria-hidden','true');fig.append(v);if(palette[item.color])fig.style.backgroundColor=palette[item.color]+'57';}
  return fig;
 }
 function tile(item,controls){
  const a=make('article',null,'item');a.append(portrait(item),make('strong',item.name),make('small',[cat[item.category],item.color,styles[item.style],warm[item.warmth],item.available===false?'暂不可穿':''].filter(Boolean).join(' · ')));if(controls)a.append(controls);return a;
 }
 function renderItems(){
  const f=$('filter').value,list=$('items'),items=visibleItems();
  $('closet-count').textContent=items.length+' 件'+(state.demo?' · 示例':'');
  list.replaceChildren();
  const visible=items.filter(i=>!f||i.category===f);
  if(!visible.length)list.append(make('p',items.length?'这里还没有该类单品。':'拍照添几件常穿的衣服和鞋，就能开始搭配。','empty'));
  visible.forEach(i=>list.append(tile(i,state.demo?null:button('编辑',()=>edit(i),'text-btn'))));
 }
 function refreshOutfit(){
  const r=state.rec,n=$('result');n.hidden=!r;
  if(!r)return;
  $('outfit-title').textContent=r.result.complete?'明日穿搭':'目前能搭出的单品';
  $('reason').textContent=r.result.reason||'';
  $('warnings').replaceChildren(...(r.result.warnings||[]).map(v=>make('li',v)));
  $('look').replaceChildren(...r.result.items.map(i=>tile(i,button('只换这件',()=>swap(i),'text-btn'))));
  $('save-look').hidden=state.demo||!r.result.complete;
 }
 function invalidate(){
  state.rec=null;refreshOutfit();
 }
 function storeWeather(w, label){
  state.weather={...w,label};invalidate();issue('');
  const card=make('div',null,'weather-card');card.append(make('strong',Math.round(w.low)+'–'+Math.round(w.high)+' °C 体感'));
  const details=[label,w.date,Number.isFinite(w.rain)?'降雨 '+Math.round(w.rain)+'%':'',Number.isFinite(w.wind)?'风 '+Math.round(w.wind)+' km/h':''].filter(Boolean);
  card.append(make('span',details.join(' · ')));
  if(w.source==='Open-Meteo'){const a=make('a','天气数据：Open-Meteo');a.href='https://open-meteo.com/';a.target='_blank';a.rel='noopener noreferrer';card.append(a);}
  $('weather-result').replaceChildren(card);
 }
 function clearWeather(){state.weather=null;$('weather-result').replaceChildren();invalidate();}
 function hours(){
  const a=$('start').value.split(':').map(Number),b=$('end').value.split(':').map(Number);
  if(!$('start').value||!$('end').value||a[0]*60+a[1]>b[0]*60+b[1])throw Error('请填写同一天内有效的出门与结束时间。');
  return {start:a[0],end:Math.min(23,b[0]+(b[1]>0?1:0))};
 }
 const placeLabel=p=>[p.name,p.admin,p.country].filter((x,i,a)=>x&&a.indexOf(x)===i).join(' · ');
 async function setWeather(){
  if(!state.place)return;
  const seq=++weatherRev, place=state.place;
  $('get-weather').disabled=true;$('weather-status').textContent='正在查明天出门时段的天气…';clearWeather();
  try{
   const result=await W.forecast(place,hours());if(seq!==weatherRev)return;
   storeWeather(result,placeLabel(place));$('weather-status').textContent='已按当地时区查明日出门时段。';
  }catch(e){if(seq===weatherRev){$('weather-status').textContent=e.message+' 可手填天气继续。';$('manual').open=true;}}
  finally{if(seq===weatherRev)$('get-weather').disabled=!state.place;}
 }
 $('weather-form').addEventListener('submit',async e=>{
  e.preventDefault();const query=$('city').value.trim();if(!query)return;
  const seq=++weatherRev;$('city-options').replaceChildren();$('weather-status').textContent='正在查城市…';
  try{
   const places=await W.searchCity(query);if(seq!==weatherRev)return;
   if(!places.length){$('weather-status').textContent='没找到。试试拼音，或直接手填。';return;}
   $('weather-status').textContent='点选相符的城市以查询明日天气。';
   for(const p of places){const b=button(placeLabel(p),async()=>{state.place=p;$('city').value=p.name;$('city-options').replaceChildren();await setWeather();try{if(db)await put('settings',p,'place');}catch{}},'secondary city-choice');$('city-options').append(b);}
  }catch(e){if(seq===weatherRev){$('weather-status').textContent=e.message+' 可手填天气继续。';$('manual').open=true;}}
  finally{if(seq===weatherRev)$('get-weather').disabled=!state.place;}
 });
 $('get-weather').addEventListener('click',setWeather);
 for(const id of ['start','end'])$(id).addEventListener('change',()=>{++weatherRev;clearWeather();$('get-weather').disabled=!state.place;$('weather-status').textContent='出门时间已改，请刷新天气或重新手填。';});
 $('manual-form').addEventListener('submit',e=>{
  e.preventDefault();const get=id=>$(id).value===''?null:Number($(id).value),low=get('low'),high=get('high');
  if(low===null||high===null||low>high){$('weather-status').textContent='最低体感不能高于最高体感。';return;}
  ++weatherRev;$('get-weather').disabled=!state.place;
  const timezone=state.place?.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone;
  const date=dateInZone(timezone);storeWeather({low,high,temp:(low+high)/2,rain:get('rain'),wind:get('wind'),date,timezone},'手填天气');
  $('weather-status').textContent='已采用手填天气。';$('manual').open=false;
 });
 async function run(quick){
  if(!E||!P||!W){issue('页面未完整加载，请刷新或重新打开启动地址。');return;}
  let w=state.weather;
  if(state.demo&&!w){const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone;w={temp:15,low:11,high:20,rain:15,wind:13,date:dateInZone(timezone),timezone,label:'示例天气'};}
  if(!visibleItems().length){issue('先添几件衣服、鞋，或点「试用示例」体验。');$('closet').scrollIntoView({block:'start'});return;}
  if(!w&&state.place){await setWeather();w=state.weather;}
  if(!w){issue('先查询或手填明天的体感天气。');$('weather-form').scrollIntoView({block:'center'});return;}
  if(w.date&&w.date!==dateInZone(w.timezone&&w.timezone!=='auto'?w.timezone:undefined)){clearWeather();if(state.place&&!state.demo){await setWeather();w=state.weather;}else w=null;if(!w){issue('日期已经变了，请刷新或重填明日天气。');return;}}
  const context={...w,text:quick?'':$('plans').value.trim(),occasion:quick?'daily':$('occasion').value,mood:quick?'calm':$('mood').value};
  const opts={feedback:state.demo?[]:state.looks.filter(x=>x.feedback).slice(0,12).reverse().map(x=>({kind:x.feedback,temp:x.temp}))};
  const result=E.recommend(visibleItems(),context,opts);state.rec={context,opts,result};
  issue(state.demo?'使用示例衣橱，搭配不会计入真实记录。':'');refreshOutfit();$('result').focus({preventScroll:true});$('result').scrollIntoView({block:'start'});
 }
 function swap(item){
  const r=state.rec;if(!r)return;
  const locks=Object.fromEntries(r.result.items.filter(x=>x.category!==item.category).map(x=>[x.category,x.id]));
  const result=E.recommend(visibleItems(),r.context,{...r.opts,locks,excludeIds:[item.id],swapCategory:item.category});
  const alt=result.items.find(i=>i.category===item.category);
  if(!alt||Object.entries(locks).some(([k,id])=>!result.items.some(i=>i.category===k&&i.id===id))||result.items.length!==r.result.items.length){msg('没有合适的替换件，原搭配不变。');return;}
  state.rec={...r,result};refreshOutfit();msg('已换成 '+alt.name+'，其他单品不变。');
  const tile=[...$('look').children].find(a=>a.querySelector('strong')?.textContent===alt.name);tile?.querySelector('button')?.focus({preventScroll:true});
 }
 $('quick-top').addEventListener('click',()=>run(true));
 $('recommend').addEventListener('submit',e=>{e.preventDefault();run(false);});
 document.querySelectorAll('[data-example]').forEach(b=>b.addEventListener('click',()=>{$('plans').value=b.dataset.example;$('plans').focus();}));
 $('demo').addEventListener('click',()=>{state.demo=true;$('trial').hidden=true;$('end-demo').hidden=false;renderItems();run(true);});
 $('end-demo').addEventListener('click',()=>{state.demo=false;$('trial').hidden=false;$('end-demo').hidden=true;invalidate();issue('');renderItems();});
 function preview(value){state.preview=value||'';const n=$('preview');n.replaceChildren();n.hidden=!value;if(value){const p=make('img');p.alt='入柜照片预览';p.src=value;n.append(p);}}
 async function loadPhoto(file){
  if(!file)return;
  const seq=++photos;state.photoBusy=true;$('photo-status').textContent='正在本机处理照片…';
  try{
   const result=await P.analyze(file);if(seq!==photos)return;
   if(!dataPhoto.test(result.dataUrl)||result.dataUrl.length>700000)throw Error('照片太大，请换一张或先裁剪。');
   preview(result.dataUrl);
   if(result.color&&!$('g-color').value.trim())$('g-color').value=result.color;
   $('photo-status').textContent=result.color?'照片主色建议：'+result.color+'。可手动改。':'这张照片的主色不确定，请手选。';
  }catch(e){if(seq===photos)$('photo-status').textContent=e.message||'读取失败，请换一张照片。';}
  finally{if(seq===photos)state.photoBusy=false;}
 }
 for(const id of ['camera','photo'])$(id).addEventListener('change',e=>{loadPhoto(e.target.files?.[0]);e.target.value='';});
 function suggestTags(){
  const from=(P?.parseLabel||(()=>({})))($('g-name').value+'\n'+$('label-text').value);
  const suggestions=[];
  if(from.category&&!$('g-cat').value&&cat[from.category]){$('g-cat').value=from.category;suggestions.push(cat[from.category]);}
  if(from.style&&styles[from.style]&&!state.edit&&$('g-style').value==='casual'){$('g-style').value=from.style;suggestions.push(styles[from.style]);}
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
  ++photos;state.photoBusy=false;state.edit=null;$('garment-form').reset();preview('');shoeFields();$('editor-title').textContent='＋ 拍照入柜';$('reset-edit').hidden=true;$('label-status').textContent='';$('photo-status').textContent='尽量让衣服占满中间，底色简单，颜色识别更准。';
  $('delete-item')?.remove();
 }
 $('reset-edit').addEventListener('click',resetEdit);
 function edit(i){
  resetEdit();state.edit=i.id;$('editor').open=true;$('editor-title').textContent='编辑 · '+i.name;$('reset-edit').hidden=false;
  for(const [key,id] of [['name','g-name'],['category','g-cat'],['color','g-color'],['style','g-style'],['warmth','g-warmth'],['bought','g-date'],['material','g-material']])$(id).value=i[key]||'';
  $('g-available').checked=i.available!==false;$('g-heel').value=i.heel||'';$('g-water').checked=!!i.waterproof;preview(i.photo);shoeFields();
  const del=button('删除单品',async()=>{if(!confirm('从衣橱删除「'+i.name+'」？已保存的搭配仍会保留名称。'))return;
   try{await remove('items',i.id);state.items=state.items.filter(x=>x.id!==i.id);resetEdit();renderItems();invalidate();msg('已删除。');}catch{msg('删除未成功。');}},'text-btn danger');
  del.id='delete-item';$('reset-edit').after(del);$('editor').scrollIntoView({block:'start'});$('g-name').focus({preventScroll:true});
 }
 $('garment-form').addEventListener('submit',async e=>{
  e.preventDefault();
  if(state.demo){msg('先退出示例，再保存自己的衣服。');return;}
  if(state.photoBusy){msg('请等照片处理完成。');return;}
  if(busySave)return;
  const str=id=>$(id).value.trim(),name=str('g-name'),color=str('g-color'),category=str('g-cat');
  if(!name||!color){msg('请填写名称和颜色。');return;}
  if(!state.edit&&state.items.length>=180){msg('已到试用版的 180 件上限。');return;}
  const item={id:state.edit||uid(),name,category,color,style:str('g-style'),warmth:str('g-warmth'),bought:str('g-date'),material:str('g-material'),available:$('g-available').checked,photo:state.preview,heel:category==='shoes'?str('g-heel'):'',waterproof:category==='shoes'&&$('g-water').checked,modified:Date.now()};
  busySave=true;
  try{await put('items',item);state.items=[item,...state.items.filter(x=>x.id!==item.id)];resetEdit();renderItems();invalidate();msg('已收进衣橱：'+item.name);}
  catch{msg('没有保存，可能是浏览器没有空间。照片仍在表单里。');}
  finally{busySave=false;}
 });
 $('filter').addEventListener('change',renderItems);
 function renderHistory(){
  const list=$('history');list.replaceChildren();
  if(!state.looks.length){list.append(make('p','还没有保存的真实搭配。','empty'));return;}
  for(const entry of state.looks){
   const row=make('article',null,'history-entry'),at=make('strong',entry.date);
   row.append(at,make('span',Math.round(entry.temp)+' °C 体感','tag'),make('p',entry.names.join(' ＋ ')));
   const group=make('div',null,'actions');
   for(const [key,label] of [['cold','偏冷'],['ok','刚好'],['warm','偏热']]){
    const b=button(label,async()=>{const updated={...entry,feedback:entry.feedback===key?null:key};
     try{await put('looks',updated);state.looks=state.looks.map(x=>x.id===entry.id?updated:x);renderHistory();msg(updated.feedback?'已记录体感。':'已移除这次反馈。');}catch{msg('未能保存体感。');}});
    b.setAttribute('aria-pressed',String(entry.feedback===key));group.append(b);
   }
   group.append(button('删除记录',async()=>{if(!confirm('删除这条搭配及体感反馈？'))return;
    try{await remove('looks',entry.id);state.looks=state.looks.filter(x=>x.id!==entry.id);renderHistory();msg('已删除搭配记录。');}catch{msg('未能删除。');}},'text-btn danger'));
   row.append(group);list.append(row);
  }
 }
 $('save-look').addEventListener('click',async()=>{
  const r=state.rec;
  if(!r||state.demo||!r.result.complete)return;
  const date=r.context.date||dateInZone(r.context.timezone),ids=r.result.items.map(x=>x.id);
  if(state.looks.some(x=>x.date===date&&x.ids.join('|')===ids.join('|'))){msg('这套搭配已保存。');return;}
  if(state.looks.length>=150){msg('记录已满，请先移除一条旧搭配。');return;}
  const entry={id:uid(),date,ids,names:r.result.items.map(x=>x.name),temp:r.context.temp,feedback:null,saved:Date.now()};
  $('save-look').disabled=true;
  try{await put('looks',entry);state.looks=[entry,...state.looks];renderHistory();msg('已留下这套明日搭配。');}
  catch{msg('保存搭配失败，请检查本机存储。');}
  finally{$('save-look').disabled=false;}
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
   state.items=items.sort((a,b)=>b.modified-a.modified);state.looks=looks.sort((a,b)=>b.saved-a.saved);resetEdit();invalidate();renderItems();renderHistory();msg('备份恢复完成。');
  }catch(e){msg('未导入：'+(e.message||'文件不可读。'));}
 });
 (async()=>{
  renderItems();renderHistory();
  try{db=await openDb();const [items,looks,place]=await Promise.all([read('items'),read('looks'),read('settings','place')]);state.items=items.sort((a,b)=>b.modified-a.modified);state.looks=looks.sort((a,b)=>b.saved-a.saved);state.place=place||null;
   if(place){$('city').value=place.name;$('get-weather').disabled=false;$('weather-status').textContent='已记住上次的城市，点「刷新明日天气」查新数据。';}
   renderItems();renderHistory();
  }catch{msg('浏览器未打开本机存储，可以试示例，但不能保存衣橱。');}
 })();
})();
