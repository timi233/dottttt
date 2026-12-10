'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { createDailyPlan } = require('../lib/daily-plan');
const { createChoiceStore, drawChoice } = require('../lib/choices');

const outfit = Object.freeze({
  status: 'ready', weatherUsed: true, items: [Object.freeze({ id: 'coat', name: '我的风衣' })],
  reason: '来自衣橱浏览页',
});
const weather = { locationSource: 'city', cityLabel: '济南市', stale: false };
const play = (id, venue, district, mall = '', city = '济南', rating = 'liked', visitedAt = 1) =>
  ({ id, kind: 'play', venue, district, mall, city, rating, detail: '', visitedAt });
const food = (id, venue, detail, district, mall = '', city = '济南', rating = 'liked', visitedAt = 1) =>
  ({ id, kind: 'food', venue, district, mall, city, rating, detail, visitedAt });
const p1 = play('p1', '书店展览', '历下区', '恒隆广场');
const p2 = play('p2', '音乐下午茶', '历下', '万象城');
const p3 = play('p3', '山东博物馆', '历下区');
const f1 = food('f1', '西班牙餐吧', '海鲜饭', '历下', '恒隆广场');
const f2 = food('f2', '云山小馆', '煎饺', '历下区', '恒隆广场');
const f3 = food('f3', '泉香菜馆', '脆皮鲈鱼', '历下', '万象城');
const f4 = food('f4', '田园小馆', '菌菇汤', '历下区', '泉城广场');
const f5 = food('f5', '松原小馆', '炒面', '槐荫区', '大悦城');
const shPlay = play('p_sh', '光影展览', '静安区', '万象城', '上海市');
const shFood = food('f_sh', '桂花餐厅', '茶香鸡', '静安', '万象城', '上海');
const draw = (input, rng = () => 0) => createDailyPlan({ city:'济南市', weather, outfit, ...input }, rng);

test('known linked mall coordinates only stored own outfit, liked venue and liked meal', () => {
  const out = draw({ choices: [p1, f5, f3, f1] });
  assert.equal(out.state, 'ready');
  assert.equal(out.outfit, outfit);
  assert.deepEqual(out.outing, p1);
  assert.deepEqual(out.food, f1);
  assert.equal(out.location.mall, '恒隆广场');
  assert.match(out.reasons.food, /同在「恒隆广场」/);
  assert.match(out.reasons.outfit, /衣橱/);
});

test('a user-selected known or new mall never borrows food or outing from the same district', () => {
  for (const mall of ['万象城', '新南城']) {
    const out = draw({ district:'历下区', mall, choices: [p1, p2, f5, f1, f4] });
    assert.equal(out.food, null);
    assert.equal(out.outing?.id, mall === '万象城' ? 'p2' : undefined);
    assert.equal(out.location.mall, mall);
    assert.match(out.reasons.food, /不换到别的商场/);
    assert.equal(out.state, 'partial');
  }
});

test('same known district is admissible with an unlinked outing, never a different or unknown district', () => {
  const unknown = food('unknown','某店', '鸡排', '', '别的商场');
  const out = draw({ choices: [p3, f5, unknown, f4] });
  assert.deepEqual(out.outing, p3);
  assert.deepEqual(out.food, f4);
  assert.equal(out.location.mall, '');
  assert.equal(out.location.district, '历下区');
  assert.match(out.reasons.food, /同区不等于步行可达/);
  const none = draw({ choices: [p3, f5, unknown] });
  assert.equal(none.food, null);
});

test('partial plans can offer known meal with explicitly scoped mall and no outing', () => {
  const out = draw({ mall:'恒隆广场', choices: [f1, p2, f3] });
  assert.equal(out.outing, null);
  assert.deepEqual(out.food, f1);
  assert.equal(out.state, 'partial');
  const unscoped = draw({ choices: [f1, f3] });
  assert.equal(unscoped.food, null);
});

