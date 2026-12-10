'use strict';
/* Native WeChat wardrobe domain core. Data and scoring stay on the device. */
const STORAGE_KEY = 'tomorrow-wardrobe.native.v1';
const CATEGORIES = Object.freeze(['上衣','下装','连衣裙','外套','鞋履','配饰','未分类']);
const COLORS = Object.freeze(['黑色','白色','灰色','米色','棕色','红色','粉色','橙色','黄色','绿色','蓝色','藏蓝','紫色']);
const STYLES = Object.freeze(['休闲','通勤','正式','运动','甜美','复古','简约','未标记']);
const WARMTH = Object.freeze(['轻薄','适中','保暖','厚实','未知']);
const MAX_ITEMS = 400;
const OWN = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
const ID = /^[a-zA-Z0-9_-]{1,90}$/;
const NO_COLOR = '未标记';
const NEUTRAL = new Set(['黑色','白色','灰色','米色','棕色','藏蓝']);
const VIVID = new Set(['红色','粉色','橙色','黄色','绿色','紫色']);
let serial = 0;
const groupAliases = [
  ['上衣', /^(?:top|shirt|blouse|t恤|t-shirt|衬衫|针织衫|毛衣|卫衣|背心|打底衫|上装)$/i],
  ['下装', /^(?:bottoms?|pants?|trousers?|jeans|skirt|长裤|短裤|牛仔裤|裤子|裤|半身裙|短裙|长裙)$/i],
  ['连衣裙', /^(?:dress|裙装|裙子)$/i],
  ['外套', /^(?:outer|outerwear|coat|jacket|大衣|夹克|风衣|羽绒服|开衫|西装外套)$/i],
  ['鞋履', /^(?:shoes?|footwear|鞋|鞋子|运动鞋|靴子|高跟鞋|凉鞋|平底鞋)$/i],
  ['配饰', /^(?:accessor(?:y|ies)|饰品|围巾|帽子|包袋)$/i],
  ['未分类', /^(?:unknown|未识别|待确认)$/i]
];
const colorAliases = [
  ['藏蓝', /^(?:navy|深蓝|藏青)$/i], ['黑色', /^(?:black|黑)$/i], ['白色', /^(?:white|白)$/i],
  ['灰色', /^(?:gr[ae]y|灰|银灰)$/i], ['米色', /^(?:beige|khaki|cream|奶油色|卡其|杏色)$/i],
  ['棕色', /^(?:brown|棕|褐色|咖色)$/i], ['红色', /^(?:red|红|酒红)$/i], ['粉色', /^(?:pink|粉)$/i],
  ['橙色', /^(?:orange|橙)$/i], ['黄色', /^(?:yellow|黄)$/i], ['绿色', /^(?:green|绿|橄榄绿)$/i],
  ['蓝色', /^(?:blue|蓝)$/i], ['紫色', /^(?:purple|紫|lavender)$/i]
];
const styleAliases = [
  ['休闲', /^(?:casual|日常|休闲风)$/i], ['通勤', /^(?:smart|work|商务休闲|职场)$/i],
  ['正式', /^(?:formal|商务|正装|礼服)$/i], ['运动', /^(?:sport|sporty|运动风|户外)$/i],
  ['甜美', /^(?:sweet|romantic|少女风)$/i], ['复古', /^(?:vintage|retro)$/i],
  ['简约', /^(?:minimal|basic|基础|极简)$/i]
];
const warmthAliases = [
  ['轻薄', /^(?:light|thin|凉爽|薄|偏薄|薄款|透气)$/i], ['适中', /^(?:medium|normal|中等|普通|中等厚度|常规)$/i],
  ['保暖', /^(?:warm|偏暖|偏厚|较厚)$/i], ['厚实', /^(?:heavy|thick|厚|很厚|厚款|非常暖)$/i],
  ['未知', /^(?:unknown|未标记|未识别|待确认)$/i]
];
const SCENES = [
  ['正式场合', /婚礼|晚宴|酒会|庆典|颁奖|正式场合|正装|formal/i],
  ['通勤', /见客户|见顾客|开会|会议|面试|上班|通勤|办公室|商务|office|interview|work/i],
  ['运动', /运动(?!鞋)|跑步|徒步|健身|骑行|登山|gym|hiking/i],
  ['约会', /约会|晚餐|聚餐|逛街|喝咖啡|date/i],
  ['日常', /日常|买菜|居家|散步|daily/i]
];
const MOODS = [
  ['舒服', /舒适|舒服|宽松|自在|放松|comfort/i],
  ['清爽', /清爽|清新|明快|fresh/i],
  ['低调', /稳重|低调|安静|克制|简约|calm/i],
  ['有亮点', /亮眼|亮一点|醒目|个性|有亮点|bold/i],
  ['温柔', /温柔|柔和|gentle/i]
];
const AFFINITY = {
  日常:{休闲:4,通勤:2,简约:3,运动:2,正式:-1},
  通勤:{通勤:6,正式:4,简约:3,休闲:1,运动:-3},
  正式场合:{正式:6,通勤:4,简约:2,休闲:-2,运动:-5},
  约会:{甜美:5,通勤:3,复古:3,简约:2,运动:-2},
  运动:{运动:7,休闲:3,简约:1,通勤:-3,正式:-6,甜美:-2}
};
const HIGH_HEEL = /高跟|细跟|坡跟|粗跟|heels?|wedge|stiletto/i;
const FLAT = /平底|低跟|运动鞋|跑鞋|球鞋|板鞋|帆布鞋|乐福鞋|flat|sneaker|trainer|loafer/i;
const TRAINER = /运动鞋|跑鞋|球鞋|板鞋|sneaker|running shoe|trainer/i;
const OPEN_SHOE = /露趾|凉鞋|拖鞋|sandal|open[- ]toe|slipper/i;
const SHORT = /短裙|短裤|超短|shorts|miniskirt/i;

