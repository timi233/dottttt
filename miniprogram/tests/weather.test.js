'use strict';

const assert = require('node:assert/strict');
const {test} = require('node:test');
const {loadTomorrow, loadToday, searchCities} = require('../lib/weather.js');

const HOUR = 3600000;
const FETCH_MS = Date.parse('2026-12-10T16:50:00Z');
const TARGET = '2026-12-12';
const JINAN = {
  id: 1805753, name: '济南', admin1: '山东省', country: '中国',
  latitude: 36.6683, longitude: 116.9972, timezone: 'Asia/Shanghai',
};

function payload({
  start = '2026-12-10T16:00:00Z', timezone = 'Asia/Shanghai', hours = 48,
} = {}) {
  const data = {
    timezone,
    hourly: {
      time: [], apparent_temperature: [], wind_speed_10m: [], wind_gusts_10m: [],
      precipitation_probability: [], precipitation: [],
    },
  };
  for (let i = 0; i < hours; i++) {
    data.hourly.time.push(Date.parse(start) / 1000 + i * 3600);
    data.hourly.apparent_temperature.push(i % 24 - 4);
    data.hourly.wind_speed_10m.push(i % 24 * 2);
    data.hourly.wind_gusts_10m.push(i % 24 * 3);
    data.hourly.precipitation_probability.push(i % 24 * 4);
    data.hourly.precipitation.push(i % 2 === 0 ? 0 : 0.25);
  }
  return data;
}
function mockWx(provider, location) {
  const requests = [], locationCalls = [];
  const api = {
    request(options) {
      const {success, fail, ...sent} = options;
      requests.push(sent);
      const result = provider(sent);
      if (result === 'NETWORK') fail({errMsg: 'simulated'});
      else if (typeof result === 'number') success({statusCode: result, data: {error: true}});
      else success({statusCode: 200, data: result});
    },
    getLocation() { assert.fail('Precise location must never be invoked'); },
    getFuzzyLocation(options) {
      const {success, fail, ...sent} = options;
      locationCalls.push(sent);
      if (location) success(location);
      else fail({errMsg: 'permission denied (synthetic)'});
    },
    setStorageSync() { assert.fail('Do not persist location or weather cache'); },
  };
  return {api, requests, locationCalls};
}
async function at(when, action) {
  const original = Date.now;
  let now = when;
  Date.now = () => now;
  try { return await action(next => { now = next; }); }
  finally { Date.now = original; }
}

test('explicitly selected city wins, UTC+8 tomorrow and outing range use actual local hour samples', () =>
  at(FETCH_MS, async () => {
    const m = mockWx(() => payload(), {latitude: 1, longitude: 2});
    const r = await loadTomorrow(m.api, {
      city: JINAN, coordinates: {latitude: 0, longitude: 0}, allowApproximateLocation: true,
      outing: {startHour: 8, endHour: 11},
    });
    assert.equal(r.status, 'ready');
    assert.deepEqual(r.weather, {
      date: TARGET, timezone: 'Asia/Shanghai', apparentMin: 4, apparentMax: 6,
      morningApparent: 4, afternoonApparent: null, windMax: 20, gustMax: 30,
      rainChanceMax: 40, precipitationTotal: 0.25, sampleCount: 3, windowLabel: '08:00–11:00',
      fetchedAt: FETCH_MS, stale: false, locationSource: 'city', cityLabel: '济南',
    });
    assert.equal(m.locationCalls.length, 0);
    assert.equal(m.requests.length, 1);
    assert.equal(m.requests[0].url, 'https://api.open-meteo.com/v1/forecast');
    assert.deepEqual(m.requests[0].data, {
      latitude: 36.67, longitude: 117, timezone: 'Asia/Shanghai',
      hourly: 'apparent_temperature,precipitation_probability,precipitation,wind_speed_10m,wind_gusts_10m',
      forecast_days: 2, timeformat: 'unixtime',
      temperature_unit: 'celsius', wind_speed_unit: 'kmh', precipitation_unit: 'mm',
    });
  }));

test('no source means no request or permission prompt if the action was not opted in', async () => {
  const m = mockWx(() => assert.fail('No network'), {latitude: 36, longitude: 117});
  for (const options of [undefined, null, {}, {allowApproximateLocation: 'true'}]) {
    assert.deepEqual(await loadTomorrow(m.api, options), {status: 'needs_location', weather: null});
  }
  assert.equal(m.locationCalls.length, 0);
  assert.equal(m.requests.length, 0);
});