test('prefers coherent outings and does not repeat prior choices when valid alternatives remain', () => {
  const desert = play('n','艺术公园', '槐荫区');
  const pool = [desert, p1, p2, f1, f2, f3];
  assert.equal(draw({ choices:pool }).outing.id, 'p1');
  const rotateBoth = draw({ choices:pool, previous:{ outing:p1, food:f1 } });
  assert.equal(rotateBoth.outing.id, 'p2');
  assert.equal(rotateBoth.food.id, 'f3');
  const rotateFood = draw({ mall:'恒隆广场', choices:pool, previous:{ outing:'p1', food:'f1' } });
  assert.equal(rotateFood.outing.id, 'p1');
  assert.equal(rotateFood.food.id, 'f2');
  assert.equal(draw({ choices:[p1, f1], previous:rotateFood }).food.id, 'f1');
});

test('negative or newer changed ratings are never drawn', () => {
  const no = { ...f1, id:'new-f1', rating:'disliked', visitedAt:10, city:'济南市', district:'历下区' };
  const noAgain = { ...p1, id:'new-p1', rating:'disliked', visitedAt:11, city:'济南市', district:'历下' };
  const out = draw({ choices: [p1, p2, f1, no, noAgain, f3], mall:'恒隆广场' });
  assert.equal(out.outing, null);
  assert.equal(out.food, null);
});

test('free text anchors known district and compact city plus mall without inventing distance', () => {
  const scopes = [p1,p2,p3,f1,f3,f5];
  assert.equal(draw({ choices:scopes, context:'明晚在历下区，轻松一点' }).location.district, '历下区');
  const out = draw({ choices:scopes, context:'明晚去济南万象城，吃个晚饭' });
  assert.equal(out.clarification, '');
  assert.equal(out.location.mall, '万象城');
  assert.equal(out.food.id, 'f3');
  const alternate = draw({ choices:scopes, context:'明晚不去恒隆广场，去万象城' });
  assert.equal(alternate.outing.id, 'p2');
  assert.equal(alternate.food.id, 'f3');
});

test('named favourite venue plan uses the known local record and chooses only compatible food', () => {
  const out = draw({ choices:[p1,p2,p3,f1,f3,f5], context:'明下午去山东博物馆，想喝点热的' });
  assert.deepEqual(out.outing, p3);
  assert.equal(out.location.district, '历下区');
  assert.equal(out.location.mall, '');
  assert.match(out.reasons.food, /同区/);
  const pinnedRestaurant = draw({ choices:[p1, p2, f1, f2, f3], context:'明晚去云山小馆' });
  assert.equal(pinnedRestaurant.outing.id, 'p1');
  assert.equal(pinnedRestaurant.food.id, 'f2');
});

test('multiple places, cities, wrong dates, unknown anchors and proximity without anchors ask once', () => {
  const pool = [p1, p2, f1, f3, shPlay, shFood];
  for (const context of [
    '明晚去恒隆广场还是万象城', '明晚去上海市，或者在济南市',
    '明晚去新桥广场', '明晚去南京', '在家附近三分钟内', '后天去万象城',
  ]) {
    const out = draw({ choices:pool, context });
    assert.equal(out.state, 'needs_scope', context);
    assert.equal(out.outing, null, context);
    assert.equal(out.food, null, context);
    assert.ok(out.clarification.endsWith('？') || out.clarification.includes('？'), context);
  }
});

test('do not invent an outing city; a uniquely named saved place can determine one', () => {
  const noCityWeather = { locationSource:'approximate', cityLabel:'附近' };
  const blank = draw({ city:'', weather:noCityWeather, choices:[p1, f1] });
  assert.equal(blank.outfit, outfit);
  assert.equal(blank.location.city, '');
  assert.equal(blank.state, 'needs_scope');
  const unique = draw({ city:'', weather:noCityWeather, context:'明晚去恒隆广场', choices:[p1, f1] });
  assert.equal(unique.location.city, '济南');
  assert.equal(unique.outfit, null);
  assert.equal(unique.food.id, 'f1');
  const two = draw({ city:'', weather:noCityWeather, context:'明晚去万象城', choices:[p2, f3, shPlay, shFood] });
  assert.equal(two.state, 'needs_scope');
  assert.equal(two.food, null);
});

