'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {
  STORAGE_KEY,CATEGORIES,readGarments,saveGarment,deleteGarment,chooseOutfit,inferPhotoColor
}=require('../lib/wardrobe');
const store = () => {
  let data;
  let fail=false;
  const clone=x=>x===undefined?undefined:JSON.parse(JSON.stringify(x));
  return {wx:{getStorageSync(k){assert.equal(k,STORAGE_KEY);return clone(data);},
    setStorageSync(k,v){assert.equal(k,STORAGE_KEY);if(fail)throw new Error('quota');data=clone(v);}},
    corrupt(x){data=x;}, fail(){fail=true;}, raw(){return clone(data);}};
};
const g=(id,category,name,color,warmth,style,extra)=>Object.assign(
  {id,category,name,color,warmth,style,photo:'',purchasedAt:''},extra||{});
const top=g('top','上衣','薄针织衫','米色','适中','简约');
const bottom=g('bot','下装','直筒裤','黑色','适中','通勤');
const shoes=g('shoe','鞋履','平底乐福鞋','棕色','适中','通勤');
const rainBoot=g('boot','shoes','雨靴','navy','warm','休闲',{waterproof:true});
const heels=g('heels','shoe','黑色高跟鞋','黑色','适中','正式');
const raincoat=g('coat','outer','防风防水风衣','beige','heavy','通勤',{waterproof:true,windproof:true});
const lightCoat=g('cardigan','外套','薄开衫','粉色','轻薄','甜美');
const dress=g('dress','dress','通勤长袖连衣裙','蓝色','适中','通勤');
const warm={apparentMin:23,apparentMax:26,windMax:9,gustMax:14,rainChanceMax:10,precipitationTotal:0};
const wet={apparentMin:9,apparentMax:19,windMax:31,gustMax:49,rainChanceMax:80,precipitationTotal:5};
const ids=x=>x.items.map(x=>x.id);

test('save with canonical metadata, unknown warmth and no fabricated purchase date',()=>{
  const x = store();
  const draft=saveGarment(x.wx,{photo:'wxfile://usr/coat.jpg',category:'jacket',color:'navy',style:'work',customSecret:'discard'});
  assert.match(draft.id,/^g_/);
  assert.equal(draft.category,'外套'); assert.equal(draft.warmth,'未知');
  assert.equal(draft.color,'藏蓝'); assert.equal(draft.style,'通勤'); assert.equal(draft.purchasedAt,'');
  assert.equal(draft.photo,'wxfile://usr/coat.jpg'); assert.equal(draft.customSecret,undefined);
  assert.ok(CATEGORIES.includes(draft.category));
  assert.deepEqual(readGarments(x.wx),[draft]);
  const changed=saveGarment(x.wx,{id:draft.id,name:'长风衣',purchasedAt:'2024-02-29'});
  assert.equal(changed.id,draft.id); assert.equal(changed.createdAt,draft.createdAt);
  assert.equal(changed.photo,draft.photo); assert.equal(changed.purchasedAt,'2024-02-29');
  assert.equal(readGarments(x.wx).length,1);
});

test('stores a color-only item without inventing a category',()=>{
  const x=store(), saved=saveGarment(x.wx,{color:'绿色',photo:'http://usr/miniprogram-kept.jpg'});
  assert.equal(saved.name,'未命名衣物'); assert.equal(saved.category,'未分类');
  const outfit=chooseOutfit([saved],{weather:warm});
  assert.equal(outfit.status,'missing_items'); assert.equal(outfit.items.length,0);
});

test('explicit deletion and failed writes never replace the old store',()=>{
  const x=store(); saveGarment(x.wx,top);
  assert.equal(deleteGarment(x.wx,'absent'),false);
  assert.equal(deleteGarment(x.wx,top.id),true);
  assert.deepEqual(readGarments(x.wx),[]);
  saveGarment(x.wx,bottom); x.fail();
  assert.throws(()=>saveGarment(x.wx,top),/没有保存/);
  assert.throws(()=>deleteGarment(x.wx,bottom.id),/没有保存/);
  assert.deepEqual(readGarments(x.wx).map(x=>x.id),['bot']);
});

test('refuses corrupt storage, duplicate ids, unreasonable dates and remote photos',()=>{
  const x=store();
  for(const photo of ['https://example.test/a.jpg','data:image/png;base64,a','//example.test/a','wxfile://usr/../a','https://usr/a.jpg?tracking=x']) {
    assert.throws(()=>saveGarment(x.wx,{category:'上衣',photo}),/照片/);
  }
  assert.throws(()=>saveGarment(x.wx,{category:'上衣',purchasedAt:'2026-02-29'}),/日期/);
  assert.deepEqual(readGarments(x.wx),[]);
  x.corrupt({version:1,garments:[top,top]});
  const prior=x.raw();
  assert.throws(()=>saveGarment(x.wx,bottom),/重复/);
  assert.deepEqual(x.raw(),prior);
  x.corrupt({version:9,garments:[]});
  assert.throws(()=>readGarments(x.wx),/格式异常/);
});

