'use strict';
/* Local first-party history and matching rules for 「选择一下明天」. */
const CHOICE_STORAGE_KEY = 'tomorrow-wardrobe.choices.v1';
const MAX_ENTRIES = 1000;
const CHOICE_LIMITS = Object.freeze({ city:60, district:60, mall:80, venue:80, detail:140 });
const ID = /^[a-zA-Z0-9_-]{1,90}$/;
const KINDS = ['food','play'];
const RATINGS = ['liked','disliked'];
const OWN = (o,k) => Object.prototype.hasOwnProperty.call(o,k);
const validKind = k => KINDS.indexOf(k) >= 0;
const object = o => o !== null && typeof o === 'object' && !Array.isArray(o);
let serial = 0;

function tidy(value) {
  if (typeof value !== 'string') return '';
  // WX JavaScript engines with String.normalize also fold equivalent Unicode
  // compositions. Preserve actual words and punctuation for display.
  const t = typeof value.normalize === 'function' ? value.normalize('NFKC') :
    value.replace(/[\uff01-\uff5e]/g,x=>String.fromCharCode(x.charCodeAt(0)-0xfee0));
  return t.replace(/[\s\u0000-\u001f\u007f\u200b\ufeff]+/g,' ').trim();
}
function bounded(value,max,label) {
  const t=tidy(value);
  if (t.length>max) throw new Error(label+'太长，请缩短后再试。');
  return t;
}
function keyOf(value) {
  return tidy(value).toLowerCase()
    .replace(/([\u3400-\u9fff]) (?=[\u3400-\u9fff])/g,'$1');
}
function cityKey(value) {
  const t=keyOf(value);
  return /^[\u3400-\u9fff]{2,}市$/.test(t) ? t.slice(0,-1) : t;
}
function districtKey(value) {
  const t=keyOf(value);
  return /^[\u3400-\u9fff]{2,}区$/.test(t) ? t.slice(0,-1) : t;
}
function parseVisit(value) {
  if (typeof value === 'number' && Number.isSafeInteger(value) && value>=-2209050000000 && value<1e14) return value;
  const text=typeof value==='string'?value.trim():'';
  const m=/^(19\d\d|20\d\d)-(\d\d)-(\d\d)$/.exec(text);
  if (m) {
    const y=Number(m[1]), month=Number(m[2])-1, d=Number(m[3]);
    // A date chosen in a WX picker refers to the device's day, not UTC.
    const local=new Date(y,month,d,12);
    if(local.getFullYear()===y && local.getMonth()===month && local.getDate()===d) return local.getTime();
  }
  throw new Error('到访日期无效，请重新选择。');
}
function normalize(raw) {
  if (!object(raw)||typeof raw.id!=='string'||!ID.test(raw.id)||!validKind(raw.kind))
    throw new Error('记录格式无效。');
  if (RATINGS.indexOf(raw.rating)<0) throw new Error(raw.kind==='food'?'请选择好吃或不好吃。':'请选择好玩或不好玩。');
  const kind=raw.kind, city=bounded(raw.city,CHOICE_LIMITS.city,'城市'),
    district=bounded(raw.district,CHOICE_LIMITS.district,'区县');
  // An outing can optionally record its actual mall; this anchors a joint plan.
  const mall=bounded(raw.mall,CHOICE_LIMITS.mall,'商场');
  const venue=bounded(raw.venue,CHOICE_LIMITS.venue,kind==='food'?'餐厅':'地点');
  const detail=bounded(raw.detail,CHOICE_LIMITS.detail,kind==='food'?'餐食':'游玩内容');
  if(!city) throw new Error('请填写城市。');
  if(kind==='food'&&!mall) throw new Error('请填写商场。');
  if(kind==='play'&&!district) throw new Error('请填写区县。');
  if(!venue) throw new Error(kind==='food'?'请填写餐厅。':'请填写游玩地点。');
  if(kind==='food'&&!detail) throw new Error('请填写吃了什么。');
  return {id:raw.id,kind,city,mall,district,venue,detail,rating:raw.rating,visitedAt:parseVisit(raw.visitedAt)};
}
function newestFirst(entries, time=(entry)=>entry.visitedAt) {
  return entries.map((entry,index)=>({entry,index,time:time(entry)}))
    .sort((a,b)=>b.time-a.time || a.index-b.index)
    .map(x=>x.entry);
}