test('typed alternate city never uses the saved different-city forecast; data stays useful', () => {
  const out = draw({ context:'明晚到上海市万象城', choices:[p2, f3, shPlay, shFood] });
  assert.equal(out.state, 'partial');
  assert.equal(out.location.city, '上海市');
  assert.equal(out.outfit, null);
  assert.deepEqual(out.outing, shPlay);
  assert.deepEqual(out.food, shFood);
  assert.match(out.reasons.outfit, /不借用其他地点/);
});

test('duplicate mall names cannot merge districts and conflicting scopes require a choice', () => {
  const sameName = [p1, f1, play('p6','玻璃展厅','槐荫区','恒隆广场'),
    food('f6','砂锅村','羊汤','槐荫区','恒隆广场'),
    food('f7','饮食小馆','水饺','','恒隆广场')];
  const ambiguous = draw({ mall:'恒隆广场', choices:sameName });
  assert.equal(ambiguous.state, 'needs_scope');
  assert.equal(ambiguous.food, null);
  const exact = draw({ mall:'恒隆广场', district:'槐荫区', choices:sameName, previous:{ food:'f6' } });
  assert.equal(exact.food.id, 'f6');
  assert.equal(exact.outing.id, 'p6');
  const conflict = draw({ mall:'恒隆广场', district:'天桥区', choices:sameName });
  assert.equal(conflict.state, 'needs_scope');
});

test('no synthetic outfit or assumption of forecast for an otherwise valid itinerary', () => {
  for (const input of [
    { outfit: { ...outfit, weatherUsed:false } }, { weather: null },
    { outfit:{ ...outfit, status:'insufficient', items:[] } }, { weather:{locationSource:'approximate', cityLabel:'附近'} },
  ]) {
    const out = draw({ choices:[p1,f1], ...input });
    assert.equal(out.outfit, null);
    assert.equal(out.food.id, 'f1');
    assert.equal(out.state, 'partial');
  }
  const stale = draw({ choices:[p1,f1], weather:{...weather,stale:true} });
  assert.equal(stale.outfit, outfit);
  assert.match(stale.reasons.outfit, /上次获取/);
});

test('ordinary time or mood text can stay low friction; future kinds do not fake coverage', () => {
  const input = { choices:[p1, f1, { ...p1, kind:'transport', id:'never' },
    { ...f1, kind:'lodging', id:'also-never' }], context:'明晚见客户，想利落一点' };
  const out = draw(input);
  assert.equal(out.state, 'ready');
  assert.equal(out.clarification, '');
  assert.equal(out.outing.id, 'p1');
  const nullInput = createDailyPlan(null);
  assert.equal(nullInput.state, 'needs_scope');
  assert.equal(nullInput.outing, null);
});

test('joins actual ranked weather-and-closet output, distinguishes missing weather from missing pieces', () => {
  const { chooseOutfit } = require('../lib/wardrobe');
  const items = [
    { id:'top', name:'针织开衫', category:'上衣', color:'米色', warmth:'适中' },
    { id:'bottom', name:'直筒裤', category:'下装', color:'黑色', warmth:'适中' },
    { id:'shoes', name:'平底鞋', category:'鞋履', color:'棕色', warmth:'适中' },
  ];
  const atCity = { ...weather, apparentMin:22, apparentMax:26, windMax:8, rainChanceMax:10 };
  const good = chooseOutfit(items, { weather:atCity, plan:'明晚去恒隆广场' });
  assert.equal(good.status, 'ready');
  assert.equal(draw({ weather:atCity, outfit:good, choices:[p1, f1] }).outfit, good);
  const noWeather = chooseOutfit(items, { weather:null, plan:'明晚去恒隆广场' });
  assert.equal(noWeather.status, 'needs_weather');
  assert.match(draw({ outfit:noWeather, weather:null, choices:[p1, f1] }).reasons.outfit, /还没有可用的体感/);
  const missing = chooseOutfit(items.slice(0, 1), { weather:atCity });
  assert.equal(missing.status, 'missing_items');
  assert.match(draw({ outfit:missing, weather:atCity, choices:[p1, f1] }).reasons.outfit, /补齐常穿单品/);
});

