const wardrobe = require('../../lib/wardrobe')
const forecast = require('../../lib/weather')

const CITY_KEY = 'tomorrow-wardrobe:city:v1'
const APPROX_KEY = 'tomorrow-wardrobe:prefer-approximate:v1'
const PLACEHOLDER_PLAN = ['日常通勤', '见客户', '晚上约会', '周末出门']
const MOODS = ['舒服一点', '利落一点', '温柔一点']
const PALETTE = {
  '黑色': '#30302f', '白色': '#f0ece4', '灰色': '#a5a29d', '米色': '#dac6a9',
  '棕色': '#875c48', '红色': '#ab4f57', '粉色': '#d497ac', '橙色': '#c77f51',
  '黄色': '#d5b861', '绿色': '#75845c', '蓝色': '#728cac', '紫色': '#9b84a2',
}

function weatherView(weather) {
  if (!weather) return null
  const perceptible = Number.isFinite(weather.apparentMin) && Number.isFinite(weather.apparentMax)
  const min = Math.round(weather.apparentMin), max = Math.round(weather.apparentMax)
  const wind = Number.isFinite(weather.windMax) ? Math.round(weather.windMax) + ' km/h' : '暂无'
  const rain = Number.isFinite(weather.rainChanceMax) ? Math.round(weather.rainChanceMax) + '%' : '暂无'
  return {
    ...weather,
    feels: perceptible ? (min === max ? min + '°' : min + '° ~ ' + max + '°') : '暂无',
    wind, rain,
  }
}

function inventoryCard(item) {
  return { ...item, swatch: PALETTE[item.color] || '#d9cab6' }
}

function readyLocStatus(status) {
  return ['ready', 'needs_location', 'location_unavailable', 'weather_unavailable'].indexOf(status) >= 0
}