function createChoiceStore(wxLike) {
  if(!wxLike||typeof wxLike.getStorageSync!=='function'||typeof wxLike.setStorageSync!=='function')
    throw new Error('当前环境不能保存到访记录。');
  function read() {
    let raw;
    try { raw=wxLike.getStorageSync(CHOICE_STORAGE_KEY); }
    catch (_) { throw new Error('到访记录读取失败，请稍后再试。'); }
    if(raw===undefined||raw===null||raw==='') return [];
    if(!object(raw)||raw.version!==1||!Array.isArray(raw.entries)||raw.entries.length>MAX_ENTRIES)
      throw new Error('到访记录格式异常，未修改原数据。');
    try {
      const seen=new Set();
      return raw.entries.map(row=>{
        const entry=normalize(row);
        if(seen.has(entry.id)) throw new Error('duplicate');
        seen.add(entry.id);
        return entry;
      });
    } catch (_) { throw new Error('到访记录格式异常，未修改原数据。'); }
  }
  function write(entries) {
    try { wxLike.setStorageSync(CHOICE_STORAGE_KEY,{version:1,entries}); }
    catch (_) { throw new Error('到访记录未保存，请检查微信存储空间后重试。'); }
  }
  function list(kind) {
    if(kind!==undefined&&!validKind(kind)) throw new Error('到访记录类型无效。');
    return newestFirst(read().filter(e=>kind===undefined||e.kind===kind));
  }
  function save(entry) {
    if(!object(entry)) throw new Error('没有可保存的到访记录。');
    const rows=read();
    let id=entry.id;
    const updating=id!==undefined&&id!==null&&id!=='';
    const existing=updating?rows.find(r=>r.id===id):null;
    if(updating&&!existing) throw new Error('找不到要修改的到访记录。');
    const now=Date.now();
    if(!updating) {
      if(rows.length>=MAX_ENTRIES) throw new Error('本地到访记录已满，请先删除不需要的记录。');
      do { serial=(serial+1)%1000000; id='choice_'+now.toString(36)+'_'+serial.toString(36); }
      while(rows.some(x=>x.id===id));
    }
    if(existing&&OWN(entry,'kind')&&entry.kind!==existing.kind) throw new Error('不能修改记录类型。');
    const e=normalize(Object.assign(Object.create(null),existing||{visitedAt:now},entry,{id}));
    // For same-day timestamps, the most recent explicit save is the newer
    // judgment. Older dated edits cannot replace a later visit's opinion.
    write([e].concat(rows.filter(r=>r.id!==id)));
    return normalize(e);
  }
  function remove(id) {
    if(typeof id!=='string'||!ID.test(id)) return false;
    const rows=read(), kept=rows.filter(r=>r.id!==id);
    if(kept.length===rows.length) return false;
    write(kept);
    return true;
  }
  return Object.freeze({list,save,remove});
}
function choiceKey(value, field) {
  return field==='city'?cityKey(value):field==='district'?districtKey(value):keyOf(value);
}
function normalizedChoice(raw) {
  let item;
  try { item=normalize(raw); }
  catch (_) { return null; }
  // Direction-control characters are not reliable place/dish labels in a
  // suggestion. Leave an older saved record editable rather than rejecting
  // the whole history on read.
  if([item.city,item.district,item.mall,item.venue,item.detail]
    .some(value=>/[\u202a-\u202e\u2066-\u2069]/.test(value))) return null;
  const c=cityKey(item.city), d=districtKey(item.district), m=keyOf(item.mall), v=keyOf(item.venue);
  // District is optional metadata for a mall meal. A play venue is instead
  // scoped to its actual district and (if supplied) its actual mall.
  const identity=JSON.stringify(item.kind==='food'?
    ['food',c,m,v,keyOf(item.detail)]:['play',c,d,m,v]);
  return {item,c,d,m,v,identity};
}
function latestChoiceRows(rows) {
  const latest=new Map();
  // Stable order keeps the first input on a date tie. Store.list() places a
  // same-day explicit save first so a reversal never revives the old rating.
  for(const row of newestFirst(rows,x=>x.item.visitedAt))
    if(!latest.has(row.identity)) latest.set(row.identity,row);
  return Array.from(latest.values());
}
function drawChoice(entries,scope,rng) {
  const q=object(scope)?scope:{};
  if(!validKind(q.kind)||!Array.isArray(entries)) return null;
  const city=cityKey(q.city), mall=keyOf(q.mall), district=districtKey(q.district);
  if(!city||(q.kind==='food'&&!mall)) return null;
  const matching=[], seenIds=new Set();
  let previous=null;
  for(const raw of entries) {
    const entry=normalizedChoice(raw);
    if(!entry||entry.item.kind!==q.kind||entry.c!==city||seenIds.has(entry.item.id)) continue;
    seenIds.add(entry.item.id);
    const inside=q.kind==='food'?entry.m===mall:!district||entry.d===district;
    if(!inside) continue;
    matching.push(entry);
    if(entry.item.id===q.excludeId) previous=entry.identity;
  }
  let pool=latestChoiceRows(matching).filter(row=>row.item.rating==='liked');
  if(previous&&pool.length>1) pool=pool.filter(row=>row.identity!==previous);
  if(!pool.length) return null;
  if(pool.length===1) return pool[0].item;
  const value=(typeof rng==='function'?rng:Math.random)();
  if(typeof value!=='number'||!Number.isFinite(value)||value<0||value>=1) throw new Error('随机值无效。');
  return pool[Math.floor(value*pool.length)].item;
}

module.exports = {CHOICE_STORAGE_KEY,createChoiceStore,drawChoice,choiceKey,normalizedChoice,latestChoiceRows};