test('one explicit fuzzy location call uses WGS84, sends a coarse cell, and returns no coordinates', () =>
  at(FETCH_MS, async () => {
    const m = mockWx(() => payload(), {latitude: 36.668321, longitude: 116.997222, accuracy: 2112});
    const r = await loadTomorrow(m.api, {allowApproximateLocation: true});
    assert.equal(r.status, 'ready');
    assert.deepEqual(m.locationCalls, [{type: 'wgs84'}]);
    assert.equal(m.requests[0].data.latitude, 36.7);
    assert.equal(m.requests[0].data.longitude, 117);
    assert.equal(m.requests[0].data.timezone, 'auto');
    assert.equal(r.weather.locationSource, 'approximate');
    assert.equal(r.weather.cityLabel, '附近');
    assert.equal(r.weather.windowLabel, '07:00–22:00');
    assert.equal(r.weather.sampleCount, 15);
    assert.equal(Object.hasOwn(r.weather, 'latitude'), false);
    assert.equal(Object.hasOwn(r.weather, 'longitude'), false);
  }));

test('denied or unavailable fuzzy permission has a city fallback and no precise fallback', async () => {
  const m = mockWx(() => assert.fail('No network until city selected'));
  for (const wx of [{}, m.api]) {
    assert.deepEqual(await loadTomorrow(wx, {allowApproximateLocation: true}),
      {status: 'location_unavailable', weather: null});
  }
  assert.equal(m.locationCalls.length, 1);
  assert.equal(m.requests.length, 0);
});

test('Chinese city search is bounded, has stable IDs and displays distinct same-named choices', async () => {
  const m = mockWx(() => ({
    results: [
      JINAN, {...JINAN}, {...JINAN, id: undefined, name: '济宁市', longitude: 116.59},
      {name: '非法', latitude: 190, longitude: 100},
      {...JINAN, id: 42, admin1: '另一地', latitude: 35},
    ],
  }));
  assert.deepEqual(await searchCities(m.api, ' a '), []);
  const cities = await searchCities(m.api, ' 济南 ');
  assert.deepEqual(m.requests[0].data, {name: '济南', count: 8, language: 'zh', format: 'json'});
  assert.equal(m.requests[0].url, 'https://geocoding-api.open-meteo.com/v1/search');
  assert.equal(cities.length, 3);
  assert.equal(cities[0].name, '济南');
  assert.equal(cities[1].id, '济宁市:36.67:116.59');
  assert.equal(cities[2].admin1, '另一地');
});

test('ambiguous text-matched city does not silently choose a forecast location', async () => {
  const m = mockWx(() => ({results: [JINAN, {...JINAN, id: 42, admin1: '另一地', latitude: 35}]}));
  assert.deepEqual(await loadTomorrow(m.api, {city: '济南'}), {status: 'needs_location', weather: null});
  assert.equal(m.requests.length, 1);
});

test('empty geocoder results and service failure remain distinguishable', async () => {
  assert.deepEqual(await searchCities(mockWx(() => ({})).api, '济南'), []);
  await assert.rejects(searchCities(mockWx(() => 'NETWORK').api, '济南'), {code: 'transport'});
  await assert.rejects(searchCities(mockWx(() => ({results: {bad: true}})).api, '济南'), {code: 'payload'});
});

test('30-minute memory cache, then explicitly stale only on transport failure for less than six hours', () =>
  at(FETCH_MS, async move => {
    let mode = 'ready';
    const m = mockWx(() => mode === 'ready' ? payload() : 'NETWORK');
    const selected = {city: JINAN};
    const first = await loadTomorrow(m.api, selected);
    first.weather.apparentMin = 900;
    mode = 'bad';
    move(FETCH_MS + 29 * 60000);
    const fresh = await loadTomorrow(m.api, selected);
    assert.equal(fresh.weather.stale, false);
    assert.notEqual(fresh.weather.apparentMin, 900);
    assert.equal(m.requests.length, 1);
    move(FETCH_MS + 30 * 60000);
    const stale = await loadTomorrow(m.api, selected);
    assert.equal(stale.weather.stale, true);
    assert.equal(stale.weather.fetchedAt, FETCH_MS);
    assert.equal(m.requests.length, 2);
    move(FETCH_MS + 6 * HOUR);
    assert.deepEqual(await loadTomorrow(m.api, selected), {status: 'weather_unavailable', weather: null});
  }));

test('no stale fallback from yesterday\'s local forecast after midnight in forecast city', () =>
  at(Date.parse('2026-12-10T15:50:00Z'), async move => {
    let bad = false;
    const m = mockWx(() => bad ? 'NETWORK' : payload({start: '2026-12-09T16:00:00Z'}));
    const options = {city: JINAN};
    assert.equal((await loadTomorrow(m.api, options)).weather.date, '2026-12-11');
    bad = true;
    move(Date.parse('2026-12-10T16:02:00Z'));
    assert.deepEqual(await loadTomorrow(m.api, options), {status: 'weather_unavailable', weather: null});
    assert.equal(m.requests.length, 2);
  }));

