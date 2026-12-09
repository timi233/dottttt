/* Local wardrobe conversation planner. Pure functions, no network or synthetic inventory. */
(function (root, make) {
  'use strict';
  const api = make();
  if (root) root.WardrobeStylist = api;
  if (typeof module === 'object' && module.exports) module.exports = api;
})(typeof window === 'object' ? window : null, function () {
  'use strict';
  const slots = {
    shoes: /鞋|高跟|平底|靴|乐福|球鞋|sneakers?/i,
    outer: /外套|大衣|风衣|羽绒服|棉服|冲锋衣|夹克|西装外套/,
    dress: /连衣裙|连身裙|吊带裙/, bottom: /裤|下装|半身裙|短裙|长裙/,
    top: /上衣|内搭|衬衫|卫衣|毛衣|针织衫|T恤|t-shirt/i
  };
  const cn = {shoes:'鞋', outer:'外套', dress:'连衣裙', bottom:'下装', top:'上衣'};
  const occasionRules = [
    ['formal', /婚礼|晚宴|酒会|颁奖|正式场合|正装/],
    ['work', /通勤|上班|开会|会议|见客户|见顾客|面试|办公室|商务|出差|工作/],
    ['date', /约会|见对象|约了人|逛街|聚餐|喝咖啡|晚餐|见朋友/],
    ['sport', /徒步|爬山|跑步|骑行|登山|健身|打球|运动(?!鞋|服|裤|装)/],
    ['daily', /日常|在家|居家|买菜|散步|随便穿/]
  ];
  const moodRules = [
    ['comfort', /舒服|舒适|轻松|放松|宽松|自在|走.{0,2}(?:很多|好多|很久|不少|一天)|久站|不累脚/],
    ['fresh', /清爽|清新|明快/], ['calm', /低调|简约|稳重|安静|克制|素雅/],
    ['bold', /活泼|吸睛|亮眼|醒目|个性|有亮点|亮一点/]
  ];
  const colorLex = {black:'黑',white:'白',gray:'灰',beige:'米色|奶油|卡其|杏色',navy:'藏蓝|深蓝',brown:'棕|咖啡色|褐',blue:'蓝',green:'绿',red:'红',pink:'粉',purple:'紫',yellow:'黄',orange:'橙'};
  const norm = x => typeof x === 'string' ? x.normalize('NFKC').replace(/\s+/g,' ').trim().slice(0,360) : '';
  const split = s => s.split(/[。，,、；;！!\n]|(?:但是|不过|改为|改成|而是)/).map(x=>x.trim()).filter(Boolean);
  const neg = /(?:不(?:是|去|要|必|想|用|需要|再|打算|打算去|喜欢|适合|穿|选)?|别|取消|避免|避开|无需|没有)(?:再|去|穿|选|那么|那么的|太|在|要)?\s*$/;
  function matches(s, rules) {
    const result = [];
    for (const [key, re] of rules) {
      for (const m of s.matchAll(new RegExp(re.source,'gi'))) {
        const before = s.slice(0,m.index), after = s.slice(m.index+m[0].length);
        const negative = neg.test(before) || /^\s*(?:取消了?|不去了|先不去了|改天了)/.test(after);
        result.push({key, index:m.index, negative});
      }
    }
    return result.sort((a,b)=>a.index-b.index);
  }
  function newTag(input, rules, old) {
    const ms = matches(input,rules);
    const pos = ms.filter(x=>!x.negative && !ms.some(y=>y.index>x.index && y.key===x.key && y.negative));
    if (pos.length) {
      // For two genuine appointments, keep both in text, use the more restrictive occasion.
      return (rules===occasionRules ? rules.map(([k])=>k).find(k=>pos.some(m=>m.key===k)) : pos.at(-1).key);
    }
    return ms.some(x=>x.key===old && x.negative) ? null : old || null;
  }
  function categoryOf(s) {
    const hit = Object.keys(slots).filter(k=>slots[k].test(s));
    return hit.length===1 ? hit[0] : null;
  }
  const keepOthers = /其[他它余].{0,5}(?:别动|不动|先不动|照旧|保留|不[要用必]?换|不[要用必]?动|不变)|剩下的.{0,3}(?:别动|不变)|只(?:想|要|用|需)?(?:换|改|动|调整)/;
  const whole = /换(?:一|另|整|全|个|一整|全新)*套|整套.{0,3}(?:重搭|重来|换掉|换|重选)|重新(?:搭(?:配)?|来一套|选一套)|重新开始|从头(?:搭|来)|换个搭配|换个方案/;
  const positiveChange = /换|改|调整|替换|挑|搭|穿|选|要|保暖|防水|防风|[厚薄暖凉轻]一?[些点]|舒服|舒适|休闲|正式|低调|鲜艳/;
  const explicitReset = /从头(?:搭|来|开始)|清空.{0,4}(?:要求|偏好|条件)|忽略.{0,5}(?:刚才|上次|之前).{0,5}(?:要求|条件)|重新开始|(?:之前|刚才)的?(?:要求|条件).{0,3}(?:不算|作废|不要了)/;
  const explicitUndo = /^(?:请|帮我|给我|先|能不能|可以|我想|还是|把|让|这次|刚才|上一步|刚换的|那双|这双|那件|这件|的|那个|一下|\s)*(?:撤[销回]|返回上一步|回到上一步|恢复上一步|回到上一套|换回(?:去|来|上一套)?|恢复(?:原样|之前的|原来那套))(?:一下|吧|了|上一步|刚才的|刚才那套|刚才|上一套|这一步)?[。.!！]?$/;
  function criteriaOf(s,category) {
    const o = {};
    if (category==='shoes' && (/(?:平底|不累脚|不[要想穿用]*高跟|别(?:穿|选|给我)?高跟|避免高跟|避开高跟)/.test(s)) && !/(?:不要|不穿|别穿|不想穿|避免|避开)平底/.test(s)) o.heel='flat';
    if (/(?:厚|暖和|暖|保暖)(?:一?[点些]|些|点儿|点|一些|一点儿)|更(?:厚|暖和|暖|保暖)|厚实|太薄|有点冷|怕冷|厚的/.test(s)) o.warmthDelta=1;
    if (/(?:薄|凉快|凉爽)(?:一?[点些]|点儿|一些|一点儿)|更(?:薄|凉快)|太厚|有点热|怕热|薄的/.test(s)) o.warmthDelta=-1;
    if (/防水|雨靴/.test(s) && !/不(?:必|需(?:要)?|用|要)防水|不防水/.test(s)) o.waterproof=true;
    if (/防风/.test(s) && !/不(?:必|需(?:要)?|用|要)防风|不防风/.test(s)) o.windproof=true;
    if (/运动鞋|跑鞋|球鞋/.test(s) && !/(?:不要|不穿|别穿|不想穿)(?:运动鞋|跑鞋|球鞋)/.test(s)) o.trainers=true;
    const styles = [['formal',/正式|正装/],['smart',/干练|商务|利落/],['casual',/休闲|随意/]];
    for(const [k,re] of styles) if(matches(s,[[k,re]]).some(m=>!m.negative)) o.style=k;
    const pattern = Object.entries(colorLex).flatMap(([key,v])=>v.split('|').map(term=>[term,key])).sort((a,b)=>b[0].length-a[0].length);
    for(const m of s.matchAll(new RegExp(pattern.map(x=>x[0]).join('|'),'g'))) {
      const k=pattern.find(x=>x[0]===m[0])[1], avoid=neg.test(s.slice(0,m.index));
      const list=avoid?'avoidColors':'colors'; (o[list] ||= []).push(k);
    }
    return o;
  }
  function fold(old,input,occasion,mood,category,crit) {
    let prev = split(old);
    // Explicit updates supersede the affected dimension, while retaining independent requirements.
    const os = matches(input,occasionRules), ms = matches(input,moodRules);
    if(os.length) prev = prev.map(x=>x.replace(new RegExp(occasionRules.map(r=>r[1].source).join('|'),'g'),' '));
    if(ms.length) prev = prev.map(x=>x.replace(new RegExp(moodRules.map(r=>r[1].source).join('|'),'g'),' '));
    if(crit.heel || crit.trainers) prev=prev.map(x=>x.replace(/(?:不要|不穿|换成|要|穿)?(?:平底鞋|高跟鞋|运动鞋|球鞋|跑鞋)/g,' '));
    if(crit.warmthDelta) prev=prev.map(x=>category && categoryOf(x)!==category?x:x.replace(/(?:再|更)?(?:厚|薄|暖和|凉快|保暖)(?:一?[点些]|点儿)?/g,' '));
    if ((crit.colors||crit.avoidColors) && category) prev=prev.filter(x=>categoryOf(x)!==category || !matches(x,Object.entries(colorLex).map(([k,r])=>[k,new RegExp(r)])).length);
    const additional = split(input).filter(x=>!keepOthers.test(x)||!!categoryOf(x)||matches(x,occasionRules).length||matches(x,moodRules).length);
    const clauses=[...new Set([...prev,...additional].map(x=>x.trim()).filter(x=>x && !/^(?:明[天晚]|今[天晚]|晚上|下午|白天|其他|其余|先|要去|去|一(?:双|件|点))$/.test(x)))];
    return clauses.slice(-9).join('，').slice(-560);
  }
  function plan(value,previous={},outfit=[]) {
    const input=norm(value); const prior=previous && typeof previous==='object'?previous:{};
    const old=norm(prior.text); const taggedOcc=occasionRules.some(r=>r[0]===prior.occasion)?prior.occasion:null;
    const taggedMood=moodRules.some(r=>r[0]===prior.mood)?prior.mood:null;
    const base={text:old,category:null,keep:false,criteria:{},occasion:taggedOcc,mood:taggedMood};
    const out=(kind,reply,extra={})=>({...base,kind,reply,...extra});
    if(!input) return out('help','说一句明天的安排，或告诉我哪一件想换。');
    const compact=input.replace(/[?？。！!~～\s]+$/,'');
    const mutable=input.replace(/(?:鞋子?|外套|上衣|下装|裤子|连衣裙)先?(?:不用换|不要换|别换|别动|不用动|不动|不换|保留|照旧|不变)[，,。；;]\s*(?=.{0,6}(?:换|改|调整))/g,'');
    const cat=categoryOf(mutable);
    const noAction=/(?:先)?(?:不(?:要|用|想|必|能|需要|再)?|别|暂缓)(?:帮我|给我|再|去)?(?:存(?:下|起来)?|收(?:藏|下)|保存|记下|确定|撤销|撤回|回退|换回|重来|重新开始)|不要就这套/;
    if(noAction.test(input)) return out('help','好，保持现在这样。');
    if(/(?:保存好了吗|保存了吗|保存了没|怎么(?:存|保存)|是否(?:要)?保存|能(?:保存|撤销)吗|什么(?:时候|叫)保存)/.test(input)) return out('help','说「就这套」可以留下这身，说「撤回」可以退回上一次搭配。');
    if(explicitUndo.test(compact) || (cat && /(?:换回(?:来|去|上一|原来|之前|刚才)|恢复(?:到)?(?:原来|之前|刚才)|撤回|撤销)/.test(input))) {
      return out('undo',cat?'只找回上一版的'+cn[cat]+'。':'回到上一次搭配。',{category:cat,keep:!!cat});
    }
    if(/^(?:(?:好[啊的]?|行|嗯|那|那就|请|帮我|我想|给我|明天|今天|决定了|那明天)[，,！!。\s]*)*(?:就(?:穿|选|定|要)?这(?:一)?[身套]|选定这套|定下这套|存下来|收藏(?:这(?:一)?[身套])?|保存(?:下[来]?|这(?:一)?[身套](?:搭配)?|搭配)?|记下这套)(?:吧|了|啦|好了)?$/.test(compact)) return out('save','留下当前这套。');
    if((/(?:先)?(?:不(?:要|用|想|必)?|别)(?:再)?(?:换成|改成|替换|重新搭|重搭)/.test(input) || /(?:不|别)(?:要|用|想|必|再)?(?:换|改|动)(?:了|这套|搭配)?(?:[。！!，,]|$)/.test(mutable)) && !keepOthers.test(input)) return out('help','这套先不动。');
    if(/^(?:怎么用|帮助|你能做什么|你会什么|能帮我什么|help|为什么这样搭|为什么这样穿)$/.test(compact)) return out('help','告诉我明天去哪儿；有一件不合适，可以直接说「鞋换成平底的」。');
    // A wish about an unsupported asset must never turn into an outfit rewrite.
    if(/买(?:一|几|个|件|双|点|衣服)|下单|购物|支付|洗衣|提醒我|设置提醒|闹钟|发给|删除|清空衣橱|发型|项链|耳环|首饰|包包|手袋|围巾|手表|美甲|妆容/.test(input)) return out('unknown','这一项我还不能替你处理，当前搭配没动。可以先从衣橱里换一件。');
    const reset=explicitReset.test(input), prev=reset?'':old;
    const occasion=newTag(input,occasionRules,reset?null:taggedOcc), mood=newTag(input,moodRules,reset?null:taggedMood);
    const actual=(Array.isArray(outfit)?outfit:[]).map(x=>x&&x.category).filter(x=>cn[x]);
    const wholeChange=whole.test(input), limited=keepOthers.test(input);
    const specific=Object.keys(slots).filter(k=>slots[k].test(mutable));
    // Do not silently reroll two slots while claiming to preserve the others.
    if(specific.length>1 && limited && !wholeChange) return out('help','先换哪一件？我会把其他单品留下。');
    let target=cat; const tagged=matches(input,occasionRules).length || matches(input,moodRules).length;
    if(!target && limited && tagged) target=['outer','top','dress','shoes','bottom'].find(k=>actual.includes(k)) || null;
    if(!target && limited) return out('help','其他单品先不动。你想先调整哪一件？');
    // “鞋别动” is a lock, not a request to replace the shoe.
    if(target && !limited && (new RegExp('(?:'+slots[target].source+').{0,4}(?:别动|不[要用]?动|不[要用]?换|保留|照旧|不变)').test(input)||/^(?:保留|锁住|固定|别动|别换)/.test(input))) return out('help','现有搭配没动。可以说「只换外套」来保留其余单品。');
    const c=criteriaOf(input,target);
    const omitWholeSlot=/(?:不(?:要|想|用)?穿|不带|不要|不选|避免|别穿)(?:任何)?(?:外套|大衣|夹克|裙子|连衣裙|半身裙|短裙|短裤)/.test(input);
    if (omitWholeSlot && limited) return out('help','这个要求可能要连同别的单品一起调整，先保持原样。');
    const intentBearing=tagged||wholeChange||reset||(target&&(positiveChange.test(input)||Object.keys(c).length))||/(?:推荐|搭一套|搭配一下|怎么穿|穿什么|穿啥|出门穿|帮我搭|天气穿搭|简单点|怕冷|怕热|走很多路|温差|会下雨|要下雨|不穿裙|不要裙|不要外套)/.test(input);
    if(!intentBearing) return out('unknown','这句我还没把握，先不改。你可以说「明晚约会」或「只换鞋」。');
    const text=fold(prev,input,occasion,mood,target,c);
    if(target&&!wholeChange&&!omitWholeSlot&&(limited||!tagged||!!cat)) return out('swap','只调整'+cn[target]+'，其他单品保留。',{text,category:target,keep:true,criteria:c,occasion,mood});
    return out('recommend',wholeChange?'从衣橱重新搭一套。':'按你刚说的安排，从衣橱里搭一套。',{text,criteria:c,occasion,mood});
  }
  return Object.freeze({plan});
});

