'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {createClient} = require('../weather.js');

const units = {
  time: 'unixtime',
  apparent_temperature: '°C',
  wind_speed_10m: 'km/h',
  precipitation_probability: '%'
};
const city = {
  name: '济南', admin1: '山东', country: '中国', latitude: 36.66833,
  longitude: 116.99722, timezone: 'Asia/Shanghai'
};
const res = data => ({ok: true, json: async () => data});

function fixture({zone = 'Asia/Shanghai', first = '2026-12-09T16:00:00Z', fill = () => [7, 10, 12]} = {}) {
  const hourly = {time: [], apparent_temperature: [], precipitation_probability: [], wind_speed_10m: []};
  for (let i = 0; i < 72; i++) {
    const [temp, rain, wind] = fill(i);
    hourly.time.push(Date.parse(first) / 1000 + i * 3600);
    hourly.apparent_temperature.push(temp);
    hourly.precipitation_probability.push(rain);
    hourly.wind_speed_10m.push(wind);
  }
  return {timezone: zone, hourly, hourly_units: units};
}

test('city lookup uses Chinese, normalizes suffix only on fallback and validates ambiguous candidates', async () => {
  const calls = [];
  const a = createClient({fetchImpl: async (url, options) => {
    const u = new URL(url);
    calls.push(u.searchParams.get('name'));
    assert.equal(u.origin, 'https://geocoding-api.open-meteo.com');
    assert.equal(u.searchParams.get('language'), 'zh');
    assert.equal(options.method, 'GET');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.referrerPolicy, 'no-referrer');
    assert.equal(options.redirect, 'error');
    if (calls.length === 1) return res({});
    return res({results: [city, city, {...city, latitude: '36'}, {...city, timezone: '???'}]});
  }});
  assert.deepEqual(await a.searchCity('  济南市  '), [
    {name: '济南', admin: '山东', country: '中国', latitude: 36.66833, longitude: 116.99722, timezone: 'Asia/Shanghai'}
  ]);
  assert.deepEqual(calls, ['济南市', '济南']);
});

test('tomorrow is calculated in city timezone while user device/UTC date differs', async () => {
  const data = fixture({
    fill(i) {
      if (i === 32) return [-2, 99, 16]; // outing start: prior-hour rain excluded
      if (i === 33) return [2, 35, 41];
      if (i === 34) return [6, 70, 12];
      return [77, 100, 130];
    }
  });
  const a = createClient({
    now: () => Date.parse('2026-12-09T22:00:00Z'), // Dec 10 in Jinan
    fetchImpl: async (url, options) => {
      const u = new URL(url);
      assert.equal(u.origin, 'https://api.open-meteo.com');
      assert.equal(u.searchParams.get('forecast_days'), '3');
      assert.equal(u.searchParams.get('timezone'), 'auto');
      assert.equal(u.searchParams.get('timeformat'), 'unixtime');
      assert.equal(u.searchParams.get('latitude'), '36.668');
      assert.equal(u.searchParams.get('longitude'), '116.997');
      assert.equal(u.searchParams.get('hourly'), 'apparent_temperature,precipitation_probability,wind_speed_10m');
      assert.equal(u.searchParams.has('apikey'), false);
      assert.equal(options.credentials, 'omit');
      return res(data);
    }
  });
  assert.deepEqual(await a.forecast(city, {start: 8, end: 10}), {
    source: 'Open-Meteo', timezone: 'Asia/Shanghai', date: '2026-12-11',
    start: 8, end: 10, samples: 3, temp: 2, low: -2, high: 6, rain: 70, wind: 41
  });
});

test('DST at destination: use epoch + city time, rather than adding fixed offset', async () => {
  const data = fixture({
    zone: 'America/New_York', first: '2026-03-07T05:00:00Z',
    fill(i) { return i === 31 ? [8, 4, 1] : [20, 30, 3]; }
  });
  const a = createClient({
    now: () => Date.parse('2026-03-07T21:00:00Z'),
    fetchImpl: async () => res(data)
  });
  // On Mar 8, 08:00 local is 12:00Z, which is sample 31.
  const actual = await a.forecast({latitude: 41, longitude: -74, timezone: 'auto'}, {start: 8, end: 8});
  assert.equal(actual.temp, 8);
  assert.equal(actual.rain, 4);
  assert.equal(actual.date, '2026-03-08');
});

test('rejects invalid input before accessing provider and reports timeout/outage cleanly', async () => {
  let requests = 0;
  const a = createClient({timeout: 15, fetchImpl: async () => {
    requests++;
    return {ok: false};
  }});
  assert.deepEqual(await a.searchCity('  '), []);
  assert.deepEqual(await a.searchCity('京'), []);
  await assert.rejects(a.searchCity('/?!'), /城市名/);
  await assert.rejects(a.forecast(null), /有效的城市/);
  await assert.rejects(a.forecast({...city, latitude: Infinity}), /有效的城市/);
  await assert.rejects(a.forecast(city, {start: 22, end: 1}), /出门时段/);
  assert.equal(requests, 0);
  await assert.rejects(a.searchCity('上海'), /城市搜索服务.*重试/);
  await assert.rejects(a.forecast(city), /天气服务.*重试/);
  const stalled = createClient({timeout: 15, fetchImpl: () => new Promise(() => {})});
  await assert.rejects(stalled.forecast(city), /天气服务.*重试/);
});

test('invalid response fails rather than inventing weather, and current-date rollover is checked', async () => {
  let use = fixture({
    fill(i) { return i === 34 ? [null, 0, 10] : [9, 5, 15]; }
  });
  let now = Date.parse('2026-12-09T22:00:00Z');
  const a = createClient({now: () => now, fetchImpl: async () => res(use)});
  await assert.rejects(a.forecast(city), /该|数据不完整/);
  use = fixture();
  use.hourly_units = {...units, wind_speed_10m: 'mp/h'};
  await assert.rejects(a.forecast(city), /数据不完整/);
  use = fixture();
  use.hourly.time[1] = use.hourly.time[0];
  await assert.rejects(a.forecast(city), /数据不完整/);
  use = fixture();
  now = Date.parse('2026-12-17T14:00:00Z');
  await assert.rejects(a.forecast(city), /没有明天/);
});