test('uses real tomorrow weather field names; rain and wind favor verified gear',()=>{
  const outfit=chooseOutfit([top,bottom,shoes,rainBoot,raincoat,lightCoat],{weather:wet,plan:'上午见客户，晚上约会',mood:'清爽'});
  assert.equal(outfit.status,'ready'); assert.equal(outfit.weatherUsed,true);
  assert.deepEqual(ids(outfit),['top','bot','coat','boot']);
  assert.match(outfit.reason,/体感 9–19°C/);
  assert.match(outfit.reason,/外搭可随时穿脱/);
  assert.match(outfit.reason,/可能下雨/);
  assert.match(outfit.reason,/通勤和约会/);
  assert.match(outfit.reason,/整体偏清爽/);
});

test('warm weather omits unneeded outer; alternative single exact slot preserves all locks',()=>{
  const all=[top,bottom,dress,shoes,rainBoot,raincoat,lightCoat];
  const outfit=chooseOutfit(all,{weather:warm,exclude:['dress']});
  assert.deepEqual(ids(outfit),['top','bot','shoe']);
  const swap=chooseOutfit(all,{weather:warm,exclude:['shoe'],locks:{上衣:'top',下装:'bot'},swapCategory:'鞋履'});
  assert.deepEqual(ids(swap),['top','bot','boot']);
  const missing=chooseOutfit(all,{weather:warm,exclude:['shoe','boot'],locks:{上衣:'top',下装:'bot'},swapCategory:'鞋履'});
  assert.deepEqual(ids(missing),[]);
  assert.deepEqual(missing.missing,['鞋履']);
  assert.match(missing.reason,/保留原搭配/);
});

test('dress is a complete alternative to two pieces but still requires a known shoe',()=>{
  const all=[top,dress,shoes];
  assert.deepEqual(ids(chooseOutfit(all,{weather:warm,plan:'通勤'})),['dress','shoe']);
  const partial=chooseOutfit([dress],{weather:warm});
  assert.equal(partial.status,'missing_items');
  assert.deepEqual(partial.missing,['鞋履']);
});

test('natural-language restrictions are literal and never claim unknown heel height',()=>{
  const unknown=g('unknown','鞋子','单鞋','白色','轻薄','甜美');
  const all=[top,bottom,shoes,heels,unknown,dress];
  const outfit=chooseOutfit(all,{weather:warm,plan:'不去婚礼，明天逛街；不要穿高跟鞋，不要穿裙子'});
  assert.deepEqual(ids(outfit),['top','bot','shoe']);
  assert.match(outfit.reason,/约会/); assert.doesNotMatch(outfit.reason,/正式场合/);
  assert.match(outfit.reason,/平底或低跟/);
  const unavailable=chooseOutfit([top,bottom,heels,unknown],{weather:warm,plan:'换成平底鞋'});
  assert.equal(unavailable.status,'missing_items'); assert.deepEqual(unavailable.missing,['鞋履']);
  const banned=chooseOutfit([top,bottom,shoes],{weather:warm,plan:'不要穿黑色'});
  assert.equal(banned.status,'missing_items'); assert.deepEqual(banned.missing,['下装']);
});

test('unknown, stale or reversed apparent temperatures are never represented as verified current weather',()=>{
  const all=[top,bottom,shoes];
  const no=chooseOutfit(all,{weather:{apparentMin:28,apparentMax:8},plan:'我在想这个事情'});
  assert.equal(no.status,'needs_weather'); assert.equal(no.weatherUsed,false);
  assert.doesNotMatch(no.reason,/°C/);
  assert.ok(no.warnings.some(w=>w.includes('没有可用')));
  assert.ok(no.warnings.some(w=>w.includes('未识别')));
  const old=chooseOutfit(all,{weather:Object.assign({},warm,{stale:true})});
  assert.equal(old.status,'ready'); assert.ok(old.warnings.some(w=>w.includes('上次')));
});

test('cool windy rain without known weatherproof gear presents honest warnings',()=>{
  const a=g('suede','鞋履','不防水麂皮鞋','棕色','适中','通勤',{waterproof:false});
  const b=g('trench','外套','不防风风衣','米色','未知','通勤');
  const fit=chooseOutfit([top,bottom,a,b],{weather:wet});
  assert.equal(fit.status,'ready');
  assert.doesNotMatch(fit.reason,/已标作防水/);
  assert.ok(fit.warnings.some(x=>x.includes('已标为不防水')));
  assert.ok(fit.warnings.some(x=>x.includes('防风性未确认')));
  assert.ok(fit.warnings.some(x=>x.includes('保暖程度未确认')));
});

test('color inference weights garment center and abstains when two colors are ambiguous',()=>{
  function pixels(w,h,fn){const arr=new Uint8ClampedArray(w*h*4);for(let y=0;y<h;y++)for(let x=0;x<w;x++)arr.set(fn(x,y),(y*w+x)*4);return arr;}
  const center=pixels(30,30,(x,y)=>x>6&&x<24&&y>5&&y<25?[40,112,161,255]:[251,250,247,255]);
  assert.equal(inferPhotoColor(center,30,30),'蓝色');
  const ambiguous=pixels(30,30,x=>x<15?[220,40,31,255]:[22,105,205,255]);
  assert.equal(inferPhotoColor(ambiguous,30,30),null);
  assert.equal(inferPhotoColor(pixels(10,10,()=>[255,0,100,0]),10,10),null);
  assert.equal(inferPhotoColor(new Uint8ClampedArray(8),30,30),null);
});
