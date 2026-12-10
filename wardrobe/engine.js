/* A private, rules-based recommendation engine. No network, model or analytics. */
(function(root, make) {
  'use strict';
  const api = make();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.WardrobeEngine = api;
})(typeof window === 'object' ? window : null, function() {
  'use strict';

  const slots = ['top','bottom','dress','outer','shoes'];
  const slotNames = {top:'上衣',bottom:'下装',dress:'连衣裙',outer:'外套',shoes:'鞋'};
  const warmth = {light:0,medium:1,heavy:2};
  const occasions = {daily:'日常',work:'通勤或见客户',date:'约会',sport:'运动',formal:'正式场合'};
  const moods = {comfort:'舒服',fresh:'清爽',calm:'低调',bold:'有亮点'};
  const shades = [
    ['black',/黑|black/i],['white',/白|white/i],['gray',/灰|gr[ae]y|silver/i],
    ['beige',/卡其|米色|奶油|杏|beige|khaki|cream|tan/i],['navy',/藏蓝|深蓝|navy/i],
    ['brown',/棕|褐|咖|brown/i],['blue',/蓝|blue/i],['green',/绿|green|olive/i],
    ['red',/红|red|burgundy/i],['pink',/粉|pink/i],['purple',/紫|purple|lavender/i],
    ['yellow',/黄|yellow/i],['orange',/橙|orange/i]
  ];
  const colorCN = {black:'黑色',white:'白色',gray:'灰色',beige:'米色',navy:'藏蓝',brown:'棕色',
    blue:'蓝色',green:'绿色',red:'红色',pink:'粉色',purple:'紫色',yellow:'黄色',orange:'橙色'};
  const neutral = new Set(['black','white','gray','beige','navy','brown']);
  const bright = new Set(['red','pink','orange','yellow','purple','green']);
  const owned = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const val = (n, lo, hi) => typeof n === 'number' && Number.isFinite(n) && n >= lo && n <= hi ? n : null;
  const str = s => typeof s === 'string' ? s : '';
  const names = item => [item.name, item.subcategory, item.material, ...(Array.isArray(item.tags) ? item.tags : [])].map(str).join(' ');
  const heel = /高跟|细跟|坡跟|粗跟|stiletto|high[- ]?heel|wedge/i;
  const flats = /平底|低跟|运动鞋|跑鞋|球鞋|板鞋|帆布鞋|乐福鞋|马丁靴|loafer|sneaker|flat|running shoes/i;
  const trainers = /运动鞋|跑鞋|球鞋|板鞋|sneaker|running shoes|trainer/i;
  const skirt = /裙|skirt/i;
  const trousers = /裤|牛仔|trouser|pant|jeans/i;
  const openShoe = /露趾|凉鞋|拖鞋|sandal|open[- ]?toe|slipper/i;
  const wetFriendly = /防水|雨靴|waterproof|rain boot/i;
  const rainSensitive = /麂皮|翻毛|浅色帆布|suede/i;
  const windFriendly = /防风|冲锋衣|风衣|windproof|windbreaker/i;
  const shortLeg = /短裤|短裙|shorts|miniskirt/i;
  const isWaterproof = x => x.item.waterproof === true ||
    (x.item.waterproof !== false && !/不防水|防水性未知|not waterproof/i.test(x.desc) && wetFriendly.test(x.desc));
  const isWindproof = x => x.item.windproof === true ||
    (x.item.windproof !== false && !/不防风|not windproof/i.test(x.desc) && windFriendly.test(x.desc));
  const color = value => {
    for (const [key, pattern] of shades) if (pattern.test(str(value))) return key;
    const m = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(str(value).trim());
    if (!m) return null;
    const [r,g,b] = m.slice(1).map(v => parseInt(v,16));
    const max = Math.max(r,g,b), min = Math.min(r,g,b), d = max - min;
    if (max < 55) return 'black';
    if (min > 220) return 'white';
    if (d < 30) return 'gray';
    const h = ((max === r ? (g-b)/d : max === g ? 2+(b-r)/d : 4+(r-g)/d) * 60 + 360) % 360;
    if (h < 12 || h >= 345) return 'red';
    if (h < 50) return max < 155 ? 'brown' : (d < 110 ? 'beige' : 'orange');
    if (h < 73) return 'yellow';
    if (h < 172) return 'green';
    if (h < 256) return max < 130 ? 'navy' : 'blue';
    if (h < 310) return 'purple';
    return 'pink';
  };

  const rules = [
    ['work',/见客户|见顾客|开会|面试|上班|通勤|工作|开工|办公室|商务|work|office|interview/i],
    ['date',/约会|晚餐|聚餐|逛街|喝咖啡|date night/i],
    ['formal',/正式场合|正装|颁奖|婚礼|酒会|晚宴|formal/i],
    ['sport',/运动(?!鞋)|跑步|徒步|健身|骑行|登山|gym|hiking/i],
    ['daily',/日常|居家|买菜|随便穿|daily/i]
  ];
  const moodRules = [
    ['comfort',/舒服|舒适|宽松|自在|懒一点|放松|comfort/i],
    ['fresh',/清爽|清新|明快|轻松一点|fresh/i],
    ['calm',/低调|稳重|安静|简约|克制|calm/i],
    ['bold',/亮眼|亮一点|醒目|个性|活泼|有亮点|bold/i]
  ];
  function keyword(text, pattern) {
    return [...text.matchAll(new RegExp(pattern.source, pattern.flags.replace('g','') + 'g'))].find(match =>
      !/(?:不是|不去|不想(?:去|要)?|无需|不用|不需要|没有|不想要|不要|不必|别(?:去)?|取消了?|避免|不做|不再)(?:太|留着)?\s*$/.test(text.slice(Math.max(0,match.index-9),match.index))) || null;
  }
  function interpret(value) {
    const text = str(value).trim().slice(0, 600);
    const matches = rules.map(([name, p]) => [name,keyword(text,p)]).filter(x => x[1]);
    // Keep chronology for day/evening explanations; prefer the most restrictive setting for fit.
    matches.sort((a,b) => a[1].index - b[1].index);
    const found = matches.map(x => x[0]);
    const occasion = ['formal','work','sport','date','daily'].find(x=>found.includes(x)) || null;
    const mood = moodRules.find(([,p])=>keyword(text,p))?.[0] || null;
    const bans = /(?:不(?:想|要|用|能|喜欢|适合)?(?:再|给我)?穿|不想要|不要|不选|不推荐|别(?:给我|再)?(?:穿|选)?|避开|避免|排除|不带)\s*(?:任何|全部|那条|那件|一件|高一点的|太高的|一双)?\s*/;
    const restrictions = {noHeels:false,flats:false,trainers:false,noSkirt:false,
      skirt:false,noOuter:false,noShorts:false,colors:[]};
    const restriction = (terms, prefix = bans) =>
      new RegExp(prefix.source + '(?:' + terms + ')','i').test(text);
    restrictions.noHeels = restriction('高跟(?:鞋)?|细跟|坡跟|粗跟|heels?');
    restrictions.noSkirt = restriction('裙子|长裙|短裙|半身裙|连衣裙|裙');
    restrictions.noOuter = restriction('外套|大衣|夹克');
    restrictions.noShorts = restriction('短裤|短裙');
    const wanted = /(?:一定|必须|只|就|指定|保留|固定|优先|想|要|得|希望)\s*(?:搭配|穿上|搭|穿|要|选|用)?\s*(?:一双|一条|一件)?\s*/;
    const positive = (terms) => {
      const m = [...text.matchAll(new RegExp(wanted.source + '(?:'+terms+')','ig'))];
      return m.some(x => !/(?:不|别|无需|不用|不再)\s*$/.test(text.slice(0,x.index)));
    };
    restrictions.flats = positive('平底(?:鞋)?') && !restriction('平底(?:鞋)?');
    restrictions.trainers = positive('运动鞋|跑鞋|球鞋') && !restriction('运动鞋|跑鞋|球鞋');
    restrictions.skirt = positive('裙子|长裙|短裙|半身裙|连衣裙|裙') && !restrictions.noSkirt;
    for (const [key,label] of Object.entries(colorCN)) {
      const v = label.endsWith('色') ? label.slice(0,-1) : label;
      if (restriction(label+'|'+v+'(?:衣服|鞋|裤子|裙子)')) restrictions.colors.push(key);
    }
    // Keep non-target requests visible rather than silently claiming general chat understanding.
    const unsupported = [];
    if (/(?:不要|别|不想|不穿|不戴|不选|不能|必须|一定|只穿|固定|保留|指定).{0,13}(?:耳环|帽子|围巾|手袋|手表|戒指|袜子|包包|品牌|项链|皮带|饰品|胸针|具体金额|折扣)/.test(text)) {
      unsupported.push('目前不会按配饰、品牌和价格筛选，请另外确认。');
    }
    return {occasion,mood,occasions:found,restrictions,
      thermal:/怕冷|容易冷|保暖一些|暖和点/.test(text) ? 1 : /怕热|容易热|清凉点|凉快些/.test(text) ? -1 : 0,
      unsupported, recognized: Boolean(occasion || mood || restrictions.colors.length ||
        Object.entries(restrictions).some(([k,v])=>k!=='colors'&&v) ||
        /怕冷|容易冷|保暖一些|暖和点|怕热|容易热|清凉点|凉快些/.test(text))};
  }

  function read(items, requested) {
    const seen = new Set();
    const pool = [];
    for (const item of Array.isArray(items) ? items : []) {
      if (!item || typeof item.id !== 'string' || !item.id || seen.has(item.id) ||
        !slots.includes(item.category) || item.available === false) continue;
      seen.add(item.id);
      const desc = names(item), shade = color(item.color);
      const skirtLike = item.category === 'dress' || (item.category === 'bottom' && skirt.test(desc));
      const isHigh = item.heel === 'high' || heel.test(desc);
      const isFlats = !isHigh && (item.heel === 'flat' || item.heel === 'low' || flats.test(desc));
      const isTrainers = !isHigh && trainers.test(desc);
      if (requested.colors.includes(shade) ||
          (item.category === 'shoes' && (requested.noHeels && !isFlats ||
           requested.flats && !isFlats || requested.trainers && !isTrainers)) ||
          (requested.noSkirt && skirtLike) ||
          (requested.skirt && item.category === 'bottom' && !skirtLike) ||
          (requested.noShorts && item.category === 'bottom' && shortLeg.test(desc)) ||
          (requested.noOuter && item.category === 'outer')) continue;
      pool.push({item,desc,color:shade,heat:owned(warmth,item.warmth)?warmth[item.warmth]:null,skirtLike});
    }
    return pool;
  }

  function recommend(items, input, options) {
    const c = input && typeof input === 'object' ? input : {};
    const o = options && typeof options === 'object' ? options : {};
    const parsed = interpret(c.text);
    const occasion = parsed.occasion || (owned(occasions,c.occasion) ? c.occasion : 'daily');
    const mood = parsed.mood || (owned(moods,c.mood) ? c.mood : null);
    const low = val(c.low,-75,70), high = val(c.high,-75,70);
    const temp = val(c.temp,-75,70) ?? (low!==null && high!==null && low<=high ? (low+high)/2 : null);
    const rain = val(c.rain,0,100), wind = val(c.wind,0,280);
    const spread = low!==null && high!==null && high>=low ? high-low : null;
    const warnings = [...parsed.unsupported];
    if (temp === null) warnings.push('没有有效温度，保暖度未核实。');
    if (low !== null && high !== null && high < low) warnings.push('最低温高于最高温，未用于分层判断。');
    if (str(c.text).trim() && !parsed.recognized && !parsed.unsupported.length)
      warnings.push('没有识别到熟悉的场合、心情或穿搭限制，先按所选条件推荐。');
    const similar = (Array.isArray(o.feedback) ? o.feedback : []).slice(-12)
      .filter(f=>f && temp!==null && val(f.temp,-75,70)!==null && Math.abs(f.temp-temp)<=5 &&
        ['cold','warm','ok'].includes(f.kind));
    let bias = 0;
    if (similar.length >= 2) {
      bias = similar.reduce((n,f)=>n+(f.kind==='cold'?1:f.kind==='warm'?-1:0),0)/similar.length;
    }
    const p = c.preference;
    const prefBias = p==='cold-sensitive'||p==='cold'||p==='怕冷'?1:p==='warm-sensitive'||p==='warm'||p==='怕热'?-1:0;
    const effective = temp===null ? null : temp - (parsed.thermal || prefBias) * 3 - bias * 3;
    const windy = wind!==null && wind>=27;
    const wet = rain!==null && rain>=55;
    const needOuter = !parsed.restrictions.noOuter && (effective!==null && effective<17 ||
      spread!==null && spread>=8 && low<18 || windy && (effective===null || effective<22) ||
      wet && (effective===null || effective<21));
    const season = effective===null ? null : effective < 9 ? 2 : effective < 20 ? 1 : 0;
    const outerHeat = effective===null ? null : effective < 10 ? 2 : effective < 17 ? 1 : 0;

    const ctx = {occasion,mood,temp,low,high,rain,wind,thermalOffset:temp===null?0:temp-effective,
      parsed,needOuter};
    const fail = (note,missing=[]) => ({items:[],reason:note,warnings:[...warnings,note],
      complete:false,missing,context:ctx,score:null});
    const available = read(items,parsed.restrictions);
    const excl = new Set(Array.isArray(o.excludeIds) ? o.excludeIds : []);
    const locks = o.locks && typeof o.locks === 'object' ? o.locks : {};
    for (const cat of slots) {
      if (owned(locks,cat) && locks[cat]!=null &&
          !available.some(x=>x.item.category===cat && x.item.id===locks[cat] && !excl.has(locks[cat]))) {
        return fail('固定的'+slotNames[cat]+'已不可用，或与本次限制冲突；原搭配未替换。',[cat]);
      }
    }
    if (locks.dress && (locks.top || locks.bottom)) return fail('固定的连衣裙与上衣、下装组合冲突。');
    const inferred = (Array.isArray(items) ? items : []).find(i=>i && excl.has(i.id) && slots.includes(i.category));
    const swap = slots.includes(o.swapCategory) ? o.swapCategory :
      (excl.size===1 && inferred ? inferred.category : null);
    if (swap && !available.some(x=>x.item.category===swap && !excl.has(x.item.id)))
      return fail('没有另一件符合条件的'+slotNames[swap]+'；原搭配未替换。',[swap]);

    const affinity = {
      daily:{casual:3,smart:2,formal:0,sport:2}, work:{casual:1,smart:5,formal:4,sport:-1},
      date:{casual:2,smart:5,formal:2,sport:0}, sport:{casual:1,smart:0,formal:-3,sport:6},
      formal:{casual:-2,smart:4,formal:6,sport:-4}
    };
    const byStyle = style => owned(affinity[occasion],style) ? affinity[occasion][style] : 0;
    function individual(x) {
      const {item,desc,heat} = x, cat = item.category;
      let s = byStyle(item.style);
      for (const other of parsed.occasions) if (other !== occasion && owned(affinity[other],item.style))
        s += affinity[other][item.style] * 0.35;
      const goal = cat==='outer' ? outerHeat : season;
      if (goal!==null) {
        if (heat===null) s -= 2.0;
        else s += (3 - Math.abs(goal-heat)*3.5) * (cat==='shoes'?0.45:1);
        if (effective < 14 && (cat==='bottom' || cat==='dress') && shortLeg.test(desc)) s -= 6;
        if (effective < 14 && cat==='shoes' && openShoe.test(desc)) s -= 6;
      }
      if (cat==='outer' && windy && isWindproof(x)) s += 5;
      if ((cat==='shoes'||cat==='outer') && wet) {
        if (openShoe.test(desc)) s -= 8;
        if (isWaterproof(x)) s += 7;
        if (rainSensitive.test(desc)) s -= 5;
      }
      if (mood==='comfort' && (item.style==='casual'||item.style==='sport'||flats.test(desc))) s += 2;
      if (mood==='fresh' && ['white','beige','blue','green','pink'].includes(x.color)) s += 1.5;
      if (mood==='calm' && neutral.has(x.color)) s += 2;
      if (mood==='bold' && bright.has(x.color)) s += 1.5;
      return s;
    }
    const groups = Object.fromEntries(slots.map(cat=>[cat,available
      .filter(x=>x.item.category===cat && !excl.has(x.item.id) &&
        (!owned(locks,cat) || locks[cat]==null || locks[cat]===x.item.id))
      .map(x=>({...x,score:individual(x)}))
      .sort((a,b)=>b.score-a.score).slice(0,10)]));
    const fit = pair => {
      const core = pair.filter(v=>v.item.category!=='outer' && v.item.category!=='shoes');
      if (!core.length) return -8;
      let n = core.reduce((a,x)=>a+x.score,0)/core.length;
      for (const x of pair) if (x.item.category==='outer' || x.item.category==='shoes') n += x.score*0.6;
      const colorSlots = pair.filter(x=>x.item.category!=='shoes' && x.color);
      const hueKeys = new Set(colorSlots.map(x=>x.color).filter(k=>!neutral.has(k)));
      if (colorSlots.length>1 && hueKeys.size<=1) n+=2.5;
      if (hueKeys.size>2) n-=5;
      else if (hueKeys.size===2) n-=1.5;
      if (mood==='bold' && hueKeys.size===1) n+=2;
      const styles = new Set(core.map(x=>x.item.style));
      if (styles.has('formal') && styles.has('sport')) n-=7;
      if (styles.has('casual') && styles.has('smart') && occasion==='date') n+=1;
      return n;
    };
    const anchoredSeparate = Boolean(locks.top || locks.bottom || ['top','bottom'].includes(swap));
    const anchoredDress = Boolean(locks.dress || swap==='dress');
    const recipes = [];
    if (!anchoredSeparate && groups.dress.length)
      recipes.push({core:groups.dress.map(x=>[x]),coreSlots:['dress']});
    if (!anchoredDress)
      recipes.push({core:(groups.top.length?groups.top:[null]).flatMap(t=>
        (groups.bottom.length?groups.bottom:[null]).map(b=>[t,b])),coreSlots:['top','bottom']});
    const outers = groups.outer.length && (needOuter || locks.outer || swap==='outer') ? groups.outer :
      groups.outer.length && (effective===null || effective<22) ? [null,...groups.outer] : [null];
    const shoes = groups.shoes.length ? groups.shoes : [null];
    let best;
    for (const recipe of recipes) for (const core of recipe.core) for (const outer of outers) for (const shoe of shoes) {
      const fitItems = [...core,outer,shoe].filter(Boolean);
      if (swap && !fitItems.some(x=>x.item.category===swap)) continue;
      const present = new Set(fitItems.map(x=>x.item.category));
      const missing = [...recipe.coreSlots,...(needOuter?['outer']:[]),'shoes'].filter(k=>!present.has(k));
      let score = fit(fitItems) - missing.length * 30;
      if (outer && !needOuter && swap!=='outer' && !locks.outer) score -= 6;
      if (!best || score>best.score) best = {fitItems,missing,score};
    }
    if (!best || !best.fitItems.length) {
      const missing = best?.missing || (swap ? [swap] : ['top','bottom','shoes']);
      const note = swap ? '这件目前换不了，原搭配未替换。' :
        parsed.recognized ? '现有衣橱里没有符合这次筛选的单品。' : '先入柜几件上衣、下装和鞋，才有素材可以搭配。';
      return fail(note,missing);
    }
    if (best.missing.length) warnings.push('缺少符合条件的'+best.missing.map(k=>slotNames[k]).join('、')+'，这是部分搭配。');
    if (parsed.restrictions.noOuter && effective!==null && effective<16) warnings.push('按要求没加外套，出门可能偏冷。');
    if (wet && !best.fitItems.some(x=>x.item.category==='shoes' && isWaterproof(x)))
      warnings.push('有降雨可能，鞋的防水性未确认。');
    if (best.fitItems.some(x=>x.heat===null) && temp!==null)
      warnings.push('部分单品没有保暖度标记，穿前再确认一下。');
    const markedCore = best.fitItems.filter(x=>['top','bottom','dress'].includes(x.item.category) && x.heat!==null);
    const selectedOuter = best.fitItems.find(x=>x.item.category==='outer');
    if (effective!==null && effective<10 && markedCore.length && markedCore.every(x=>x.heat===0) &&
      (!selectedOuter || selectedOuter.heat!==2)) warnings.push('现有衣服偏薄，低温时可能不够暖。');
    if (effective!==null && effective>=25 && markedCore.some(x=>x.heat===2)) warnings.push('衣橱中符合条件的单品偏厚，可能会热。');
    const bits = [];
    if (temp!==null) bits.push('按约 '+Math.round(temp)+'°C');
    if (spread!==null && spread>=8 && selectedOuter) bits.push('昼夜温差较大，外套可以按时段穿脱');
    else if (needOuter && selectedOuter) bits.push(windy?'风较大，留一层外搭':'留一层外搭，应对较凉时段');
    if (parsed.occasions.includes('work') && parsed.occasions.includes('date')) bits.push('优先兼顾见客户和约会');
    else if (occasion!=='daily') bits.push('按'+occasions[occasion]+'筛选');
    if (mood) bits.push('搭得偏'+moods[mood]);
    if (parsed.restrictions.noHeels && best.fitItems.some(x=>x.item.category==='shoes'))
      bits.push('避开高跟鞋');
    if (Math.abs(bias)>=0.5) bits.push('参考了相近温度的穿着反馈');
    return {items:best.fitItems.map(x=>x.item),reason:(bits.length?bits.join('，'):'从现有衣橱选出这组日常搭配')+'。',
      warnings,complete:best.missing.length===0,missing:best.missing,context:ctx,
      score:Math.round(best.score*10)/10};
  }
  return Object.freeze({interpret,recommend});
});