test('malformed or incomplete forecasts fail instead of using stale or invented zeroes', () =>
  at(FETCH_MS, async move => {
    let mode = 'good';
    const m = mockWx(() => {
      const p = payload();
      if (mode === 'malformed') p.hourly.precipitation_probability[33] = null;
      return p;
    });
    assert.equal((await loadTomorrow(m.api, {city: JINAN})).status, 'ready');
    mode = 'malformed';
    move(FETCH_MS + HOUR);
    assert.deepEqual(await loadTomorrow(m.api, {city: JINAN}),
      {status: 'weather_unavailable', weather: null});
    for (const alter of [
      p => p.hourly.time.forEach((ts, i, a) => { a[i] = ts + 100; }),
      p => p.hourly.time.splice(34, 1),
      p => p.hourly.time.splice(10, 1, p.hourly.time[9]),
    ]) {
      const other = mockWx(() => { const p = payload(); alter(p); return p; });
      assert.deepEqual(await loadTomorrow(other.api, {city: JINAN}),
        {status: 'weather_unavailable', weather: null});
    }
  }));

test('a DST jump omits the nonexistent local hour rather than reporting a data gap', () =>
  at(Date.parse('2026-03-07T17:00:00Z'), async () => {
    const m = mockWx(() => payload({
      start: '2026-03-07T05:00:00Z', timezone: 'America/New_York', hours: 48,
    }));
    const r = await loadTomorrow(m.api, {
      city: {name: '纽约', latitude: 40.7, longitude: -74, timezone: 'America/New_York'},
      outing: {startHour: 0, endHour: 5},
    });
    assert.equal(r.status, 'ready');
    assert.equal(r.weather.date, '2026-03-08');
    assert.equal(r.weather.sampleCount, 4);
    assert.equal(r.weather.apparentMax, -1);
  }));

test('bad window fails without an unrelated request and a different window cannot reuse the first one', () =>
  at(FETCH_MS, async () => {
    const m = mockWx(() => payload());
    const one = await loadTomorrow(m.api, {city: JINAN, outing: {startHour: 10, endHour: 10}});
    assert.equal(one.status, 'weather_unavailable');
    assert.equal(m.requests.length, 0);
    const morning = await loadTomorrow(m.api, {city: JINAN, outing: {startHour: 7, endHour: 10}});
    const evening = await loadTomorrow(m.api, {city: JINAN, outing: {startHour: 19, endHour: 22}});
    assert.ok(evening.weather.apparentMin > morning.weather.apparentMax);
    assert.equal(m.requests.length, 2);
  }));

test('today uses venue-local current date and never tomorrow temperatures', () =>
  at(FETCH_MS, async () => {
    const m = mockWx(request => {
      const data = payload({hours: request.data.forecast_days * 24});
      data.hourly.apparent_temperature[8] = 25;
      return data;
    });
    const options = {city: JINAN, outing: {startHour: 8, endHour: 9}};
    const today = await loadToday(m.api, options);
    const tomorrow = await loadTomorrow(m.api, options);
    assert.equal(today.weather.date, '2026-12-11');
    assert.equal(today.weather.apparentMin, 25);
    assert.equal(tomorrow.weather.date, '2026-12-12');
    assert.equal(tomorrow.weather.apparentMin, 4);
    assert.deepEqual(m.requests.map(req => req.data.forecast_days), [1, 2]);
  }));

test('today local time shrinks the sample window, even inside the fresh cache interval', () =>
  at(Date.parse('2026-12-10T23:58:00Z'), async move => {
    let net = true;
    const m = mockWx(() => net ? payload({hours:24}) : 'NETWORK');
    const options = {city: JINAN, outing: {startHour: 7, endHour: 12}};
    const morning = await loadToday(m.api, options);
    assert.equal(morning.weather.windowLabel, '08:00–12:00');
    assert.equal(morning.weather.sampleCount, 4);
    move(Date.parse('2026-12-11T00:02:00Z'));
    net = false;
    assert.equal((await loadToday(m.api, options)).status, 'weather_unavailable');
    net = true;
    const later = await loadToday(m.api, options);
    assert.equal(later.weather.windowLabel, '09:00–12:00');
    assert.equal(later.weather.sampleCount, 3);
    assert.equal(m.requests.length, 3);
    move(Date.parse('2026-12-11T04:15:00Z'));
    const passed = await loadToday(m.api, options);
    assert.deepEqual(passed, {status:'window_past', weather:null});
  }));

test('today does not automatically use fuzzy location without opt in, or reuse yesterday across local midnight', async () => {
  const empty = mockWx(() => assert.fail('unexpected external request'));
  assert.equal((await loadToday(empty.api)).status, 'needs_location');
  assert.equal(empty.locationCalls.length, 0);
  await at(Date.parse('2026-12-11T15:00:00Z'), async move => {
    let mode = 'good';
    const m = mockWx(() => mode === 'good' ? payload({hours:24}) : 'NETWORK');
    const options = {city:JINAN, outing:{startHour:23,endHour:24}};
    const old = await loadToday(m.api, options);
    assert.equal(old.weather.date, '2026-12-11');
    mode = 'bad';
    move(Date.parse('2026-12-11T16:01:00Z'));
    assert.deepEqual(await loadToday(m.api, options), {status:'weather_unavailable',weather:null});
    assert.equal(m.requests.length, 2);
  });
});
