'use strict'

// A pure coordinator. Selection is from the caller's saved likes and
// already-ranked closet output. No fetch, permission, weather or location API.
const HISTORY_LIMIT = 1000;
const TEXT_LIMIT = 240;
const PLACE_LABEL_LIMIT = 80;
const { choiceKey, normalizedChoice, latestChoiceRows } = require('./choices');

function text(value, max = PLACE_LABEL_LIMIT) {
  if (typeof value !== 'string' || value.length > max) return '';
  const cleaned = value.trim().replace(/\s+/g, ' ');
  if (!cleaned || /[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/.test(cleaned)) return '';
  return cleaned;
}

function key(value, kind) {
  return choiceKey(text(value), kind);
}

function cityName(city) {
  return text(typeof city === 'object' && city ? city.name || city.label : city);
}

function choiceRows(value) {
  const candidates = [], previousIds = new Map();
  if (Array.isArray(value)) value.slice(0, HISTORY_LIMIT).forEach(entry => {
    const row = normalizedChoice(entry);
    if (!row) return;
    candidates.push(row);
    const known = previousIds.get(row.item.id);
    // A corrupt duplicate ID must not alias a different venue or dish.
    previousIds.set(row.item.id, known === undefined || known === row.identity ? row.identity : null);
  });
  return { rows: latestChoiceRows(candidates), candidates, previousIds };
}

function collectNames(rows, given, candidates) {
  const names = { city: new Map(), district: new Map(), mall: new Map(), play: new Map(), food: new Map(),
    spellings: new Map() };
  const fields = row => [['city', row.c, row.item.city], ['district', row.d, row.item.district],
    ['mall', row.m, row.item.mall], [row.item.kind, row.v, row.item.venue]];
  function add(kind, id, label) { if (id && !names[kind].has(id)) names[kind].set(id, label); }
  for (const row of rows) for (const field of fields(row)) add(...field);
  for (const kind of ['city', 'district', 'mall']) add(kind, key(given[kind], kind), given[kind]);
  // Older visits and a different city's records may show an alternate
  // spelling. Retain only aliases to an existing key, never new locations.
  for (const row of candidates) for (const [kind, id, label] of fields(row)) {
    if (!names[kind].has(id)) continue;
    const code = kind + ':' + id;
    if (!names.spellings.has(code)) names.spellings.set(code, new Set());
    names.spellings.get(code).add(normalizeContext(label));
  }
  return names;
}

function normalizeContext(value) {
  const cleaned = text(value, TEXT_LIMIT);
  return (typeof cleaned.normalize === 'function' ? cleaned.normalize('NFKC') : cleaned).toLowerCase();
}

const PLACE_PREFIX = /(?:^|[，,。；;！!？?、:：\s]|在|到|去|逛|约在|出差|安排在|定在)$/;
const LOCATION_SUFFIX = /^(?:$|[，,。；;！!？?、:：\s]|吃|玩|逛|见|喝|看|附近|周边|办|走|过夜|转转|明晚|明早)/;
const EXCLUSION = /(?:不想去|不要去|不去|别去|别在|不在|避开|不选|换掉|排除)$/;
const UNKNOWN_PLACE = /(?:在|到|去|目的地[：:])[^，,。；;！!？?、:：\s]{2,20}?(?:市|区|县|镇|商场|广场|购物中心|万象城|大悦城|博物馆|艺术馆|公园|电影院|餐厅|饭店|车站|机场|酒店)/;
const DISTANCE = /附近|周边|步行|公里|分钟内|离我近|家旁边/;
const GENERIC_ACTIVITY = /^(?:吃|玩|逛|见|喝|办|看|走|购物|休息|散步|上班|上课|开会|刷街|约会|会客|附近|转转|外面|户外|家里|哪里|哪儿|哪里好|哪儿好)/;
const DATE_ANCHOR = /(?:^|[，,。；;！!？?、:：\s]|(?:还是|或是|或者|改到|改成|换到|换成|打算|准备|我想|安排|计划))\s*(?:请|帮我|我想|想)?(?:安排|计划|打算|准备)?\s*(今天|今日|今晚|今早|今晨|今夜|明天|明日|明早|明晨|明晚|明夜|大后天|后天|下周|下星期|下个月|这个周末|下周末|本周末|周末|(?:本周|周|星期)[一二三四五六日天]|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}月\d{1,2}[日号])/g;
const TODAY = /^(?:今天|今日|今晚|今早|今晨|今夜)$/;
const TOMORROW = /^(?:明天|明日|明早|明晨|明晚|明夜)$/;