function outingFromPlan(plan) {
  const text = typeof plan === 'string' ? plan.trim() : ''
  const periods = [
    { pattern: /早上|清早|早晨|上午|明早/, startHour: 7, endHour: 12 },
    { pattern: /中午|午饭|午餐/, startHour: 11, endHour: 14 },
    { pattern: /下午|午后/, startHour: 13, endHour: 18 },
    { pattern: /傍晚|晚上|明晚|晚饭|晚餐|夜里|夜间/, startHour: 17, endHour: 23 },
  ].filter(period => period.pattern.test(text))
  if (periods.length > 1) return undefined
  const explicitClock = text.match(/(?:^|[^\d])([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)/g)
  if (explicitClock && explicitClock.length === 1) {
    const match = explicitClock[0].match(/(\d{1,2})[:：]/)
    if (match) {
      const h = Number(match[1])
      return { startHour: Math.max(0, h - 1), endHour: Math.min(24, h + 4) }
    }
  }
  if (!periods.length) return undefined
  const { startHour, endHour } = periods[0]
  return { startHour, endHour }
}

function alreadyAllowedApproximateLocation() {
  return new Promise(resolve => {
    if (typeof wx.getSetting !== 'function') { resolve(false); return }
    try {
      wx.getSetting({
        success: settings => resolve(Boolean(settings && settings.authSetting &&
          settings.authSetting['scope.userFuzzyLocation'] === true)),
        fail: () => resolve(false),
      })
    } catch (_) { resolve(false) }
  })
}

function sameIds(items, expected) {
  return items.length === expected.length && expected.every(item => items.some(next => next.id === item.id))
}

Page({
  data: {
    garmentsCount: 0, wardrobeError: false, city: null, weather: null, weatherStatus: 'idle',
    cityPanel: false, cityQuery: '', citySearching: false, cityResults: [], cityNotice: '',
    plan: '', mood: '', plans: PLACEHOLDER_PLAN, moods: MOODS,
    outfit: { status: 'needs_weather', items: [], missing: [], missingText: '', reason: '' },
    swapMessage: '', canUndo: false,
  },
  onLoad() {
    this._weatherRequest = 0
    this._cityRequest = 0
    this._garments = []
    this._preferApproximate = false
    this._beforeSwap = null
    this._weatherFetchedAt = 0
    try {
      const city = wx.getStorageSync(CITY_KEY)
      if (city && typeof city === 'object' && city.name) this.setData({ city })
      this._preferApproximate = wx.getStorageSync(APPROX_KEY) === true
    } catch (_) {}
  },
  onShow() {
    if (typeof this._weatherRequest !== 'number') return
    const previousInventory = JSON.stringify(this._garments || [])
    try {
      this._garments = wardrobe.readGarments(wx)
      this.setData({ garmentsCount: this._garments.length, wardrobeError: false })
    } catch (_) {
      this._garments = []
      this.setData({ garmentsCount: 0, wardrobeError: true })
    }
    const nextInventory = JSON.stringify(this._garments || [])
    if (!this._shown || previousInventory !== nextInventory) this.recommend()
    this._shown = true
    if (!this._weatherFetchedAt || Date.now() - this._weatherFetchedAt >= 20 * 60 * 1000) {
      if (this.data.weatherStatus !== 'loading') this.refreshWeather()
    }
  },
  onUnload() { this._weatherRequest++; this._cityRequest++ },
  onPullDownRefresh() {
    return this.refreshWeather().finally(() => wx.stopPullDownRefresh())
  },
  outfitOptions() { return { weather: this.data.weather, plan: this.data.plan, mood: this.data.mood } },
  recommend() {
    this._beforeSwap = null
    if (this.data.wardrobeError) return
    const outfit = wardrobe.chooseOutfit(this._garments || [], this.outfitOptions())
    this.setData({ outfit: { ...outfit, items: outfit.items.map(inventoryCard), missingText: (outfit.missing || []).join('、') }, swapMessage: '', canUndo: false })
  },
  async refreshWeather({ allowApproximateLocation = false } = {}) {
    const request = ++this._weatherRequest
    const city = allowApproximateLocation ? null : this.data.city
    const canAttemptFuzzy = allowApproximateLocation || (!city && this._preferApproximate)
    if (!city && !canAttemptFuzzy) {
      this.setData({ weatherStatus: 'needs_location', weather: null })
      this.recommend()
      return
    }
    this.setData({ weatherStatus: 'loading', weather: null })
    this.recommend()
    const useFuzzy = allowApproximateLocation || (!city && await alreadyAllowedApproximateLocation())
    if (request !== this._weatherRequest) return
    if (!city && !useFuzzy) {
      this.setData({ weatherStatus: 'needs_location', weather: null })
      this.recommend()
      return
    }
    let result
    try {
      result = await forecast.loadTomorrow(wx, {
        city, outing: outingFromPlan(this.data.plan), allowApproximateLocation: Boolean(useFuzzy),
      })
    } catch (_) { result = { status: 'weather_unavailable' } }
    if (request !== this._weatherRequest) return
    if (!result || !readyLocStatus(result.status)) result = { status: 'weather_unavailable' }
    if (result.status === 'ready' && result.weather) {
      this._weatherFetchedAt = Date.now()
      if (allowApproximateLocation) {
        // Save only the preference, not location coordinates.
        this._preferApproximate = true
        try {
          wx.setStorageSync(APPROX_KEY, true)
          wx.removeStorageSync(CITY_KEY)
        } catch (_) {}
      }
      this.setData({
        city: allowApproximateLocation ? null : city,
        weather: weatherView(result.weather), weatherStatus: 'ready', cityPanel: false, cityNotice: '',
      })
    } else {
      this.setData({
        weather: null, weatherStatus: result.status === 'ready' ? 'weather_unavailable' : result.status,
        cityNotice: allowApproximateLocation ? '没有获得天气，可改用常用城市。' : '',
      })
    }
    this.recommend()
  },
  useLocation() {
    if (this.data.weatherStatus === 'loading') return
    return this.refreshWeather({ allowApproximateLocation: true })
  },
  refreshTap() { return this.refreshWeather() },
  toggleCity() {
    const open = !this.data.cityPanel
    if (!open) this._cityRequest++
    this.setData({ cityPanel: open, cityNotice: '', citySearching: false }, () => {
      if (open && typeof wx.pageScrollTo === 'function') wx.pageScrollTo({ selector: '#city-panel', duration: 200 })
    })
  },
  onCityText(e) {
    this._cityRequest++
    this.setData({ cityQuery: e.detail.value, cityResults: [], cityNotice: '', citySearching: false })
  },
  async findCities() {
    const query = this.data.cityQuery.trim()
    if (query.length < 2) {
      this.setData({ cityNotice: '输入至少两个字，比如「济南」。' })
      return
    }
    const request = ++this._cityRequest
    this.setData({ citySearching: true, cityNotice: '', cityResults: [] })
    try {
      const result = await forecast.searchCities(wx, query)
      if (request !== this._cityRequest) return
      const list = Array.isArray(result) ? result : (result && Array.isArray(result.cities) ? result.cities : [])
      const cityResults = list.slice(0, 8).map((city, index) => ({
        city, key: String(city.id || index), name: city.name || city.label || query,
        region: city.admin1 || city.region || city.country || '',
      }))
      this.setData({ cityResults, cityNotice: cityResults.length ? '' : '没有找到城市，试试完整市名。' })
    } catch (_) {
      if (request === this._cityRequest) this.setData({ cityNotice: '城市搜索暂时不可用，请稍后重试。' })
    } finally {
      if (request === this._cityRequest) this.setData({ citySearching: false })
    }
  },
  chooseCity(e) {
    const candidate = this.data.cityResults[Number(e.currentTarget.dataset.index)]
    if (!candidate) return
    this._preferApproximate = false
    let saved = true
    try {
      wx.setStorageSync(CITY_KEY, candidate.city)
      wx.removeStorageSync(APPROX_KEY)
    } catch (_) { saved = false }
    this.setData({ city: candidate.city, cityPanel: false, cityResults: [], cityNotice: '' })
    if (!saved) wx.showToast({ title: '本次已切换，城市未保存', icon: 'none' })
    return this.refreshWeather()
  },
  showPlanner() { wx.pageScrollTo({ selector: '#plan-entry', duration: 220 }) },
  onPlan(e) { this.setData({ plan: e.detail.value }) },
  onPlanChip(e) {
    this.setData({ plan: e.currentTarget.dataset.value || '' })
    return this.applyPlan()
  },
  onMood(e) {
    const value = e.currentTarget.dataset.value
    if (!value) return
    this.setData({ mood: this.data.mood === value ? '' : value })
    this.recommend()
  },
  applyPlan() {
    this.recommend()
    if (this.data.city || this._preferApproximate) return this.refreshWeather()
  },
  swapItem(e) {
    const id = e.currentTarget.dataset.id
    const outfit = this.data.outfit
    if (!outfit || outfit.status !== 'ready') return
    const original = outfit.items.find(item => item.id === id)
    if (!original) return
    const fixed = outfit.items.filter(item => item.id !== id)
    const fixedIds = new Set(fixed.map(item => item.id))
    const locks = {}
    fixed.forEach(item => { locks[item.category] = item.id })
    const next = wardrobe.chooseOutfit(this._garments, {
      ...this.outfitOptions(), locks, swapCategory: original.category, exclude: [id],
    })
    const replacement = next.items.find(item => !fixedIds.has(item.id))
    if (next.status !== 'ready' || !replacement || replacement.category !== original.category ||
        !sameIds(next.items.filter(item => item.id !== replacement.id), fixed)) {
      this.setData({ swapMessage: '没有合适的同类替换，其他单品没动。' })
      return
    }
    this._beforeSwap = outfit
    this.setData({
      outfit: { ...next, missingText: (next.missing || []).join('、'), items: outfit.items.map(item => item.id === id ? inventoryCard(replacement) : item) },
      swapMessage: '只换了「' + original.name + '」，其他单品没动。', canUndo: true,
    })
  },
  undoSwap() {
    if (!this._beforeSwap) return
    this.setData({ outfit: this._beforeSwap, swapMessage: '已换回原来的搭配。', canUndo: false })
    this._beforeSwap = null
  },
  addGarment() { wx.navigateTo({ url: '/pages/garment/index?camera=1' }) },
  openCloset() { wx.switchTab({ url: '/pages/closet/index' }) },
  openGarment(e) {
    const id = e.currentTarget.dataset.id
    if (id) wx.navigateTo({ url: '/pages/garment/index?id=' + encodeURIComponent(id) })
  },
})
