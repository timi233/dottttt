'use strict';

// These hosts need to be configured as request domains in the WeChat console.
// No wardrobe photos, account identifiers, or precise coordinates go to them.
const FORECAST = 'https://api.open-meteo.com/v1/forecast';
const GEOCODE = 'https://geocoding-api.open-meteo.com/v1/search';
const HOUR = 3600000;
const TTL = 30 * 60000;
const MAX_STALE = 6 * HOUR;
const FIELDS = [
  'apparent_temperature', 'precipitation_probability', 'precipitation',
  'wind_speed_10m', 'wind_gusts_10m',
];
const BUCKETS = new WeakMap();

function plainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}
function bounded(value, lower, upper) {
  return typeof value === 'number' && Number.isFinite(value) && value >= lower && value <= upper;
}
function shortText(value, max) {
  return typeof value === 'string' ? value.trim().slice(0, max) : '';
}
function cleanTimeZone(value) {
  return typeof value === 'string' && value.length <= 70
    && /^(?:GMT|UTC|[A-Za-z][A-Za-z0-9_+-]*(?:\/[A-Za-z0-9_+-]+)+)$/.test(value) ? value : '';
}
function formatError(code) {
  const error = new Error(code);
  error.code = code;
  return error;
}
function readCoordinates(value, decimals) {
  if (!plainObject(value) || !bounded(value.latitude, -90, 90) || !bounded(value.longitude, -180, 180)) {
    return null;
  }
  const scale = Math.pow(10, decimals);
  return {
    latitude: Math.round(value.latitude * scale) / scale,
    longitude: Math.round(value.longitude * scale) / scale,
  };
}
function readCity(value) {
  const coords = readCoordinates(value, 2);
  const name = coords && shortText(value.name, 60);
  if (!name) return null;
  const id = (Number.isSafeInteger(value.id) && value.id > 0) || (typeof value.id === 'string' && /^[A-Za-z0-9_.:-]{1,80}$/.test(value.id))
    ? value.id : name + ':' + coords.latitude + ':' + coords.longitude;
  return {
    id, name, admin1: shortText(value.admin1, 60),
    country: shortText(value.country, 60), ...coords, timezone: cleanTimeZone(value.timezone),
  };
}
function callWx(api, method, options) {
  return new Promise((resolve, reject) => {
    if (api == null || typeof api[method] !== 'function') {
      reject(formatError('unsupported'));
      return;
    }
    try {
      api[method]({
        ...options,
        success: resolve,
        fail: () => reject(formatError('transport')),
      });
    } catch (_) {
      reject(formatError('transport'));
    }
  });
}
async function getJson(wxApi, url, data) {
  const reply = await callWx(wxApi, 'request', {
    url, data, method: 'GET', dataType: 'json', timeout: 8000,
  });
  if (!plainObject(reply) || !Number.isInteger(reply.statusCode)) throw formatError('payload');
  if (reply.statusCode >= 500 && reply.statusCode <= 599) throw formatError('transport');
  if (reply.statusCode !== 200 || !plainObject(reply.data) || reply.data.error === true) {
    throw formatError('payload');
  }
  return reply.data;
}

function queryText(value) {
  if (typeof value !== 'string') return '';
  const text = value.trim().replace(/\s+/g, ' ');
  if (text.length < 2 || text.length > 60 || /[\u0000-\u001f\u007f]/.test(text)) return '';
  return text;
}

async function searchCities(wxApi, query) {
  const name = queryText(query);
  if (!name) return [];
  const data = await getJson(wxApi, GEOCODE, {name, count: 8, language: 'zh', format: 'json'});
  if (data.results === undefined) return [];
  if (!Array.isArray(data.results)) throw formatError('payload');
  const cities = [], seen = new Set();
  for (const item of data.results.slice(0, 24)) {
    const city = readCity(item);
    if (!city) continue;
    const key = [city.name, city.admin1, city.country, city.latitude, city.longitude].join('/');
    if (!seen.has(key)) { seen.add(key); cities.push(city); }
    if (cities.length === 8) break;
  }
  return cities;
}

