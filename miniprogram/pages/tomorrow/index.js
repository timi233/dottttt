const wardrobe = require('../../lib/wardrobe')
const forecast = require('../../lib/weather')
const choices = require('../../lib/choices')
const { createDailyPlan } = require('../../lib/daily-plan')

const CITY_KEY = 'tomorrow-wardrobe:city:v1'
const APPROX_KEY = 'tomorrow-wardrobe:prefer-approximate:v1'
const PLACEHOLDER_PLAN = ['日常通勤', '见客户', '晚上约会', '逛街散步']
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
  return ['ready', 'needs_location', 'location_unavailable', 'weather_unavailable', 'window_past'].indexOf(status) >= 0
}

function requestedHorizon(text) {
  if (typeof text !== 'string') return ''
  // Chronological wording is a scope boundary, not a request for guessed weather.
  if (/(?:昨天|昨晚|前天|后天|周末|下周|下星期|下礼拜|本周|这周|下月|下个月|下旬|星期[一二三四五六日天1-7]|周[一二三四五六日天1-7]|礼拜[一二三四五六日天1-7]|[0-9一二三四五六七八九十两]+天(?:后|以后|之后)|[0-9]{1,2}月[0-9]{1,2}[日号]?|[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}[号日](?![线门楼口店站车厅栋铺])|[一二三四五六七八九十]{1,3}月[一二三四五六七八九十]{1,3}[号日]?|(?:初[一二三四五六七八九十]|十[一二三四五六七八九]?|二十[一二三四五六七八九]?|三十一?)[号日](?![线门楼口店站车厅栋铺]))/.test(text)) return 'unsupported'
  const today = /今天|今日|今晚|今早|今晨|今午|今儿/.test(text)
  const tomorrow = /明天|明日|明晚|明早|明晨|明午|明儿/.test(text)
  if (today && tomorrow) return 'unsupported'
  return today ? 'today' : tomorrow ? 'tomorrow' : ''
}

function horizonNotice(horizon) {
  return horizon === 'unsupported'
    ? '现在可以安排今天或明天。请选择这两天中的一天，不会用明天的天气代替其他日期。'
    : '这句话的日期和已选日期不一样。请切换日期，或改一下这句话。'
}