function scopeClues(value, names, horizon) {
  const normalized = normalizeContext(value);
  DATE_ANCHOR.lastIndex = 0;
  let otherDate = false, match;
  while ((match = DATE_ANCHOR.exec(normalized)) !== null) {
    const named = TODAY.test(match[1]) ? 'today' : TOMORROW.test(match[1]) ? 'tomorrow' : null;
    if (named !== horizon) { otherDate = true; break; }
  }
  const result = { city: [], district: [], mall: [], play: [], food: [],
    excluded: [], unresolved: false, distance: DISTANCE.test(normalized), otherDate };
  if (!normalized) {
    result.unresolved = typeof value === 'string' && value.trim().length > TEXT_LIMIT;
    return result;
  }
  const aliases = [];
  for (const kind of ['city', 'district', 'mall', 'play', 'food']) {
    for (const [code, label] of names[kind]) {
      // Accept both the typed/saved display spelling and its compact key.
      // Use the existing boundary checks on each alias, not a substring hit.
      const raw = normalizeContext(label);
      const variants = new Set([raw, code, ...(names.spellings.get(kind + ':' + code) || [])]);
      if (kind === 'city' && !code.endsWith('市') && /[\u3400-\u9fff]{2,}$/.test(code)) variants.add(code + '市');
      if (kind === 'district' && !code.endsWith('区') && /[\u3400-\u9fff]{2,}$/.test(code)) variants.add(code + '区');
      for (const alias of variants) if (alias.length >= 2) aliases.push({ kind, code, alias });
    }
  }
  function prefix(other) {
    return aliases.some(a => (a.kind === 'mall' || a.kind === 'district') && other.startsWith(a.alias));
  }
  function suffixedPlace(before) {
    return aliases.some(a => (a.kind === 'city' || a.kind === 'district') && before.endsWith(a.alias)
      && PLACE_PREFIX.test(before.slice(0, -a.alias.length)));
  }
  const matches = [];
  for (const { kind, code, alias } of aliases) {
    for (let i = normalized.indexOf(alias); i >= 0; i = normalized.indexOf(alias, i + alias.length)) {
      const before = normalized.slice(Math.max(0, i - 12), i);
      const after = normalized.slice(i + alias.length);
      if (/[\da-z]$/i.test(before) && /^[\da-z]/i.test(alias)) continue;
      if (/[\da-z]$/i.test(alias) && /^[\da-z]/i.test(after)) continue;
      const exclude = EXCLUSION.test(before);
      const fullLocation = (kind === 'city' && alias.endsWith('市'))
        || (kind === 'district' && alias.endsWith('区'));
      // Do not read bare place fragments inside dish names or a larger name.
      const qualified = fullLocation
        || ((kind === 'mall' || kind === 'play' || kind === 'food') && code.length >= 4
            && (PLACE_PREFIX.test(before) || LOCATION_SUFFIX.test(after)))
        || ((PLACE_PREFIX.test(before) || (kind === 'mall' && suffixedPlace(before)))
            && (LOCATION_SUFFIX.test(after)
              || ((kind === 'city' || kind === 'district') && prefix(after)))) || exclude;
      if (qualified) matches.push({ kind, code, start: i, end: i + alias.length, exclude });
    }
  }
  matches.sort((a, b) => (b.end - b.start) - (a.end - a.start) || a.start - b.start);
  const accepted = [];
  for (const match of matches) {
    if (accepted.some(b => match.start < b.end && b.start < match.end
      && (match.kind === b.kind || ((match.kind === 'play' || match.kind === 'food') && b.kind === 'mall')))) continue;
    accepted.push(match);
    if (!match.exclude && !result[match.kind].includes(match.code)) result[match.kind].push(match.code);
  }
  const recognized = new Array(normalized.length).fill(false);
  for (const match of accepted) for (let i = match.start; i < match.end; i++) recognized[i] = true;
  const remainder = normalized.split('').filter((_, i) => !recognized[i]).join('');
  const positives = ['city','district','mall','play','food'].some(kind => result[kind].length > 0);
  const positivePlace = ['district','mall','play','food'].some(kind => result[kind].length > 0);
  const unavoidableExclusions = accepted.some(match => match.exclude
    && !result[match.kind].some(code => code !== match.code)
    && (match.kind === 'city' || (match.kind === 'district' && !result.mall.length)
      || match.kind === 'mall' || match.kind === 'play' || match.kind === 'food'));
  const unknownShort = remainder.split(/[，,。；;！!？?、:：]/).some(clause => {
    const report = clause.trim().match(/(?:在|到|去)([\u3400-\u9fffa-z0-9·]{2,12})$/);
    return report && !GENERIC_ACTIVITY.test(report[1]);
  });
  result.unresolved = UNKNOWN_PLACE.test(remainder) || unknownShort
    || (unavoidableExclusions && !positivePlace) || (accepted.some(match => match.exclude) && !positives);
  result.excluded = accepted.filter(match => match.exclude);
  return result;
}