const FIXED_CLOCKS = Object.freeze({
  UTC: 0, GMT: 0, 'Etc/UTC': 0, 'Etc/GMT': 0,
  'Asia/Shanghai': 8, 'Asia/Chongqing': 8, 'Asia/Harbin': 8, 'Asia/Hong_Kong': 8,
  'Asia/Macau': 8, 'Asia/Taipei': 8, 'Asia/Singapore': 8, 'Asia/Tokyo': 9,
  'Asia/Seoul': 9,
});
function venueClock(timezone) {
  if (typeof Intl !== 'undefined' && typeof Intl.DateTimeFormat === 'function') {
    try {
      const format = new Intl.DateTimeFormat('en-GB', {
        timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      });
      if (typeof format.formatToParts === 'function') {
        return timestamp => {
          const parts = {};
          for (const part of format.formatToParts(new Date(timestamp))) parts[part.type] = part.value;
          // Older CLDR variants can produce 24:xx for a midnight displayed
          // with that same calendar date. Interpret its wall hour as 00.
          const hour = Number(parts.hour) % 24;
          return {date: parts.year + '-' + parts.month + '-' + parts.day, hour, minute: Number(parts.minute)};
        };
      }
    } catch (_) { /* A timezone may be unavailable on some device runtimes. */ }
  }
  if (!Object.prototype.hasOwnProperty.call(FIXED_CLOCKS, timezone)) throw formatError('timezone');
  const offset = FIXED_CLOCKS[timezone];
  return timestamp => {
    const effective = new Date(timestamp + offset * HOUR);
    return {date: effective.toISOString().slice(0, 10), hour: effective.getUTCHours(), minute: effective.getUTCMinutes()};
  };
}
function nextDate(day) {
  const iso = new Date(day + 'T00:00:00.000Z');
  iso.setUTCDate(iso.getUTCDate() + 1);
  return iso.toISOString().slice(0, 10);
}
function outingWindow(outing) {
  if (outing == null) return {startHour: 7, endHour: 22};
  if (!plainObject(outing) || !Number.isInteger(outing.startHour) || !Number.isInteger(outing.endHour)
      || outing.startHour < 0 || outing.endHour > 24 || outing.endHour <= outing.startHour) {
    return null;
  }
  return {startHour: outing.startHour, endHour: outing.endHour};
}
function pad(hour) { return (hour < 10 ? '0' : '') + hour; }
function atHour(local, date, window) {
  return local.date === date && local.minute === 0
    && local.hour >= window.startHour && local.hour < window.endHour;
}
function forecastSummary(payload, now, window, horizon) {
  const timezone = cleanTimeZone(payload.timezone);
  const hourly = payload.hourly;
  if (!timezone || !plainObject(hourly) || !Array.isArray(hourly.time) || !hourly.time.length
      || hourly.time.length > 72 || !FIELDS.every(field => Array.isArray(hourly[field])
      && hourly[field].length === hourly.time.length)) {
    throw formatError('payload');
  }
  const clock = venueClock(timezone);
  const day = clock(now).date;
  const date = horizon === 0 ? day : nextDate(day);
  // Establish all intended wall-clock points independently of the response.
  // In particular a skipped or repeated DST hour must not look like a data
  // gap. Current official timezone offsets use 15-minute increments.
  const centre = Date.parse(date + 'T00:00:00Z');
  const expected = new Set();
  let matchesWallHour = false;
  for (let t = centre - 15 * HOUR; t < centre + 39 * HOUR; t += HOUR / 4) {
    if (atHour(clock(t), date, window)) {
      matchesWallHour = true;
      if (horizon !== 0 || t >= now) expected.add(t / 1000);
    }
  }
  if (!expected.size) throw formatError(horizon === 0 && matchesWallHour ? 'window_past' : 'payload');
  const firstSample = expected.values().next().value * 1000;
  const samples = [];
  let last = 0;
  for (let i = 0; i < hourly.time.length; i++) {
    const ts = hourly.time[i];
    if (!bounded(ts, 1, 4102444800) || !Number.isInteger(ts) || ts <= last) throw formatError('payload');
    last = ts;
    if (!expected.delete(ts)) continue;
    const [apparent, probability, amount, wind, gust] = FIELDS.map(field => hourly[field][i]);
    if (!bounded(apparent, -110, 75) || !bounded(probability, 0, 100) || !bounded(amount, 0, 400)
        || !bounded(wind, 0, 450) || !bounded(gust, 0, 550)) throw formatError('payload');
    const local = clock(ts * 1000);
    samples.push({hour: local.hour, apparent, probability, amount, wind, gust});
  }
  if (expected.size || !samples.length) throw formatError('payload');
  const apparent = samples.map(row => row.apparent);
  const weather = {
    date, timezone,
    apparentMin: Math.min(...apparent), apparentMax: Math.max(...apparent),
    morningApparent: (samples.find(row => row.hour >= 7 && row.hour <= 10) || {}).apparent ?? null,
    afternoonApparent: (samples.find(row => row.hour >= 13 && row.hour <= 16) || {}).apparent ?? null,
    windMax: Math.max(...samples.map(row => row.wind)), gustMax: Math.max(...samples.map(row => row.gust)),
    rainChanceMax: Math.max(...samples.map(row => row.probability)),
    precipitationTotal: Math.round(samples.reduce((sum, row) => sum + row.amount, 0) * 100) / 100,
    sampleCount: samples.length,
    windowLabel: pad(horizon === 0 ? samples[0].hour : window.startHour) + ':00–' + pad(window.endHour) + ':00',
  };
  if (horizon === 0) weather.horizon = 'today';
  return {weather, cacheThrough: horizon === 0 ? firstSample : null};
}