function object(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }
function str(value, max) {
  return typeof value === 'string' ? value.replace(/[\u0000-\u001f\u007f]/g, ' ').trim().slice(0,max) : '';
}
function canonical(value, allowed, aliases, fallback) {
  const text = str(value,60);
  if (allowed.indexOf(text) >= 0) return text;
  for (let j=0;j<aliases.length;j++) if (aliases[j][1].test(text)) return aliases[j][0];
  return fallback;
}
function categoryOf(value) { return canonical(value,CATEGORIES,groupAliases,'未分类'); }
function colorOf(value) {
  const text = str(value,26);
  if (/^#[0-9a-f]{6}$/i.test(text)) return rgbColor(parseInt(text.slice(1,3),16),parseInt(text.slice(3,5),16),parseInt(text.slice(5,7),16));
  return canonical(text,COLORS,colorAliases,NO_COLOR);
}
function warmthOf(value) {
  const v = typeof value === 'string' && /^[1-5]$/.test(value.trim()) ? Number(value) : value;
  if (typeof v === 'number' && Math.floor(v) === v && v >= 1 && v <= 5)
    return ['轻薄','适中','适中','保暖','厚实'][v-1];
  return canonical(v,WARMTH,warmthAliases,'未知');
}
function properDate(value) {
  const t = str(value,15);
  if (!/^(?:19|20)\d\d-\d\d-\d\d$/.test(t)) return '';
  const d = new Date(t + 'T00:00:00.000Z');
  return Number.isFinite(d.getTime()) && d.toISOString().slice(0,10) === t ? t : '';
}
function safePhoto(value) {
  if (value == null || value === '') return '';
  if (typeof value !== 'string' || value.length > 1024 || /[\u0000-\u001f\u007f\\?#]/.test(value))
    throw new Error('照片路径无效，请重新选取。');
  if (!/^(?:wxfile:\/\/|file:\/\/\/|https?:\/\/(?:usr|tmp)\/|\/(?!\/))[^\/]/i.test(value))
    throw new Error('只保存微信本地照片，请重新选取。');
  if (/(?:^|\/)(?:\.{1,2}|%2e(?:%2e)?)(?:\/|$)/i.test(value)) throw new Error('照片路径无效，请重新选取。');
  return value;
}
function validTime(value) { return typeof value === 'number' && isFinite(value) && value >= 0 && value < 1e14 ? value : 0; }
function normalizeGarment(raw) {
  if (!object(raw) || typeof raw.id !== 'string' || !ID.test(raw.id)) throw new Error('衣物编号无效。');
  const category = categoryOf(raw.category);
  if (str(raw.purchasedAt,30) && !properDate(raw.purchasedAt)) throw new Error('购买日期无效。');
  const name = str(raw.name,48) || str(raw.subcategory,48) || (category === '未分类' ? '未命名衣物' : category);
  const tags = Array.isArray(raw.tags) ? raw.tags.map(t=>str(t,24)).filter(Boolean).slice(0,8) : [];
  return {
    id:raw.id, name, category, color:colorOf(raw.color),
    style:canonical(raw.style,STYLES,styleAliases,'未标记'), warmth:warmthOf(raw.warmth),
    photo:safePhoto(raw.photo), purchasedAt:properDate(raw.purchasedAt),
    subcategory:str(raw.subcategory,28), material:str(raw.material,40), tags,
    createdAt:validTime(raw.createdAt), updatedAt:validTime(raw.updatedAt),
    available:raw.available !== false,
    waterproof:typeof raw.waterproof === 'boolean' ? raw.waterproof : null,
    windproof:typeof raw.windproof === 'boolean' ? raw.windproof : null
  };
}
function requireStore(wxApi, write) {
  if (!wxApi || typeof wxApi.getStorageSync !== 'function' ||
      (write && typeof wxApi.setStorageSync !== 'function')) throw new Error('当前环境不能使用本地衣橱。');
}
function readGarments(wxApi) {
  requireStore(wxApi,false);
  let box;
  try { box = wxApi.getStorageSync(STORAGE_KEY); }
  catch (_) { throw new Error('衣橱读取失败，请稍后再试。'); }
  if (box === undefined || box === null || box === '') return [];
  if (!object(box) || box.version !== 1 || !Array.isArray(box.garments) || box.garments.length > MAX_ITEMS)
    throw new Error('衣橱记录格式异常，未更改原数据。');
  const keys = new Set();
  const garments = box.garments.map(row=>{
    const g = normalizeGarment(row);
    if (keys.has(g.id)) throw new Error('衣橱出现重复记录，未更改原数据。');
    keys.add(g.id);
    return g;
  });
  return garments;
}
function writeGarments(wxApi, garments) {
  try { wxApi.setStorageSync(STORAGE_KEY,{version:1,garments}); }
  catch (_) { throw new Error('衣橱没有保存成功，请检查微信存储空间后重试。'); }
}
function saveGarment(wxApi, raw) {
  requireStore(wxApi,true);
  if (!object(raw)) throw new Error('没有可保存的衣物。');
  const garments = readGarments(wxApi);
  const now = Date.now();
  let id = raw.id;
  if (id == null || id === '') {
    do { serial = (serial+1)%1000000; id = 'g_'+now.toString(36)+'_'+serial.toString(36); }
    while (garments.some(g=>g.id===id));
  }
  const index = garments.findIndex(g=>g.id===id);
  if (index < 0 && garments.length >= MAX_ITEMS) throw new Error('本地衣橱已满，请先移除一件衣物。');
  const prior = index < 0 ? {} : garments[index];
  const saved = normalizeGarment(Object.assign(Object.create(null),prior,raw,{id,createdAt:prior.createdAt||now,updatedAt:now}));
  if (index < 0) garments.unshift(saved); else garments[index] = saved;
  writeGarments(wxApi,garments);
  return normalizeGarment(saved);
}
function deleteGarment(wxApi,id) {
  requireStore(wxApi,true);
  if (typeof id !== 'string' || !ID.test(id)) return false;
  const garments = readGarments(wxApi);
  const kept = garments.filter(g=>g.id!==id);
  if (kept.length === garments.length) return false;
  writeGarments(wxApi,kept);
  return true;
}
function finite(o, keys, lo, hi) {
  for (const key of keys) {
    const x = o[key];
    if (typeof x === 'number' && Number.isFinite(x) && x>=lo && x<=hi) return x;
  }
  return null;
}
function readWeather(raw) {
  const v = object(raw) ? raw : {};
  let low = finite(v,['apparentMin','feelsLikeMin'], -75,70);
  let high = finite(v,['apparentMax','feelsLikeMax'], -75,70);
  const t = finite(v,['apparentTemperature','feelsLike'], -75,70);
  if (low!==null && high!==null && low>high) { low = null; high = null; }
  if (low===null && high===null && t!==null) { low=t; high=t; }
  const representative = t!==null ? t : low!==null && high!==null ? (low*0.6+high*0.4) : low!==null ? low : high;
  return {low,high,representative,
    wind:finite(v,['windMax','windSpeed'],0,250), gust:finite(v,['gustMax','windGust'],0,300),
    rain:finite(v,['rainChanceMax','rainProbability','rainChance'],0,100),
    mm:finite(v,['precipitationTotal','precipitation'],0,500),
    stale:v.stale===true, label:str(v.windowLabel,25)};
}
function matched(text,re) {
  const pattern=new RegExp(re.source,re.ignoreCase?'ig':'g');
  for(let hit=pattern.exec(text);hit;hit=pattern.exec(text)){
    if(!/(?:不去|不想(?:去|要)?|不是|不用|无需|没有|不要|别去|不穿|不做|取消了?)\s*$/.test(text.slice(Math.max(0,hit.index-10),hit.index))) return true;
  }
  return false;
}
function settings(plan,mood) {
  const p = str(plan,300), m = str(mood,90), text = [p,m].filter(Boolean).join('，');
  const scenes = SCENES.map(x=>matched(p,x[1])?x[0]:null).filter(Boolean);
  const wantedMood = MOODS.find(x=>matched(m,x[1])) || MOODS.find(x=>matched(p,x[1]));
  const noHeels = /(?:不(?:想|要|能|用)?穿|不要|别(?:穿|选)?|避开|不选)\s*(?:高跟|细跟|坡跟|粗跟)/i.test(text);
  const flats = noHeels || matched(text,/(?:换成|要|想穿|只穿|必须|选|优先|换|配)\s*(?:一双)?(?:平底|低跟)/i) || /^(?:平底鞋|低跟鞋)$/.test(text);
  const sportShoes = matched(text,/(?:换成|要|想穿|只穿|必须|选|优先|换|配)\s*(?:一双)?(?:运动鞋|跑鞋|球鞋)/i);
  const noSkirt = /(?:不(?:想|要|能|用)?穿|不要|别(?:穿|选)?|避开|不选)\s*(?:连衣裙|短裙|长裙|半身裙|裙)/.test(text);
  const noOuter = /(?:不(?:想|要|能|用)?穿|不要|别(?:穿|选)?|避开|不选)\s*(?:外套|大衣|夹克)/.test(text);
  const noShort = /(?:不(?:想|要|能|用)?穿|不要|别(?:穿|选)?|避开|不选)\s*(?:短裤|短裙)/.test(text);
  const bannedColors = COLORS.filter(x=>{ const v=x.endsWith('色')?x.slice(0,-1):x; return new RegExp(
    '(?:不(?:想|要|能|用)?穿|不要|别(?:穿|选)?|避开|不选)\\s*(?:'+x+'|'+v+'(?:衣服|上衣|裤子|鞋|裙子))').test(text); });
  const thermal = matched(text,/怕冷|偏冷|容易冷|暖和点|保暖一些/) ? -3 :
    matched(text,/怕热|偏热|容易热|清凉点|凉快点/) ? 3 : 0;
  return {scenes,scene:scenes[0]||'日常',mood:wantedMood?wantedMood[0]:'',flats,sportShoes,noSkirt,noOuter,noShort,bannedColors,thermal,
    unrecognized:Boolean(text && !scenes.length && !wantedMood && !flats && !sportShoes && !noSkirt && !noOuter && !noShort && !thermal && !bannedColors.length)};
}
function describe(g) { return [g.name,g.subcategory,g.material,g.tags.join(' ')].join(' '); }
function proof(g,key, positive,negative) {
  if (g[key]!==null) return g[key];
  const text=describe(g);
  return !negative.test(text) && positive.test(text);
}
function waterproof(g) { return proof(g,'waterproof',/防水|雨靴|waterproof|rain boot/i,/不防水|非防水|防水(?:性)?未知|not waterproof/i); }
function windproof(g) { return proof(g,'windproof',/防风|windproof|windbreaker/i,/不防风|非防风|防风(?:性)?未知|not windproof/i); }
function allowed(g,s) {
  const d=describe(g), c=g.category;
  if(!g.available || c==='未分类' || c==='配饰' || s.bannedColors.indexOf(g.color)>=0) return false;
  if(s.noSkirt && (c==='连衣裙' || (c==='下装' && /裙|skirt/i.test(d)))) return false;
  if(s.noShort && c==='下装' && SHORT.test(d)) return false;
  if(s.noOuter && c==='外套') return false;
  if(c==='鞋履') {
    if((s.flats||s.sportShoes) && HIGH_HEEL.test(d)) return false;
    if(s.sportShoes && !TRAINER.test(d)) return false;
    if(s.flats && !FLAT.test(d)) return false;
  }
  return true;
}
function fitColor(items) {
  const known=items.filter(g=>g.color!==NO_COLOR);
  const accent=new Set(known.filter(g=>!NEUTRAL.has(g.color)).map(g=>g.color));
  if(known.length<2) return 0;
  if(accent.size>2) return -4;
  if(accent.size===2) return -1;
  return 2;
}
function weightTarget(temp, outer) {
  if (temp===null) return null;
  if (outer) return temp < 3 ? 3 : temp < 10 ? 2 : temp < 15 ? 1 : 0;
  return temp < 5 ? 3 : temp < 12 ? 2 : temp < 21 ? 1 : 0;
}
function heat(g) { const n=WARMTH.indexOf(g.warmth); return n>=0 && n<4 ? n : null; }
function entryScore(g,s,adjusted,wet,windy) {
  const target=weightTarget(adjusted,g.category==='外套'), value=heat(g), d=describe(g);
  let points=AFFINITY[s.scene][g.style]||0;
  for(const scene of s.scenes) if(scene!==s.scene) points+=(AFFINITY[scene][g.style]||0)*0.3;
  if(target!==null) points+=value===null?-2: (3-Math.abs(target-value)*3.5)*(g.category==='鞋履'?0.65:1);
  if(adjusted!==null && adjusted<13 && SHORT.test(d) && (g.category==='下装'||g.category==='连衣裙')) points-=6;
  if(adjusted!==null && adjusted<13 && OPEN_SHOE.test(d) && g.category==='鞋履') points-=7;
  if(windy && g.category==='外套' && windproof(g)) points+=5.5;
  if(wet && (g.category==='外套'||g.category==='鞋履')) {
    if(waterproof(g)) points+=11;
    if(OPEN_SHOE.test(d)||/麂皮|翻毛|浅色帆布|suede/i.test(d)) points-=6;
  }
  if(s.mood==='舒服' && (g.style==='休闲'||g.style==='运动'||FLAT.test(d))) points+=2;
  if(s.mood==='清爽' && ['白色','米色','蓝色','绿色','粉色'].indexOf(g.color)>=0) points+=2;
  if(s.mood==='低调' && NEUTRAL.has(g.color)) points+=2;
  if(s.mood==='温柔' && (g.style==='甜美'||['米色','粉色','紫色','白色'].indexOf(g.color)>=0)) points+=2;
  if(s.mood==='有亮点' && VIVID.has(g.color)) points+=1.6;
  return points;
}
function chooseOutfit(garments,options) {
  const opts=object(options)?options:{}, s=settings(opts.plan,opts.mood), w=readWeather(opts.weather);
  const used=w.representative!==null, adjusted=used?w.representative+s.thermal:null;
  const width=w.low!==null && w.high!==null ? w.high-w.low:null;
  const windy=(w.wind!==null && w.wind>=27)||(w.gust!==null&&w.gust>=40);
  const wet=(w.rain!==null && w.rain>=55)||(w.mm!==null && w.mm>=0.5);
  const needOuter=!s.noOuter && ((adjusted!==null && adjusted<17) || (width!==null && width>=8 && w.low<18)
    || (windy && (adjusted===null||adjusted<22)) || (wet && (adjusted===null||adjusted<21)));
  const warnings=[];
  if(!used) warnings.push('暂时没有可用的体感温度，先按衣橱和场合搭配。');
  else if(w.stale) warnings.push('当前使用上次获取的预报，出门前请留意更新。');
  if(s.unrecognized) warnings.push('未识别出可用的场合、心情或穿搭限制，先按日常安排搭配。');
  function result(status,items,reason,missing) {
    return {status,items,reason,missing,weatherUsed:used,warnings:warnings.slice()};
  }
  const excluded=new Set(Array.isArray(opts.exclude)?opts.exclude.filter(x=>typeof x==='string'):
    (typeof opts.exclude==='string'?[opts.exclude]:[]));
  const locks={};
  if(object(opts.locks)) for(const key of Object.keys(opts.locks)){
    const cat=categoryOf(key), v=opts.locks[key];
    if(CATEGORIES.indexOf(cat)<5 && typeof v==='string' && ID.test(v)) locks[cat]=v;
  }
  const rawSwap=categoryOf(opts.swapCategory);
  const swap=CATEGORIES.indexOf(rawSwap)<5?rawSwap:null;
  const all=[];
  const seen=new Set();
  for(const row of (Array.isArray(garments)?garments.slice(0,MAX_ITEMS):[])){
    try { const g=normalizeGarment(row); if(seen.has(g.id)) continue; seen.add(g.id);
      if(!excluded.has(g.id) && allowed(g,s)) all.push(g);
    } catch (_) { /* Unusable input is never recommended. Durable reads surface schema errors separately. */ }
  }
  const groups={};
  for(const cat of CATEGORIES.slice(0,5)) {
    groups[cat]=all.filter(g=>g.category===cat && (!OWN(locks,cat)||locks[cat]===g.id))
      .map((g,i)=>({g,n:entryScore(g,s,adjusted,wet,windy),i}))
      .sort((a,b)=>b.n-a.n||a.i-b.i).slice(0,7);
    if(OWN(locks,cat)&&!groups[cat].length) return result('missing_items',[],'固定单品与当前条件冲突，未改变原搭配。',[cat]);
  }
  if(swap && !groups[swap].length) return result('missing_items',[],'没有另一件符合条件的'+swap+'，已保留原搭配。',[swap]);
  const requiresDress=Boolean(locks['连衣裙']||swap==='连衣裙');
  const requiresParts=Boolean(locks['上衣']||locks['下装']||swap==='上衣'||swap==='下装');
  if(requiresDress && requiresParts) return result('missing_items',[],'连衣裙与上下装不能同时固定。',[]);
  const recipe=[];
  const add=(core,expected)=>recipe.push({core,expected});
  if(!requiresParts && groups['连衣裙'].length) for(const g of groups['连衣裙']) add([g],['连衣裙']);
  if(!requiresDress) {
    const tops=groups['上衣'].length?groups['上衣']:[null], bottoms=groups['下装'].length?groups['下装']:[null];
    for(const a of tops) for(const b of bottoms) add([a,b].filter(Boolean),['上衣','下装']);
  }
  const takeOuter=needOuter||swap==='外套'||Boolean(locks['外套']);
  const outer=takeOuter&&groups['外套'].length?groups['外套']:[null];
  const shoes=groups['鞋履'].length?groups['鞋履']:[null];
  let best;
  for(const r of recipe) for(const o of outer) for(const h of shoes) {
    const picked=r.core.concat(o?[o]:[],h?[h]:[]), items=picked.map(x=>x.g);
    if(swap && !items.some(g=>g.category===swap)) continue;
    const have=new Set(items.map(g=>g.category));
    const missing=r.expected.concat(needOuter?['外套']:[],['鞋履']).filter(cat=>!have.has(cat));
    let score=r.core.reduce((n,v)=>n+v.n,0)/Math.max(1,r.core.length)+fitColor(items)-missing.length*35;
    if(o) score+=o.n*0.7;
    if(h) score+=h.n*0.65;
    if(s.mood==='有亮点' && new Set(items.filter(g=>VIVID.has(g.color)).map(g=>g.color)).size===1) score+=1.6;
    if(r.core.some(x=>x.g.style==='正式') && r.core.some(x=>x.g.style==='运动')) score-=6;
    if(!best || score>best.score) best={items,missing,score};
  }
  if(!best || !best.items.length) return result('missing_items',[],
    '衣橱还没有满足条件的单品。先加入上衣、下装和鞋履，或连衣裙和鞋履。',
    best?best.missing:['上衣','下装','鞋履']);
  const jacket=best.items.find(g=>g.category==='外套'), footwear=best.items.find(g=>g.category==='鞋履');
  if(best.missing.length) warnings.push('还缺少'+best.missing.join('、')+'，这不是完整的一套。');
  if(adjusted!==null && adjusted<17 && s.noOuter) warnings.push('已按要求不加外套，较凉时段可能偏冷。');
  if(used && best.items.some(g=>heat(g)===null)) warnings.push('有单品的保暖程度未确认，出门前请看一下。');
  if(adjusted!==null && adjusted<8 && !(jacket && heat(jacket)!==null&&heat(jacket)>=2))
    warnings.push('衣橱里没有确认足够保暖的外搭，低温时请加一层。');
  if(adjusted!==null && adjusted>=25 && best.items.some(g=>g.category!=='鞋履'&&heat(g)!==null&&heat(g)>=2))
    warnings.push('现有符合条件的衣物偏厚，可能会热。');
  if(wet && (!footwear||!waterproof(footwear))) warnings.push(footwear&&footwear.waterproof===false?
    '可能下雨，所选鞋履已标为不防水。':'可能下雨，鞋履防水性未确认。');
  if(windy && jacket && !windproof(jacket)) warnings.push('风较大，所选外搭的防风性未确认。');
  const parts=[];
  if(used) parts.push(w.low!==null && w.high!==null && Math.round(w.low)!==Math.round(w.high) ?
    '按体感 '+Math.round(w.low)+'–'+Math.round(w.high)+'°C' : '按约 '+Math.round(w.representative)+'°C 体感');
  if(width!==null&&width>=8&&jacket) parts.push('温差大，外搭可随时穿脱');
  else if(jacket && windy) parts.push('风较大，留一层外搭');
  else if(jacket && needOuter) parts.push('较凉时段加一层外搭');
  if(wet && footwear && waterproof(footwear)) parts.push('可能下雨，优先选已标作防水或雨靴的鞋履');
  if(s.scenes.length) parts.push('兼顾'+s.scenes.slice(0,2).join('和'));
  if(s.mood) parts.push('整体偏'+s.mood);
  if(s.flats && footwear) parts.push('选了已标记的平底或低跟鞋');
  const reason=parts.length?parts.join('，')+'。':'从现有衣橱配了一组日常穿搭。';
  return result(best.missing.length?'missing_items':used?'ready':'needs_weather',best.items,reason,best.missing);
}

function rgbColor(r,g,b) {
  const max=Math.max(r,g,b), min=Math.min(r,g,b), d=max-min;
  if(max<63) return '黑色';
  if(min>221) return '白色';
  if(d<22 || d<35&&max<118) return '灰色';
  const h=(((max===r?(g-b)/d:max===g?2+(b-r)/d:4+(r-g)/d)*60)+360)%360;
  if(h<15) return (max>161 && min>90 && d<125)?'粉色':'红色';
  if(h<48) return max<144?'棕色': d<80?'米色':'橙色';
  if(h<72) return d<48?'米色':'黄色';
  if(h<175) return '绿色';
  if(h<253) return max<139?'藏蓝':'蓝色';
  if(h<306) return '紫色';
  return max>155?'粉色':'紫色';
}
function inferPhotoColor(rgba,width,height) {
  if(!rgba || !Number.isInteger(width)||!Number.isInteger(height)||width<4||height<4||
      width*height>2000000||rgba.length!==width*height*4) return null;
  const step=Math.max(1,Math.floor(Math.sqrt(width*height/6000)));
  const first=Object.create(null), edge=Object.create(null);
  let coreN=0,edgeN=0;
  for(let y=0;y<height;y+=step) for(let x=0;x<width;x+=step){
    const i=(y*width+x)*4;
    if(!Number.isFinite(rgba[i])||!Number.isFinite(rgba[i+1])||!Number.isFinite(rgba[i+2])||
        !Number.isFinite(rgba[i+3])||rgba[i+3]<110) continue;
    const key=rgbColor(rgba[i],rgba[i+1],rgba[i+2]);
    if(x>=width*0.21&&x<width*0.79&&y>=height*0.18&&y<height*0.82){
      first[key]=(first[key]||0)+1; coreN++;
    } else { edge[key]=(edge[key]||0)+1; edgeN++; }
  }
  if(coreN<5) return null;
  const scores=Object.keys(first).map(key=>{
    const share=first[key]/coreN, surround=edgeN?(edge[key]||0)/edgeN:0;
    return {key,share,score:share*(1-Math.min(0.45,surround*0.55))};
  }).sort((a,b)=>b.score-a.score);
  if(!scores.length||scores[0].share<0.45||(scores[1]&&scores[0].score-scores[1].score<0.13)) return null;
  return scores[0].key;
}

module.exports={STORAGE_KEY,CATEGORIES,COLORS,STYLES,WARMTH,normalizeGarment,readGarments,saveGarment,deleteGarment,chooseOutfit,inferPhotoColor};