test('agreed today text coordinates the same local picks using only explicitly tagged today weather', () => {
  const opts = { horizon:'today', context:'今晚在历下区，去恒隆广场', choices:[p1, f1, f3] };
  const currentWeather = { ...weather, horizon:'today' };
  const current = draw({ ...opts, weather:currentWeather });
  assert.equal(current.state, 'ready');
  assert.equal(current.horizon, 'today');
  assert.equal(current.outfit, outfit);
  assert.equal(current.outing.id, 'p1');
  assert.equal(current.food.id, 'f1');
  for (const unavailable of [weather, { ...weather, horizon:'tomorrow' }, null,
    { ...weather, horizon:'today ' }, { ...weather, horizon:null }]) {
    const out = draw({ ...opts, weather:unavailable, outfitCity:'济南' });
    assert.equal(out.horizon, 'today');
    assert.equal(out.state, 'partial');
    assert.equal(out.outfit, null);
    assert.equal(out.food.id, 'f1');
    assert.match(out.reasons.outfit, /没有今天的体感预报/);
  }
});

test('legacy tomorrow works but explicit wrong known horizons and other day text stay honest', () => {
  const options = { context:'明早去恒隆广场', choices:[p1, f1] };
  const legacy = draw(options);
  assert.equal(legacy.horizon, 'tomorrow');
  assert.equal(legacy.outfit, outfit);
  const tomorrow = draw({ ...options, weather:{ ...weather, horizon:'tomorrow' } });
  assert.equal(tomorrow.outfit, outfit);
  const dayMix = draw({ ...options, weather:{ ...weather, horizon:'today' } });
  assert.equal(dayMix.outfit, null);
  assert.equal(dayMix.food.id, 'f1');
  assert.match(dayMix.reasons.outfit, /没有明天的体感预报/);
  for (const value of [
    { context:'今天去恒隆广场' }, { horizon:'today', context:'明晚去恒隆广场' },
    { horizon:'tomorrow', context:'大后天去恒隆广场' }, { context:'周六去恒隆广场' },
    { context:'2026-12-12 去恒隆广场' }, { context:'今天还是明天去恒隆广场', horizon:'today' },
    { horizon:'next_week', context:'' }, { horizon:null, context:'' },
  ]) {
    const plan = draw({ ...options, ...value });
    assert.equal(plan.state, 'needs_scope', JSON.stringify(value));
    assert.equal(plan.outfit, null);
    assert.equal(plan.outing, null);
    assert.equal(plan.food, null);
    assert.match(plan.reasons.outing, /日期/);
    assert.match(plan.reasons.food, /哪一天/);
    assert.match(plan.reasons.outfit, /日期/);
    assert.match(plan.clarification, /今天.*明天/);
  }
});

test('on reroll a coherent outing stays paired before partial alternatives; its next valid food rotates', () => {
  const partial = play('alone', '艺术公园', '槐荫区');
  const pool = [p1, partial, f1, f2];
  const old = draw({ choices:pool });
  const next = draw({ choices:pool, previous:old });
  assert.equal(next.outing.id, 'p1');
  assert.equal(next.food.id, 'f2');
  assert.match(next.reasons.outing, /没有别的同样能配上餐食/);
  const cannotRotate = draw({ choices:[p1, partial, f1], previous:old });
  assert.equal(cannotRotate.outing.id, old.outing.id);
  assert.equal(cannotRotate.food.id, old.food.id);
  assert.match(cannotRotate.reasons.food, /暂无别的喜欢餐食/);
});

test('re-recording gets a new ID but remains a prior identity across exact location aliases', () => {
  const updated = { ...p1, id:'p1-fresh', city:'济南市', district:'历下', visitedAt:20 };
  const duplicateMeal = { ...f1, id:'f1-fresh', city:'济南市', district:'历下区', visitedAt:20 };
  const pool = [updated, p2, f3, duplicateMeal, f2];
  const alternate = draw({ choices:pool, previous:{ outing:p1 } });
  assert.equal(alternate.outing.id, 'p2');
  // If legacy previous contains only the old ID, a retained old record is
  // enough to match today's canonical row. The newest row wins its scope.
  const aliases = draw({ choices:[...pool, p1], previous:{ outing:p1.id } });
  assert.equal(aliases.outing.id, 'p2');
  const dinner = draw({ choices:pool, mall:'恒隆广场', previous:{ food:f1 } });
  assert.equal(dinner.outing.id, updated.id);
  assert.equal(dinner.food.id, 'f2');
  const firstVersion = draw({ choices:[updated, p1, f3], mall:'万象城' });
  assert.equal(firstVersion.outing, null);
  assert.equal(firstVersion.food.id, 'f3');
});