function planScope(rows, names, given, clues) {
  const location = { city: given.city, district: given.district, mall: given.mall };
  const c0 = key(given.city, 'city'), d0 = key(given.district, 'district'), m0 = key(given.mall);
  let c = clues.city[0] || c0, d = d0 || clues.district[0] || '', m = m0 || clues.mall[0] || '';
  const play = clues.play[0] || '', food = clues.food[0] || '';
  const emptyResult = (message, issue = 'place') => ({ location, c, d, m, play, food, message, issue });
  if (clues.otherDate) return emptyResult('你想安排今天，还是明天？先确认日期再选。', 'date');
  if (clues.city.length > 1) return emptyResult('明天要按哪一个城市来安排？');
  if (clues.district.length > 1 || (d0 && clues.district[0] && d0 !== clues.district[0])) {
    return emptyResult('你想按哪一个区来安排？');
  }
  if (clues.mall.length > 1 || (m0 && clues.mall[0] && m0 !== clues.mall[0])) {
    return emptyResult('你想按哪一家商场来安排？');
  }
  if (clues.play.length > 1 || clues.food.length > 1) return emptyResult('这次先选哪个收藏的去处或店？');
  if (clues.unresolved) return emptyResult('你想去哪个已收藏的区、商场或去处？还没收藏的话，可以先记下来。');
  if (clues.distance && !(d || m || play || food)) return emptyResult('我不能判断实际距离。要按哪个已收藏的区或商场来选？');
  if (clues.city.length) location.city = names.city.get(c) || '';
  if (d && !d0) location.district = names.district.get(d) || '';
  if (m && !m0) location.mall = names.mall.get(m) || '';

  let matched = rows.filter(r => (!d || r.d === d || (m && !r.d))
    && (!m || r.m === m)
    && (!(play || food) || (play && r.item.kind === 'play' && r.v === play)
      || (food && r.item.kind === 'food' && r.v === food)));
  if (!c && (d || m || play || food)) {
    const matchingCities = Array.from(new Set(matched.map(r => r.c)));
    if (matchingCities.length === 1) {
      c = matchingCities[0];
      location.city = names.city.get(c) || '';
    } else if (matchingCities.length > 1) {
      return emptyResult('这个地点在不止一座已收藏的城市。明天要去哪座？');
    }
  }
  if (!c) return emptyResult('明天想在哪座城市安排吃喝和去处？');
  if ((play || food) && matched.length && !matched.some(r => r.c === c)) {
    return emptyResult('这个收藏地点不在当前城市。明天要按哪座城市来安排？');
  }
  if ((d || m) && !matched.some(r => r.c === c)
      && (clues.district.length || clues.mall.length)
      && matched.some(r => r.c !== c)) {
    return emptyResult('这个地点的收藏记录不在当前城市。明天要去哪座城市？');
  }
  matched = matched.filter(r => r.c === c);
  if (play || food) {
    // A named saved venue anchors the region, not a measured radius. If
    // duplicate saved branches disagree we ask instead of assuming the branch.
    const locate = (kind, v) => matched.filter(r => r.item.kind === kind && r.v === v);
    const pins = [play ? locate('play', play) : null, food ? locate('food', food) : null].filter(Boolean);
    const districts = Array.from(new Set(pins.flatMap(list => list.map(r => r.d)).filter(Boolean)));
    const malls = Array.from(new Set(pins.flatMap(list => list.map(r => r.m)).filter(Boolean)));
    if ((!d && districts.length > 1) || (!m && malls.length > 1)) {
      return emptyResult('这些收藏地点没有唯一的同区或同商场安排。要按哪里来选？');
    }
    if (!d && districts.length === 1) { d = districts[0]; location.district = names.district.get(d) || ''; }
    if (!m && malls.length === 1
        && (!play || pins[0].length && pins[0].every(r => r.m === malls[0]))) {
      m = malls[0];
      location.mall = names.mall.get(m) || '';
    }
  }
  if (m) {
    const mallRows = rows.filter(r => r.c === c && r.m === m);
    const mallDistricts = new Set(mallRows.map(r => r.d).filter(Boolean));
    if (!d && mallDistricts.size > 1) return emptyResult('这个商场名对应多个已收藏的区。你要去哪一个区？');
    if (d && mallDistricts.size && !mallDistricts.has(d)) {
      return emptyResult('区和商场与收藏记录对不上。你想按区选，还是按商场选？');
    }
    if (!d && mallDistricts.size === 1) {
      d = [...mallDistricts][0];
      location.district = names.district.get(d) || '';
    }
  }
  return { location, c, d, m, play, food, message: '' };
}