function getBucket(wxApi) {
  if (wxApi === null || (typeof wxApi !== 'object' && typeof wxApi !== 'function')) return null;
  let bucket = BUCKETS.get(wxApi);
  if (!bucket) { bucket = new Map(); BUCKETS.set(wxApi, bucket); }
  return bucket;
}
function remember(bucket, key, weather) {
  if (!bucket) return;
  bucket.delete(key);
  bucket.set(key, weather);
  if (bucket.size > 12) bucket.delete(bucket.keys().next().value);
}
function freshEnough(record, now, maximum, horizon) {
  if (!record || now < record.weather.fetchedAt || now - record.weather.fetchedAt >= maximum
      || (record.cacheThrough !== null && now > record.cacheThrough)) return false;
  try {
    const day = venueClock(record.weather.timezone)(now).date;
    return record.weather.date === (horizon === 0 ? day : nextDate(day));
  } catch (_) { return false; }
}
function present(weather, stale, source, label) {
  return {status: 'ready', weather: {...weather, stale, locationSource: source, cityLabel: label}};
}
function unavailable(status) { return {status, weather: null}; }
function forecastKey(horizon, lat, lon, tz, window) {
  return [horizon, lat, lon, tz || 'auto', window.startHour, window.endHour].join('|');
}
// Synchronous memory-only lookup for a chosen city. No persistent location,
// stale fallback, permission prompt or network; same validity checks as load.
function readFreshCity(wxApi, options, day) {
  if (!options || (day !== 'today' && day !== 'tomorrow')) return null;
  const city = readCity(options.city), window = outingWindow(options.outing);
  if (!city || !window) return null;
  const horizon = day === 'today' ? 0 : 1;
  const cache = BUCKETS.get(wxApi);
  const hit = cache && cache.get(forecastKey(horizon, city.latitude, city.longitude, city.timezone, window));
  return freshEnough(hit, Date.now(), TTL, horizon) ? present(hit.weather, false, 'city', city.name) : null;
}

/**
 * A chosen city wins over location. Only an explicit, consent-scoped boolean
 * may invoke WeChat's fuzzy location API. No precise API or raw-position return.
 */
async function load(wxApi, options, horizon) {
  if (!plainObject(options)) return unavailable('needs_location');
  const window = outingWindow(options.outing);
  if (!window) return unavailable('weather_unavailable');
  let city = readCity(options.city);
  if (!city && typeof options.city === 'string' && queryText(options.city)) {
    try {
      const cities = await searchCities(wxApi, options.city);
      const target = options.city.trim().toLowerCase();
      const exact = cities.filter(candidate => candidate.name.toLowerCase() === target);
      if (exact.length !== 1) return unavailable('needs_location');
      city = exact[0];
    } catch (_) { return unavailable('weather_unavailable'); }
  }
  let coordinates = city || readCoordinates(options.coordinates, 1);
  const source = city ? 'city' : 'approximate';
  if (!coordinates) {
    if (options.allowApproximateLocation !== true) return unavailable('needs_location');
    try { coordinates = readCoordinates(await callWx(wxApi, 'getFuzzyLocation', {type: 'wgs84'}), 1); }
    catch (_) { return unavailable('location_unavailable'); }
    if (!coordinates) return unavailable('location_unavailable');
  }
  const label = city ? city.name : '附近';
  const request = {
    latitude: coordinates.latitude, longitude: coordinates.longitude, timezone: city?.timezone || 'auto',
    hourly: FIELDS.join(','), forecast_days: horizon === 0 ? 1 : 2, timeformat: 'unixtime',
    temperature_unit: 'celsius', wind_speed_unit: 'kmh', precipitation_unit: 'mm',
  };
  const cache = getBucket(wxApi);
  const key = forecastKey(horizon, request.latitude, request.longitude, request.timezone, window);
  const before = Date.now();
  if (cache) for (const [entryKey, entry] of cache) {
    if (before < entry.weather.fetchedAt || before - entry.weather.fetchedAt >= MAX_STALE) cache.delete(entryKey);
  }
  const cached = cache && cache.get(key);
  if (freshEnough(cached, before, TTL, horizon)) return present(cached.weather, false, source, label);
  try {
    const json = await getJson(wxApi, FORECAST, request);
    const readAt = Date.now();
    const record = forecastSummary(json, readAt, window, horizon);
    record.weather.fetchedAt = readAt;
    remember(cache, key, record);
    return present(record.weather, false, source, label);
  } catch (err) {
    const now = Date.now();
    if (err && err.code === 'window_past') return unavailable('window_past');
    if (err && err.code === 'transport' && freshEnough(cached, now, MAX_STALE, horizon)) {
      return present(cached.weather, true, source, label);
    }
    return unavailable('weather_unavailable');
  }
}

// Preserve the original tomorrow method, result fields and fixed date scope.
function loadTomorrow(wxApi, options = {}) { return load(wxApi, options, 1); }
function loadToday(wxApi, options = {}) { return load(wxApi, options, 0); }

module.exports = {loadTomorrow, loadToday, searchCities, readFreshCity};