test('equal venue names linked to different malls remain independent exact favourites', () => {
  const atOtherMall = { ...p1, id:'branch-2', mall:'万象城' };
  const unlinked = { ...p1, id:'unlinked', mall:'' };
  const pool = [p1, atOtherMall, unlinked, f1, f3];
  const alternate = draw({ choices:pool, previous:{ outing:p1, food:f1 } });
  assert.equal(alternate.outing.id, atOtherMall.id);
  assert.equal(alternate.food.id, 'f3');
  assert.equal(draw({ choices:pool, mall:'恒隆广场' }).outing.id, p1.id);
  assert.equal(draw({ choices:pool, mall:'万象城' }).outing.id, atOtherMall.id);
  assert.equal(draw({ choices:[unlinked, f3], mall:'万象城' }).outing, null);
});


function localChoices() {
  const saved = new Map();
  return createChoiceStore({
    getStorageSync(key) { return structuredClone(saved.get(key)); },
    setStorageSync(key, value) { saved.set(key, structuredClone(value)); },
  });
}

test('single and daily draws share newest vote on exact city/mall/meal aliases', () => {
  for (const lastVisit of [1, 2]) {
    const store = localChoices();
    store.save(food(undefined, '合成餐厅', '椒麻鸡', '历下区', '万象城'));
    store.save(food(undefined, '合 成 餐 厅', '椒 麻 鸡', '', '万 象 城', '济 南 市', 'disliked', lastVisit));
    const acrossMall = store.save(food(undefined, '合成餐厅', '椒麻鸡', '历下区', '万象城南区', '济南', 'liked', 3));
    const acrossCity = store.save(food(undefined, '合成餐厅', '椒麻鸡', '静安区', '万象城', '上海市', 'liked', 3));
    const choices = store.list();
    const city = '济南市', mall = '万象城';
    assert.equal(drawChoice(choices, { kind:'food', city, mall }), null);
    assert.equal(draw({ choices, city, mall }).food, null);
    assert.equal(draw({ choices, city, context:'明晚去万 象 城' }).food, null);
    assert.equal(draw({ choices, city, context:'明晚去万 象 城' }).clarification, '');
    assert.equal(draw({ choices, city, mall:'万象城南区' }).food.id, acrossMall.id);
    assert.equal(draw({ choices, city:'上海', mall }).food.id, acrossCity.id);
  }
});

test('single and daily draws keep the complete saved dish through its exact field limit', () => {
  for (const length of [121, 140]) {
    const store = localChoices();
    const dish = '鱼' + 'mix'.repeat(50).slice(0, length-2) + '汤';
    const saved = store.save(food(undefined, '合成餐厅', dish, '历下区', '万 象 城'));
    assert.equal(saved.detail.length, length);
    assert.throws(() => store.save(food(undefined, '合成餐厅', '长'.repeat(141), '历下区', '万象城')), /太长/);
    const choices = store.list();
    const city = '济南', mall = '万象城';
    assert.equal(drawChoice(choices, { kind:'food', city, mall }).detail, dish);
    assert.equal(draw({ choices, city, mall }).food.detail, dish);
    for (const context of ['明晚去万象城', '明晚去万 象 城']) {
      assert.equal(draw({ choices, city, context }).food.detail, dish);
    }
  }
});

test('spaces in short saved mall names do not make them match a longer unrelated name', () => {
  const choices = [food('meal-a', '合成餐厅', '椒麻鸡', '', '万 象 城')];
  assert.equal(draw({choices, city:'济南', context:'新万 象 城，帮我决定'}).location.mall, '');
  assert.equal(draw({choices, city:'济南', context:'在万 象 城，帮我决定'}).location.mall, '万 象 城');
});
