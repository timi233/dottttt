/* Personal-use weather lookup. Provider: https://open-meteo.com/ (CC BY 4.0 data).
 * Docs: https://open-meteo.com/en/docs and https://open-meteo.com/en/docs/geocoding-api
 * Only the typed location or selected coordinates are sent. Never pass clothing/profile data.
 */
(function (root, factory) {
  'use strict';
  const weather = factory();
  if (typeof module === 'object' && module.exports) module.exports = weather;
  else root.WardrobeWeather = weather;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';

  const GEOCODING_URL = 'https://geocoding-api.open-meteo.com/v1/search';
  const FORECAST_URL = 'https://api.open-meteo.com/v1/forecast';
  const SOURCE = 'Open-Meteo';
  const METRICS = ['apparent_temperature', 'precipitation_probability', 'wind_speed_10m'];
  const TIMEOUT = 9000;

  function endpoint(base, params) {
    const url = new URL(base);
    Object.entries(params).forEach(([key, value]) => url.searchParams.set(key, value));
    return url.toString();
  }

  function coordinate(value, max) {
    return Number.isFinite(value) && Math.abs(value) <= max;
  }

  function zoneFormat(zone) {
    if (typeof zone !== 'string' || !zone || zone.length > 80) throw new Error('天气服务未返回有效时区。');
    try {
      return new Intl.DateTimeFormat('en-CA-u-ca-gregory-nu-latn', {
        timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
      });
    } catch (_) {
      throw new Error('天气服务未返回有效时区。');
    }
  }

  function localParts(formatter, value) {
    const parts = Object.create(null);
    for (const {type, value: part} of formatter.formatToParts(value)) parts[type] = part;
    const date = `${parts.year}-${parts.month}-${parts.day}`;
    return {date, hour: Number(parts.hour) % 24, minute: Number(parts.minute)};
  }

  function dayAfter(date) {
    return new Date(Date.parse(`${date}T12:00:00Z`) + 86_400_000).toISOString().slice(0, 10);
  }

  function simplifyPlaces(data) {
    if (data.results == null) return [];
    if (!Array.isArray(data.results)) throw new Error('城市搜索服务返回的数据不完整。');
    const list = [];
    const seen = new Set();
    for (const city of data.results.slice(0, 30)) {
      if (!city || typeof city.name !== 'string' || !city.name.trim() ||
          !coordinate(city.latitude, 90) || !coordinate(city.longitude, 180)) continue;
      try { zoneFormat(city.timezone); } catch (_) { continue; }
      const key = `${city.name}|${city.latitude}|${city.longitude}`;
      if (seen.has(key)) continue;
      seen.add(key);
      list.push({
        name: city.name.trim().slice(0, 100),
        admin: typeof city.admin1 === 'string' ? city.admin1.trim().slice(0, 100) : '',
        country: typeof city.country === 'string' ? city.country.trim().slice(0, 100) : '',
        latitude: city.latitude, longitude: city.longitude, timezone: city.timezone
      });
      if (list.length === 8) break;
    }
    return list;
  }

  function outing(options = {}) {
    const {start = 8, end = 19} = options;
    if (!Number.isInteger(start) || !Number.isInteger(end) ||
        start < 0 || end > 23 || end < start) {
      throw new Error('出门时段需要填写同一天的整点，开始时间不能晚于结束时间。');
    }
    return {start, end};
  }

  function summarize(data, now, options = {}) {
    const {start, end} = outing(options);
    const {timezone, hourly, hourly_units: units} = data;
    const f = zoneFormat(timezone);
    const date = dayAfter(localParts(f, now).date);
    const times = hourly && hourly.time;
    if (!Array.isArray(times) || !times.length || times.length > 96 ||
        (units && (units.time !== 'unixtime' || units.apparent_temperature !== '°C' ||
          units.precipitation_probability !== '%' || units.wind_speed_10m !== 'km/h')) ||
        !METRICS.every(key => Array.isArray(hourly[key]) && hourly[key].length === times.length) ||
        !times.every((stamp, i) => Number.isSafeInteger(stamp) && stamp >= 946684800 &&
          stamp <= 4102444800 && (!i || stamp - times[i - 1] === 3600))) {
      throw new Error('天气服务返回的数据不完整，暂时不能生成天气建议。');
    }

    const values = [];
    for (let i = 0; i < times.length; i++) {
      const {date: forecastDate, hour} = localParts(f, times[i] * 1000);
      if (date !== forecastDate || hour < start || hour > end) continue;
      const [temp, rain, wind] = METRICS.map(key => hourly[key][i]);
      if (!Number.isFinite(temp) || !Number.isFinite(rain) || !Number.isFinite(wind) ||
          temp < -100 || temp > 90 || rain < 0 || rain > 100 || wind < 0 || wind > 500) {
        throw new Error('这个时段的天气数据不完整，请改填体感温度。');
      }
      values.push({hour, temp, rain, wind});
    }
    // A validated hourly series may legitimately skip a local hour on the spring DST boundary.
    // Forecast requests cover three local days, so any reasonable outing must occur in the middle.
    if (!values.length || localParts(f, times[0] * 1000).date >= date ||
        localParts(f, times[times.length - 1] * 1000).date <= date) {
      throw new Error('没有明天该时段的天气预报，请改填体感温度。');
    }
    const temperatures = values.map(v => v.temp);
    // Precipitation probability applies to the previous hour. A one-hour-point
    // selection is the exception: show the probability near that point.
    const rainValues = values.filter(v => start === end || v.hour > start);
    const round = n => Math.round(n * 10) / 10;
    return {
      source: SOURCE, timezone, date, start, end, samples: values.length,
      temp: round(temperatures.reduce((sum, v) => sum + v, 0) / values.length),
      low: round(Math.min(...temperatures)), high: round(Math.max(...temperatures)),
      rain: Math.round(Math.max(...(rainValues.length ? rainValues : values).map(v => v.rain))),
      wind: round(Math.max(...values.map(v => v.wind)))
    };
  }

  function createClient({
    fetchImpl = (...args) => globalThis.fetch(...args), now = () => Date.now(), timeout = TIMEOUT
  } = {}) {
    async function fetchData(url, label) {
      const aborter = new AbortController();
      let id;
      const stop = new Promise((_, reject) => {
        id = setTimeout(() => {
          aborter.abort();
          reject(new Error('timeout'));
        }, timeout);
      });
      try {
        return await Promise.race([(async () => {
          const response = await fetchImpl(url, {
            method: 'GET', signal: aborter.signal, credentials: 'omit',
            redirect: 'error', referrerPolicy: 'no-referrer'
          });
          if (!response || !response.ok) throw new Error('HTTP error');
          const data = await response.json();
          if (!data || typeof data !== 'object' || Array.isArray(data) || data.error) {
            throw new Error('Invalid response');
          }
          return data;
        })(), stop]);
      } catch (_) {
        throw new Error(`${label}暂时无法连接，请稍后重试。`);
      } finally {
        clearTimeout(id);
      }
    }

    async function searchCity(query) {
      const value = typeof query === 'string' ?
        query.trim().normalize('NFKC').replace(/\s+/g, ' ') : '';
      if (!value || Array.from(value).length < 2) return [];
      if (value.length > 80 || /[\u0000-\u001f\u007f]/.test(value) || !/[\p{L}\p{N}]/u.test(value)) {
        throw new Error('请输入有效的城市名或邮编。');
      }
      const search = async name => simplifyPlaces(await fetchData(endpoint(GEOCODING_URL, {
        name, language: 'zh', count: 10, format: 'json'
      }), '城市搜索服务'));
      const hits = await search(value);
      if (hits.length) return hits;
      // Chinese city names are commonly typed with an administrative suffix.
      const short = value.replace(/(^[\p{Script=Han}]{2,})(?:市|县|区)(?=,|$)/u, '$1');
      return short !== value ? search(short) : [];
    }

    async function forecast(place, options = {}) {
      if (!place || !coordinate(place.latitude, 90) || !coordinate(place.longitude, 180)) {
        throw new Error('请选择有效的城市，再查天气。');
      }
      const period = outing(options);
      const data = await fetchData(endpoint(FORECAST_URL, {
        latitude: place.latitude.toFixed(3), longitude: place.longitude.toFixed(3),
        hourly: METRICS.join(','), temperature_unit: 'celsius', wind_speed_unit: 'kmh',
        timezone: 'auto', timeformat: 'unixtime', forecast_days: 3
      }), '天气服务');
      // Geocoded timezone is authoritative about the selected city's local date
      // when its longitude is rounded near a border. GPS lookups use API timezone.
      const cityZone = place.timezone;
      const ready = cityZone && cityZone !== 'auto' ? {...data, timezone: cityZone} : data;
      return summarize(ready, now(), period);
    }

    return Object.freeze({searchCity, forecast});
  }

  return Object.freeze({...createClient(), createClient});
});