function outingFromPlan(plan) {
  const text = typeof plan === 'string' ? plan.trim() : ''
  const periods = [
    { pattern: /早上|清早|早晨|上午|明早|今早|今晨|明晨/, startHour: 7, endHour: 12 },
    { pattern: /中午|午饭|午餐|今午|明午/, startHour: 11, endHour: 14 },
    { pattern: /下午|午后/, startHour: 13, endHour: 18 },
    { pattern: /傍晚|晚上|明晚|今晚|晚饭|晚餐|夜里|夜间/, startHour: 17, endHour: 23 },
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

function dayLabel(value) {
  return typeof value === 'string' ? value.trim().slice(0, 120) : ''
}

function dayLocation(location) {
  const parts = []
  const value = location || {}
  for (const raw of [value.city, value.district, value.mall]) {
    const part = dayLabel(raw)
    if (part && parts.indexOf(part) < 0) parts.push(part)
  }
  return parts.join(' · ')
}

function dayView(plan, horizon) {
  if (!plan || typeof plan !== 'object') return null
  const state = plan.state
  const reasons = plan.reasons || {}
  const scope = dayLocation(plan.location)
  const visible = []
  if (plan.outfit && plan.outfit.status === 'ready' && plan.outfit.weatherUsed === true) {
    const names = (Array.isArray(plan.outfit.items) ? plan.outfit.items : []).slice(0, 3)
      .map(item => dayLabel(item && item.name)).filter(Boolean)
      .map(name => name.length > 22 ? name.slice(0, 22) + '…' : name)
    visible.push({ key: 'clothes', label: '穿什么', title: names.join(' · ') || '已搭好一套', detail: dayLabel(reasons.outfit) })
  }
  for (const [field, key, label] of [['food', 'food', '吃什么'], ['outing', 'play', '去哪玩']]) {
    const record = plan[field]
    const title = record && dayLabel(record.venue)
    if (title) {
      // Choice detail is already validated to the storage limit by the planner.
      const storedDetail = typeof record.detail === 'string' ? record.detail : ''
      const detail = [storedDetail, dayLabel(reasons[field]) || dayLocation(record)].filter(Boolean).join(' · ')
      visible.push({ key, label, title, detail })
    }
  }
  let title = '先攒几个喜欢的选项'
  if (visible.length) title = state === 'ready' ? (horizon === 'today' ? '今天就这样安排' : '明天就这样安排') : '这几项可以先定下来'
  else if (state === 'needs_scope') title = '先定一个地点'
  const missingReason = !plan.outfit && dayLabel(reasons.outfit)
    || !plan.food && dayLabel(reasons.food) || !plan.outing && dayLabel(reasons.outing)
  const notice = dayLabel(plan.clarification) || missingReason || (!visible.length
    ? '从衣橱和喜欢的地点里选。不认识的地方不会替你乱猜。' : '')
  return { title, context: scope, items: visible, notice }
}

Page({
  data: {
    garmentsCount: 0, wardrobeError: false, city: null, weather: null, weatherStatus: 'idle',
    cityPanel: false, cityQuery: '', citySearching: false, cityResults: [], cityNotice: '',
    plan: '', mood: '', plans: PLACEHOLDER_PLAN, moods: MOODS,
    dayText: '', dayResult: null, dayBusy: false, dayHorizon: 'tomorrow', dayScopeNotice: '',
    outfit: { status: 'needs_weather', items: [], missing: [], missingText: '', reason: '' },
    swapMessage: '', canUndo: false,
  },
  onLoad() {
    this._weatherRequest = 0
    this._cityRequest = 0
    this._dayRequest = 0
    this._manualDay = false
    this._dayChoicesKey = ''
    this._previousDayPlan = null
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
    const inventoryChanged = previousInventory !== nextInventory
    if (!this._shown || inventoryChanged) this.recommend()
    if (this._shown && this.data.dayResult && this.data.dayResult.items.length) {
      let choicesChanged = false
      try { choicesChanged = JSON.stringify(choices.createChoiceStore(wx).list()) !== this._dayChoicesKey }
      catch (_) { choicesChanged = true }
      if (inventoryChanged || choicesChanged) {
        this._dayRequest++
        this.setData({ dayBusy: false, dayResult: null })
      }
    }
    this._shown = true
    if (!this._weatherFetchedAt || Date.now() - this._weatherFetchedAt >= 20 * 60 * 1000) {
      if (this.data.weatherStatus !== 'loading') this.refreshWeather()
    }
  },
  onUnload() { this._weatherRequest++; this._cityRequest++; this._dayRequest++ },
  onPullDownRefresh() {
    return this.refreshWeather().finally(() => wx.stopPullDownRefresh())
  },
  outfitOptions() {
    const day = requestedHorizon(this.data.plan)
    const plan = day && day !== this.data.dayHorizon ? '' : this.data.plan
    return { weather: this.data.weather, plan, mood: this.data.mood }
  },
  recommend() {
    this._beforeSwap = null
    if (this.data.wardrobeError) return
    const outfit = wardrobe.chooseOutfit(this._garments || [], this.outfitOptions())
    this.setData({ outfit: { ...outfit, items: outfit.items.map(inventoryCard), missingText: (outfit.missing || []).join('、') }, swapMessage: '', canUndo: false })
  },
  async refreshWeather({ allowApproximateLocation = false } = {}) {
    const request = ++this._weatherRequest
    const horizon = this.data.dayHorizon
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
      const fetchDay = horizon === 'today' ? forecast.loadToday : forecast.loadTomorrow
      result = await fetchDay(wx, {
        city, outing: outingFromPlan(this.outfitOptions().plan), allowApproximateLocation: Boolean(useFuzzy),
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
    this._dayRequest++
    this._previousDayPlan = null
    this.setData({ dayBusy: false, dayResult: null })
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
    this._dayRequest++
    this._previousDayPlan = null
    let saved = true
    try {
      wx.setStorageSync(CITY_KEY, candidate.city)
      wx.removeStorageSync(APPROX_KEY)
    } catch (_) { saved = false }
    this.setData({ city: candidate.city, cityPanel: false, cityResults: [], cityNotice: '', dayBusy: false, dayResult: null })
    if (!saved) wx.showToast({ title: '本次已切换，城市未保存', icon: 'none' })
    return this.refreshWeather()
  },

  onDayHorizon(e) {
    const next = e && e.currentTarget && e.currentTarget.dataset && e.currentTarget.dataset.day
    if ((next !== 'today' && next !== 'tomorrow') || next === this.data.dayHorizon) return
    this._manualDay = true
    this._dayRequest++
    this._weatherRequest++
    this._previousDayPlan = null
    this._weatherFetchedAt = 0
    // A different day must not keep displaying the former date's temperature or result.
    this.setData({ dayHorizon: next, dayResult: null, dayBusy: false, dayScopeNotice: '', weather: null, weatherStatus: 'idle' })
    return this.refreshWeather()
  },
  onDayText(e) {
    const text = e && e.detail && typeof e.detail.value === 'string' ? e.detail.value.slice(0, 100) : ''
    this._manualDay = false
    this._dayRequest++
    this.setData({ dayText: text, dayResult: null, dayBusy: false, dayScopeNotice: '' })
  },
  async decideDay() {
    if (this.data.dayBusy) return
    const request = ++this._dayRequest
    const text = this.data.dayText.trim()
    const mentionedDay = requestedHorizon(text)
    if (mentionedDay === 'unsupported' || (this._manualDay && mentionedDay && mentionedDay !== this.data.dayHorizon)) {
      this.setData({ dayResult: { title: '先定一下日期', context: '', items: [], notice: horizonNotice(mentionedDay) }, dayBusy: false })
      return
    }
    const previousDay = this.data.dayHorizon
    const horizon = mentionedDay || previousDay
    const dayChanged = horizon !== previousDay
    if (dayChanged) {
      this._previousDayPlan = null
      this._weatherRequest++
      this._weatherFetchedAt = 0
      this.setData({ dayHorizon: horizon, weather: null, weatherStatus: 'idle' })
    }
    this.setData({ dayBusy: true, dayResult: null, dayScopeNotice: '' })
    let view
    try {
      const changedPlan = Boolean(text && text !== this.data.plan)
      if (changedPlan) this.setData({ plan: text })
      const nextWeather = changedPlan || dayChanged || !this.data.weather || horizon === 'today'
      if (nextWeather && (this.data.city || this._preferApproximate)) await this.refreshWeather()
      else if (changedPlan || dayChanged) this.recommend()
      if (request !== this._dayRequest) return
      const choiceList = choices.createChoiceStore(wx).list()
      const plan = createDailyPlan({
        context: text, city: this.data.city && this.data.city.name || '',
        outfit: this.data.outfit, weather: this.data.weather, choices: choiceList,
        previous: this._previousDayPlan, horizon,
      })
      view = dayView(plan, horizon)
      if (view && this.data.weatherStatus === 'window_past' && !plan.outfit && !dayLabel(plan.clarification)) {
        view.notice = '今天这个时段已没有后续天气点，未用来搭配。'
      }
      if (view && view.items.length) {
        this._previousDayPlan = plan
        this._dayChoicesKey = JSON.stringify(choiceList)
      }
    } catch (_) {
      view = { title: '暂时没能排好', context: '', items: [], notice: '你的衣橱和收藏都没改动，可以再试一次。' }
    }
    if (request !== this._dayRequest) return
    this.setData({ dayBusy: false, dayResult: view }, () => {
      if (request === this._dayRequest && view && typeof wx.pageScrollTo === 'function') {
        wx.pageScrollTo({ selector: '#day-result', duration: 220 })
      }
    })
  },
  rerollDay() { return this.decideDay() },
  openCityPicker() {
    if (!this.data.cityPanel) return this.toggleCity()
    if (typeof wx.pageScrollTo === 'function') wx.pageScrollTo({ selector: '#city-panel', duration: 200 })
  },
  showOutfit() {
    if (typeof wx.pageScrollTo === 'function') wx.pageScrollTo({ selector: '#outfit-entry', duration: 220 })
  },
  openChoice(e) {
    const kind = e && e.currentTarget && e.currentTarget.dataset && e.currentTarget.dataset.kind
    const route = kind === 'food' ? '/pages/choices/choices?kind=food'
      : kind === 'play' ? '/pages/choices/choices?kind=play' : ''
    if (!route) return
    const confirmed = this.data.dayResult && this.data.dayResult.items.length
      ? this._previousDayPlan && this._previousDayPlan.location : null
    const trustedCity = dayLabel(this.data.city && this.data.city.name) || dayLabel(confirmed && confirmed.city)
    const args = trustedCity ? ['city=' + encodeURIComponent(trustedCity)] : []
    if (trustedCity && confirmed && dayLabel(confirmed.city) === trustedCity) {
      const district = dayLabel(confirmed.district)
      const mall = dayLabel(confirmed.mall)
      if (district) args.push('district=' + encodeURIComponent(district))
      if (mall && kind === 'food') args.push('mall=' + encodeURIComponent(mall))
    }
    wx.navigateTo({ url: route + (args.length ? '&' + args.join('&') : '') })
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
    const explicit = requestedHorizon(this.data.plan)
    if (explicit && explicit !== this.data.dayHorizon) {
      this.setData({ dayScopeNotice: horizonNotice(explicit) })
      return
    }
    this.setData({ dayScopeNotice: '' })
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