function isPrevious(row, previous, previousIds) {
  const id = typeof previous === 'string' ? text(previous, 128) : previous && text(previous.id, 128);
  const priorRow = normalizedChoice(previous);
  const identity = priorRow && priorRow.identity || previousIds.get(id);
  return Boolean((id && row.item.id === id) || (identity && row.identity === identity));
}

function withoutPrevious(rows, previous, previousIds) {
  const filtered = rows.filter(row => !isPrevious(row, previous, previousIds));
  return filtered.length ? filtered : rows;
}

function draw(rows, rng) {
  if (!rows.length) return null;
  if (rows.length === 1) return rows[0];
  let roll = 0;
  try { roll = rng(); } catch (_) { /* invalid test/caller randomness */ }
  return rows[Number.isFinite(roll) && roll >= 0 && roll < 1 ? Math.floor(roll * rows.length) : 0];
}

function clothing(input, scope, clues, horizon) {
  const item = input.outfit;
  if (scope.issue === 'date') return [null, '行程日期还没对上，先不套用另一日的穿搭。'];
  if (clues.unresolved || clues.city.length > 1) {
    return [null, '先确认要去的地方，再使用对应的体感预报。'];
  }
  if (item && item.status === 'needs_weather') return [null, '还没有可用的体感预报，先不猜保暖程度。'];
  if (!item || item.status !== 'ready' || !Array.isArray(item.items) || !item.items.length) {
    return [null, '还没有一套完整搭配。可以在衣橱里补齐常穿单品。'];
  }
  if (item.weatherUsed !== true) return [null, '还没有可用的体感预报，先不猜保暖程度。'];
  const weather = input.weather && typeof input.weather === 'object' ? input.weather : null;
  const forecastDay = weather && weather.horizon;
  // Legacy weather from the old controller is tomorrow-only. Today must have
  // a matching explicit forecast tag; a cached or unsupported day never mixes.
  if ((horizon === 'today' && forecastDay !== 'today')
      || (weather && Object.prototype.hasOwnProperty.call(weather, 'horizon') && forecastDay !== horizon)
      || (Object.prototype.hasOwnProperty.call(item, 'horizon') && item.horizon !== horizon)) {
    const day = horizon === 'today' ? '今天' : '明天';
    return [null, '还没有' + day + '的体感预报，先不把另一日的搭配用过来。'];
  }
  const fromWeather = weather && weather.locationSource === 'city' ? key(weather.cityLabel, 'city') : '';
  const fromCaller = key(input.outfitCity, 'city');
  const approximate = weather && weather.locationSource === 'approximate';
  if ((fromWeather && fromCaller && fromWeather !== fromCaller)
      || (scope.c && (approximate || (fromWeather || fromCaller) !== scope.c))
      || (!scope.c && !fromWeather && !fromCaller && !approximate)) {
    return [null, '还没有和行程地点对应的体感预报，先不借用其他地点的搭配。'];
  }
  const source = approximate ? '附近' : '行程城市';
  return [item, weather && weather.stale === true
    ? '按上次获取的体感预报，从你的衣橱搭配；出门前记得看更新。'
    : '按' + source + '的体感预报，从你的衣橱搭配。'];
}

