/* Automatic forecast state. No network endpoints, DOM, location access, or storage by itself. */
(function (root, make) {
  'use strict';
  const api = make();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.WardrobeWeatherFlow = api;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';
  const FRESH_MS = 30 * 60 * 1000;
  const MAX_AGE_MS = 6 * 60 * 60 * 1000;
  function ms(value) {
    const n = value instanceof Date ? value.getTime() : value;
    if (!Number.isFinite(n)) throw new TypeError('时间无效。');
    return n;
  }
  function dateInZone(zone, offset = 1, now = Date.now()) {
    if (!Number.isSafeInteger(offset) || Math.abs(offset) > 3660) throw new TypeError('日期偏移无效。');
    const parts = new Intl.DateTimeFormat('en-CA-u-ca-gregory-nu-latn', {
      timeZone: zone && zone !== 'auto' ? zone : undefined,
      year: 'numeric', month: '2-digit', day: '2-digit'
    }).formatToParts(ms(now));
    const pick = name => Number(parts.find(x => x.type === name).value);
    return new Date(Date.UTC(pick('year'), pick('month') - 1, pick('day') + offset)).toISOString().slice(0,10);
  }
  function period(range = {}) {
    const {start = 8, end = 19} = range;
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end < start || end > 23)
      throw new TypeError('出门时段无效。');
    return {start, end};
  }
  function placeKey(place, range = {}) {
    if (!place || !Number.isFinite(place.latitude) || Math.abs(place.latitude) > 90 ||
        !Number.isFinite(place.longitude) || Math.abs(place.longitude) > 180)
      throw new TypeError('城市坐标无效。');
    const zone = place.timezone || 'auto';
    if (typeof zone !== 'string' || zone.length > 100) throw new TypeError('城市时区无效。');
    if (zone !== 'auto') dateInZone(zone, 0, 0);
    const {start, end} = period(range);
    // The provider receives coordinates rounded to the same precision.
    return JSON.stringify([place.latitude.toFixed(3), place.longitude.toFixed(3), zone, start, end]);
  }
  function realWeather(w, place, range, now) {
    if (!w || typeof w !== 'object' || typeof w.timezone !== 'string' || !w.timezone ||
        w.timezone === 'auto' || (place.timezone && place.timezone !== 'auto' && w.timezone !== place.timezone) ||
        typeof w.source !== 'string' || !w.source.trim() || w.source.length > 100 ||
        ![w.temp,w.low,w.high,w.rain,w.wind].every(Number.isFinite) ||
        w.low < -100 || w.high > 90 || w.low > w.temp || w.temp > w.high ||
        w.rain < 0 || w.rain > 100 || w.wind < 0 || w.wind > 500)
      return false;
    const r = period(range);
    if ((w.start != null && w.start !== r.start) || (w.end != null && w.end !== r.end)) return false;
    return w.date === dateInZone(w.timezone, 1, now);
  }
  function validCache(record, {place, range = {}, now = Date.now(), maxAge = MAX_AGE_MS} = {}) {
    try {
      if (!record || record.key !== placeKey(place, range) || !Number.isFinite(record.fetchedAt) ||
          !Number.isFinite(maxAge) || maxAge < 0) return false;
      const current = ms(now), age = current - record.fetchedAt;
      return age >= 0 && age <= Math.min(maxAge, MAX_AGE_MS) && realWeather(record.weather, place, range, current);
    } catch (_) { return false; }
  }
  function abortError() {
    const e = new Error('天气请求已被新的地点或时段替代。'); e.name = 'AbortError'; return e;
  }
  function copy(record) { return {...record, weather:{...record.weather}}; }
  function create({forecast, now = Date.now, onUpdate, save} = {}) {
    if (typeof forecast !== 'function' || typeof now !== 'function') throw new TypeError('请提供天气预报函数。');
    let cache = null, generation = 0, active = null, pending = new Map(), writes = Promise.resolve();
    function clear() {
      ++generation; active = null; cache = null; pending = new Map();
    }
    function restore(record) {
      clear();
      if (record && typeof record.key === 'string' && typeof record.weather === 'object' &&
          record.weather && Number.isFinite(record.fetchedAt)) cache = copy(record);
    }
    function publish(result, fresh, expected) {
      if (generation !== expected) throw abortError();
      if (fresh) {
        cache = copy(result);
        if (typeof save === 'function') {
          // Serialize durable writes: an older, slower storage write cannot finish last.
          const entry = copy(result);
          writes = writes.then(() => { if (generation === expected) return save(entry); }).catch(() => {});
        }
      }
      if (typeof onUpdate === 'function') {
        // A rendering/storage failure must not masquerade as a forecast outage.
        try { Promise.resolve(onUpdate(copy(result))).catch(() => {}); } catch (_) {}
      }
      return copy(result);
    }
    function refresh(place, range = {}, {force = false} = {}) {
      let key, r, at;
      try { r = period(range); key = placeKey(place, r); at = ms(now()); }
      catch (e) { return Promise.reject(e); }
      // Snapshot values so later mutations of the caller's selection cannot change this request.
      const location = {...place};
      // Coordinate-only queries do not know their destination timezone until the response.
      // The response date is always validated against its own timezone before use.
      const flightKey = key + '|' + (location.timezone && location.timezone !== 'auto'
        ? dateInZone(location.timezone, 1, at) : new Date(at).toISOString().slice(0,10));
      if (active && active.key === flightKey) return active.promise;
      const expected = ++generation;
      const isCurrent = () => generation === expected;
      if (!force && validCache(cache, {place:location, range:r, now:at, maxAge:FRESH_MS})) {
        active = null;
        return Promise.resolve(publish({...cache, cached:true, stale:false}, false, expected));
      }
      const flights = pending;
      let network = flights.get(flightKey);
      if (!network) {
        network = Promise.resolve().then(() => forecast(location, {...r}));
        flights.set(flightKey, network);
        const cleanup = () => { if (flights.get(flightKey) === network) flights.delete(flightKey); };
        network.then(cleanup, cleanup);
      }
      const promise = network.then(weather => {
        if (!isCurrent()) throw abortError();
        const time = ms(now());
        if (!realWeather(weather, location, r, time)) throw new Error('预报已过期或数据不完整。');
        return publish({weather, cached:false, stale:false, fetchedAt:time, key}, true, expected);
      }).catch(e => {
        if (!isCurrent()) throw abortError();
        if (validCache(cache, {place:location, range:r, now:now()})) {
          return publish({...cache, cached:true, stale:true}, false, expected);
        }
        throw e;
      }).finally(() => { if (isCurrent()) active = null; });
      active = {key:flightKey, promise};
      return promise;
    }
    return Object.freeze({restore, refresh, clear});
  }
  return Object.freeze({dateInZone, placeKey, validCache, create, FRESH_MS, MAX_AGE_MS});
});