/**
 * Return independently available results and small reasons, not fictitious
 * routes/coverage. Future decision types need their own verified scope and
 * evidence adapters; unknown choice kinds never participate in this plan.
 */
function prepareDailyPlan(input = {}, rng = Math.random) {
  if (!input || typeof input !== 'object') input = {};
  const given = { city: cityName(input.city), district: text(input.district), mall: text(input.mall) };
  const horizon = input.horizon === undefined ? 'tomorrow' : input.horizon;
  const supportedDay = horizon === 'today' || horizon === 'tomorrow';
  const { rows, candidates, previousIds } = choiceRows(input.choices);
  const names = collectNames(rows, given, candidates);
  const clues = scopeClues(input.context, names, horizon);
  const scope = supportedDay ? planScope(rows, names, given, clues)
    : { location: given, message: '现在只安排今天或明天。你想选哪一天？', issue: 'date' };
  const [outfit, outfitReason] = clothing(input, scope, clues, horizon);
  const result = { state: 'empty', horizon: supportedDay ? horizon : null, location: scope.location,
    outfit, outing: null, food: null,
    reasons: { outfit: outfitReason, outing: '', food: '' }, clarification: scope.message };
  // Keep only the date/place guards, not the history. Adding a late forecast
  // cannot re-draw or re-interpret the food and outing that the person saw.
  const outfitCity = input.outfitCity;
  const region = {c: scope.c, issue: scope.issue};
  const guards = {unresolved: clues.unresolved, city: clues.city.slice()};
  const prepared = {plan: result, withWeather(nextOutfit, weather) {
    const [outfit, reason] = clothing({outfit:nextOutfit, weather, outfitCity},
      region, guards, horizon);
    const count = Number(Boolean(outfit)) + Number(Boolean(result.outing)) + Number(Boolean(result.food));
    return {...result, outfit, reasons:{...result.reasons, outfit:reason},
      state: result.state === 'needs_scope' ? result.state : count === 3 ? 'ready' : count ? 'partial' : 'empty'};
  }};
  if (scope.message) {
    result.state = 'needs_scope';
    result.reasons.outing = scope.issue === 'date' ? '先选好日期，再一起安排去处。' : '地点还没定，不随便替你选。';
    result.reasons.food = scope.issue === 'date' ? '确认是哪一天，再从同一行程地点选吃的。' : '先确认同一段行程的地点。';
    return prepared;
  }

  function excluded(r) {
    return clues.excluded.some(v => (v.kind === 'city' && v.code === r.c)
      || (v.kind === 'district' && v.code === r.d) || (v.kind === 'mall' && v.code === r.m)
      || (v.kind === r.item.kind && v.code === r.v));
  }
  const eligible = rows.filter(r => r.c === scope.c && r.item.rating === 'liked' && !excluded(r));
  const activeDistrict = scope.d, activeMall = scope.m;
  const mallDistricts = new Map();
  for (const row of rows) {
    if (row.c !== scope.c || !row.m || !row.d) continue;
    if (!mallDistricts.has(row.m)) mallDistricts.set(row.m, new Set());
    mallDistricts.get(row.m).add(row.d);
  }
  function locationMatches(r, mall, district) {
    if (mall) {
      if (r.m !== mall) return false;
      if (!district) return true;
      const crossDistrict = mallDistricts.has(mall) && mallDistricts.get(mall).size > 1;
      return r.d === district || (!r.d && !crossDistrict);
    }
    return !district || r.d === district;
  }
  const foodChoices = eligible.filter(r => r.item.kind === 'food' && (!scope.food || r.v === scope.food));
  const mealsFor = (mall, district, requireScope = true) => {
    if (requireScope && !mall && !district) return [];
    return foodChoices.filter(r => locationMatches(r, mall, district));
  };
  const outings = eligible.filter(r => r.item.kind === 'play'
    && (!scope.play || r.v === scope.play) && locationMatches(r, activeMall, activeDistrict));
  const matchesMeal = r => mealsFor(activeMall || r.m, activeDistrict || r.d).length > 0;
  const coherent = outings.filter(matchesMeal);
  const oldOuting = input.previous && input.previous.outing, oldFood = input.previous && input.previous.food;
  const outingPool = coherent.length ? coherent : outings;
  // Pick within the best connection tier before filtering repeats. A valid
  // outing-plus-meal remains coherent even if the only alternate outing has
  // no compatible saved meal. Try another dish at that outing in that case.
  const outing = draw(withoutPrevious(outingPool, oldOuting, previousIds), rng);
  const m = activeMall || outing && outing.m || '';
  const d = activeDistrict || outing && outing.d || '';
  const meal = draw(withoutPrevious(mealsFor(m, d), oldFood, previousIds), rng);
  if (outing) {
    result.outing = outing.item;
    if (!result.location.district && d) result.location.district = outing.item.district || names.district.get(d) || '';
    if (!result.location.mall && m) result.location.mall = outing.item.mall || names.mall.get(m) || '';
  }
  if (meal) result.food = meal.item;
  const namedRegion = result.location.mall || result.location.district || result.location.city;
  result.reasons.outing = outing
    ? '从你在「' + namedRegion + '」标记喜欢的去处里选出。'
    : '在「' + namedRegion + '」还没有符合这次安排的喜欢去处。';
  result.reasons.food = meal
    ? m ? (outing ? '和去处同在「' : '来自你在「') + result.location.mall
        + (outing ? '」，从你喜欢的店和菜里选出。' : '」喜欢的店和菜。')
      : '按已收藏的同区记录选出；同区不等于步行可达。'
    : m ? '这家商场还没有符合条件的喜欢记录，不换到别的商场。'
      : d ? '这个区还没有符合条件的喜欢记录，不从别的区凑一项。'
        : '没有已确认的同区或同商场去处，先不替你猜吃什么。';
  if (outing && isPrevious(outing, oldOuting, previousIds)) {
    result.reasons.outing += coherent.length ? '没有别的同样能配上餐食的去处。' : '暂无其他符合地点的去处。';
  }
  if (meal && isPrevious(meal, oldFood, previousIds)) {
    result.reasons.food += '当前范围暂无别的喜欢餐食。';
  }
  const count = Number(Boolean(outfit)) + Number(Boolean(outing)) + Number(Boolean(meal));
  result.state = count === 3 ? 'ready' : count > 0 ? 'partial' : 'empty';
  return prepared;
}

function createDailyPlan(input, rng) { return prepareDailyPlan(input, rng).plan; }

module.exports = { createDailyPlan, prepareDailyPlan };
