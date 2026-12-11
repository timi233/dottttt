'use strict'

const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { resolve } = require('node:path')
const vm = require('node:vm')
const { test } = require('node:test')

const ROOT = resolve(__dirname, '..')
const JS = readFileSync(resolve(ROOT, 'pages/tomorrow/index.js'), 'utf8')
const WXML = readFileSync(resolve(ROOT, 'pages/tomorrow/index.wxml'), 'utf8')
const WXSS = readFileSync(resolve(ROOT, 'pages/tomorrow/index.wxss'), 'utf8')
const manifest = JSON.parse(readFileSync(resolve(ROOT, 'app.json'), 'utf8'))
const city = {name:'济南', latitude:36.67, longitude:117}
const rows = [
  {id:'dish', kind:'food', city:'济南', mall:'万象城', district:'历下区', venue:'喜欢的餐厅', detail:'砂锅鱼', rating:'liked'},
  {id:'skip', kind:'food', city:'济南', mall:'万象城', district:'历下区', venue:'不想去的餐厅', detail:'面条', rating:'disliked'},
  {id:'walk', kind:'play', city:'济南', district:'历下区', venue:'喜欢的展览', detail:'看展', rating:'liked'},
]
const weather = {apparentMin:12,apparentMax:17,windMax:8,rainChanceMax:10,cityLabel:'济南',locationSource:'city',windowLabel:'17:00–23:00'}
const fixtureOutfit = {status:'ready',weatherUsed:true,items:[{id:'c',name:'外套',category:'外套',color:'米色'}],missing:[]}

const CITY_KEY = 'tomorrow-wardrobe:city:v1'
const APPROX_KEY = 'tomorrow-wardrobe:prefer-approximate:v1'
function scene({settingsCity, planResult, customForecast, readChoices = () => rows, store = new Map([[CITY_KEY, settingsCity]]), consent = false} = {}) {
  let page
  const calls = []
  const wx = {
    getStorageSync(key) { calls.push(['getStorage',key]); return store.get(key) },
    setStorageSync(key,value) { calls.push(['setStorage',key,value]); store.set(key,value) },
    removeStorageSync(key) { calls.push(['removeStorage',key]); store.delete(key) },
    getSetting({success}) { success({authSetting:{'scope.userFuzzyLocation':consent}}) },
    navigateTo({url}) { calls.push(['navigate',url]) },
    pageScrollTo({selector}) { calls.push(['scroll',selector]) },
    switchTab({url}) { calls.push(['tab',url]) },
  }
  const stubs = {
    '../../lib/wardrobe': {
      readGarments() { return fixtureOutfit.items },
      chooseOutfit(_, options) {
        calls.push(['outfit',options])
        return {...fixtureOutfit,weatherUsed:Boolean(options.weather)}
      },
    },
    '../../lib/weather': {
      loadTomorrow(_, options) {
        calls.push(['weather',options,'tomorrow'])
        return customForecast ? customForecast(options,'tomorrow') : Promise.resolve({status:'ready', weather})
      },
      loadToday(_, options) {
        calls.push(['weather',options,'today'])
        return customForecast ? customForecast(options,'today') : Promise.resolve({status:'ready', weather:{...weather,horizon:'today'}})
      },
    },
    '../../lib/choices': {createChoiceStore(api) { assert.equal(api,wx); return {list(){return readChoices()}} }},
    '../../lib/daily-plan': {prepareDailyPlan(options) {
      calls.push(['daily',options])
      const plan=typeof planResult === 'function' ? planResult(options) : planResult
      return {plan,withWeather(outfit,weather) {
        calls.push(['complete', {outfit,weather}])
        return plan.outfit && outfit.weatherUsed ? {...plan,outfit} : plan
      }}
    }},
  }
  vm.runInNewContext(JS, {Page(spec) { page=spec }, wx, require(name) { assert.ok(stubs[name],name);return stubs[name] }})
  const instance = {...page,data:JSON.parse(JSON.stringify(page.data)),setData(next, cb) { Object.assign(this.data, next); cb?.() }}
  instance.onLoad()
  return {page:instance,calls}
}

const event = kind => ({currentTarget:{dataset:{kind}}});
const input = value => ({detail:{value}});

test('planner is the primary home entry and category buttons have accessible names', () => {
  assert.ok(manifest.pages.includes('pages/choices/choices'))
  assert.equal(manifest.pages[0],'pages/tomorrow/index')
  assert.equal(manifest.tabBar.list[1].pagePath,'pages/closet/index')
  assert.equal(manifest.tabBar.list[0].text,'做决定')
  assert.equal(manifest.tabBar.selectedColor,'#24493C')
  assert.equal(manifest.window.backgroundColor,'#F6F4ED')
  assert.ok(WXML.indexOf('bindtap="decideDay"') < WXML.indexOf('只决定一件事'))
  for (const [kind,label] of [['food','吃什么'],['play','去哪玩']]) {
    assert.match(WXML,new RegExp('data-kind="'+kind+'"\\s+bindtap="openChoice"\\s+aria-label="'+label))
  }
  assert.match(WXML,/bindtap="showOutfit"\s+aria-label="穿什么/)
  assert.match(WXML,/data-day="today" bindtap="onDayHorizon"/)
  assert.match(WXML,/data-day="tomorrow" bindtap="onDayHorizon"/)
  assert.match(WXML,/bindtap="rerollDay"/)
  assert.match(WXML,/bindtap="openCityPicker"/)
  assert.match(WXSS,/\.day-shortcut\{[^}]*min-height:44px/)
  assert.match(WXSS,/\.day-action\{[^}]*min-height:44px/)
  assert.match(WXSS,/@media\(max-width:350px\)/)
})

test('category navigation is exact; clothes keeps the original outfit and closet flows', () => {
  const {page,calls}=scene()
  page.showOutfit()
  page.openChoice(event('food'))
  page.openChoice(event('play'))
  page.openChoice(event('../unsafe'))
  page.openChoice(null)
  page.openCloset()
  page.addGarment()
  assert.deepEqual(calls.filter(row=>['scroll','navigate','tab'].includes(row[0])),[
    ['scroll','#outfit-entry'],['navigate','/pages/choices/choices?kind=food'],
    ['navigate','/pages/choices/choices?kind=play'],['tab','/pages/closet/index'],
    ['navigate','/pages/garment/index?camera=1'],
  ])
})

test('no remembered location or viable choices: no weather request and no false plan', async () => {
  const {page,calls}=scene({planResult:{state:'empty',outfit:null,outing:null,food:null,location:{},clarification:'先收藏你喜欢的地点。'}})
  await page.decideDay()
  assert.equal(page.data.dayBusy,false)
  assert.equal(page.data.dayResult.items.length,0)
  assert.equal(page.data.dayResult.notice,'先收藏你喜欢的地点。')
  assert.equal(calls.some(row=>row[0]==='weather'),false)
  assert.equal(calls.some(row=>row[0]==='setStorage'),false)
  assert.deepEqual(calls.filter(row=>row[0]==='scroll'),[['scroll','#day-result']])
})

test('typed window starts weather and scopes local choices immediately; outfit arrives separately', async () => {
  const {page,calls}=scene({settingsCity:city,planResult: options => ({
    state:'ready', outfit:options.outfit, outing:rows[2], food:rows[0],
    location:{city:'济南',district:'历下区',mall:'万象城'},
    reasons:{outfit:'晚上体感已考虑',outing:'同区',food:'同商场'},
  })})
  page.onDayText(input('明晚在历下区，轻松一点'))
  await page.decideDay()
  const meteo=calls.find(row=>row[0]==='weather')[1]
  assert.equal(meteo.city,city)
  assert.equal(meteo.allowApproximateLocation,false)
  assert.equal(meteo.outing.startHour,17)
  assert.equal(meteo.outing.endHour,23)
  assert.ok(calls.findIndex(row=>row[0]==='weather') < calls.findIndex(row=>row[0]==='daily'))
  const submitted=calls.find(row=>row[0]==='daily')[1]
  assert.equal(submitted.context,'明晚在历下区，轻松一点')
  assert.equal(submitted.city,'济南')
  assert.equal(submitted.choices,rows)
  assert.equal(submitted.weather,null)
  assert.equal(calls.find(row=>row[0]==='complete')[1].weather.cityLabel,'济南')
  assert.equal(page.data.dayResult.items.length,3)
  assert.equal(page.data.dayResult.items[0].title,'外套')
  assert.equal(page.data.dayResult.items[1].title,'喜欢的餐厅')
  assert.equal(page.data.dayResult.items[1].detail,'砂锅鱼 · 同商场')
  assert.equal(page.data.dayResult.context,'济南 · 历下区 · 万象城')
})

test('partial result may show only exact stored venues; ignored stale complete result', async () => {
  let finish
  const first = scene({
    settingsCity:city, customForecast:()=>new Promise(resolve=>{finish=resolve}),
    planResult: () => ({state:'partial', food:rows[0], location:{city:'济南'}}),
  })
  first.page.onDayText(input('明晚去历下区'))
  const promise = first.page.decideDay()
  assert.equal(first.page.data.dayBusy,false)
  assert.equal(first.page.data.dayResult.items[0].title,rows[0].venue)
  first.page.onDayText(input('明天上午'))
  finish({status:'ready',weather})
  await promise
  assert.equal(first.page.data.dayBusy,false)
  assert.equal(first.page.data.dayResult,null)
  const second = scene({planResult:{
    state:'partial', outfit:null, outing:rows[2], food:null, location:{city:'济南',district:'历下区'},
    clarification:'没有同范围的餐厅收藏。',
  }})
  await second.page.decideDay()
  assert.equal(second.page.data.dayResult.items.length,1)
  assert.equal(second.page.data.dayResult.items[0].title,'喜欢的展览')
  assert.equal(second.page.data.dayResult.notice,'没有同范围的餐厅收藏。')
})

test('today switch clears tomorrow weather immediately and gives the planner only real today scope', async () => {
  let finish;
  const {page,calls}=scene({
    settingsCity:city,
    customForecast: (_, day) => day === 'today' && !finish
      ? new Promise(resolve=>{finish=resolve})
      : Promise.resolve({status:'ready',weather:day==='today'?{...weather,horizon:'today'}:weather}),
    planResult: options => ({
      state:'partial',outfit:options.outfit,location:{city:'济南'},food:null,outing:null,
      reasons:{food:'这个范围没有可推荐的地点。'},
    }),
  })
  await page.refreshWeather()
  assert.equal(page.data.weather.horizon,undefined)
  const inProgress = page.onDayHorizon({currentTarget:{dataset:{day:'today'}}})
  assert.equal(page.data.dayHorizon,'today')
  assert.equal(page.data.weather,null)
  finish({status:'ready',weather:{...weather,horizon:'today'}})
  await inProgress
  await page.decideDay()
  assert.deepEqual(calls.filter(row=>row[0]==='weather').map(row=>row[2]),['tomorrow','today','today'])
  assert.equal(calls.find(row=>row[0]==='daily')[1].horizon,'today')
  assert.equal(calls.find(row=>row[0]==='daily')[1].weather,null)
  assert.equal(calls.find(row=>row[0]==='complete')[1].weather.horizon,'today')
  assert.equal(page.data.dayResult.notice,'这个范围没有可推荐的地点。')
})

test('unsupported weekends and mixed days ask for a supported date without network or planner', async () => {
  const {page,calls}=scene({settingsCity:city, planResult:()=>assert.fail('no planner for unsupported date')})
  for (const dateText of ['下周三去玩', '周末在历下区', '今天吃饭明天看展', '后天晚上', '十二月十六号']) {
    page.onDayText(input(dateText))
    await page.decideDay()
    assert.equal(page.data.dayResult.title,'先定一下日期')
    assert.equal(page.data.dayResult.items.length,0)
    assert.match(page.data.dayResult.notice,/不会用明天的天气代替其他日期/)
  }
  assert.equal(calls.some(row=>row[0]==='weather'||row[0]==='daily'),false)
})

test('today wording selects today and an expired slot never uses tomorrow weather', async () => {
  const {page,calls}=scene({
    settingsCity:city,
    customForecast: (_,day) => {
      assert.equal(day,'today')
      return Promise.resolve({status:'window_past',weather:null})
    },
    planResult: ({outfit,weather,horizon}) => {
      assert.equal(horizon,'today')
      assert.equal(weather,null)
      assert.equal(outfit.weatherUsed,false)
      return {state:'partial',outfit:null,food:rows[0],location:{city:'济南'}}
    },
  })
  page.onDayText(input('今晚在历下区'))
  await page.decideDay()
  assert.equal(page.data.dayHorizon,'today')
  assert.equal(calls.find(row=>row[0]==='weather')[1].outing.endHour,23)
  assert.equal(page.data.dayResult.items[0].title,'喜欢的餐厅')
  assert.match(page.data.dayResult.notice,/没有后续天气点/)
})

test('reroll retains current scope and passes prior choice; sends trusted city, confirmed district and mall only', async () => {
  let selected
  const {page,calls}=scene({
    settingsCity:city,
    planResult: options => {
      assert.equal(options.previous && options.previous.food,selected && selected.food || null)
      assert.equal(options.city,'济南')
      selected = {state:'partial',location:{city:'济南',mall:'万象城',district:'历下区'},outing:rows[2],food:rows[0]}
      return selected
    },
  })
  const query = (kind, tail='') => '/pages/choices/choices?kind='+kind+'&city='+encodeURIComponent('济南')+tail
  page.openChoice(event('food'))
  assert.deepEqual(calls.at(-1),['navigate',query('food')])
  await page.decideDay()
  await page.rerollDay()
  page.openChoice(event('food'))
  assert.deepEqual(calls.at(-1),['navigate',query('food','&district='+encodeURIComponent('历下区')+'&mall='+encodeURIComponent('万象城'))])
  page.openChoice(event('play'))
  assert.deepEqual(calls.at(-1),['navigate',query('play','&district='+encodeURIComponent('历下区'))])
  assert.equal(calls.some(row=>row[0]==='setStorage'),false)
})

test('empty home direct city link reuses one city sheet rather than toggling it closed', () => {
  const {page,calls}=scene()
  page.openCityPicker()
  assert.equal(page.data.cityPanel,true)
  page.openCityPicker()
  assert.equal(page.data.cityPanel,true)
  assert.deepEqual(calls.filter(row=>row[0]==='scroll'),[['scroll','#city-panel'],['scroll','#city-panel']])
})

test('returning from a changed rating clears outdated combined card but keeps input and valid horizon', async () => {
  let live = rows;
  const {page}=scene({
    readChoices:()=>live,
    planResult:()=>({state:'partial',food:live[0],location:{city:'济南'}}),
  })
  page.onShow()
  page.onReady()
  page.onDayText(input('今天去历下区'))
  await page.decideDay()
  assert.equal(page.data.dayResult.items[0].title,'喜欢的餐厅')
  page.onShow()
  assert.equal(page.data.dayResult.items[0].title,'喜欢的餐厅')
  live = [{...rows[0],rating:'disliked'},...rows.slice(1)]
  page.onShow()
  assert.equal(page.data.dayResult,null)
  assert.equal(page.data.dayText,'今天去历下区')
  assert.equal(page.data.dayHorizon,'today')
})


const responseFor = options => ({status:'ready',weather:{...weather,
  cityLabel:options.city?.name || '附近',locationSource:options.city ? 'city' : 'approximate'}})

test('manual city → explicit approximate → restart → restore previous city without another search', async () => {
  const store = new Map([[CITY_KEY, city]])
  const first=scene({store,customForecast: responseFor})
  await first.page.refreshWeather()
  assert.equal(first.page.data.city.name,'济南')
  assert.equal(first.calls.filter(([kind,options])=>kind==='weather'&&options.allowApproximateLocation).length,0)
  await first.page.useLocation()
  assert.equal(first.page.data.city,null)
  assert.equal(first.page.data.weather.locationSource,'approximate')
  assert.equal(store.get(CITY_KEY),city)
  assert.equal(store.get(APPROX_KEY),true)
  const next=scene({store,consent:true,customForecast:responseFor})
  await next.page.refreshWeather()
  assert.equal(next.page.data.city,null)
  assert.equal(next.page.data.savedCity.name,'济南')
  await next.page.useSavedCity()
  assert.equal(next.page.data.city.name,'济南')
  assert.equal(next.page.data.weather.locationSource,'city')
  assert.equal(store.has(APPROX_KEY),false)
  assert.equal(next.calls.filter(([kind,options])=>kind==='weather'&&options.allowApproximateLocation).length,1)
})

test('declined location preserves a successful or failed city forecast and never changes preference', async () => {
  for(const manualOkay of [true,false]) {
    const store=new Map([[CITY_KEY,city]])
    const {page}=scene({store,customForecast:o=>o.city && manualOkay ? responseFor(o)
      : {status:o.city ? 'weather_unavailable' : 'location_unavailable'}})
    await page.refreshWeather()
    const previous=page.data.weather
    await page.useLocation()
    assert.equal(page.data.city.name,'济南')
    assert.equal(page.data.weather,previous)
    assert.equal(page.data.weatherStatus,manualOkay?'ready':'weather_unavailable')
    assert.match(page.data.locationNotice,/仍使用当前城市/)
    assert.equal(store.has(APPROX_KEY),false)
  }
})

test('late location result cannot overwrite a newer manual selection', async () => {
  const changsha={name:'长沙',latitude:28.2,longitude:112.9}
  const store=new Map([[CITY_KEY,city]])
  let delayed
  const {page}=scene({store,customForecast:o=>o.city?responseFor(o)
    : new Promise(resolve=>{delayed=()=>resolve(responseFor(o))})})
  await page.refreshWeather()
  const pending=page.useLocation()
  assert.equal(typeof delayed,'function')
  page.setData({cityResults:[{city:changsha}]})
  await page.chooseCity({currentTarget:{dataset:{index:0}}})
  delayed()
  await pending
  assert.equal(page.data.city.name,'长沙')
  assert.equal(page.data.weather.cityLabel,'长沙')
  assert.equal(store.has(APPROX_KEY),false)
  assert.equal(store.get(CITY_KEY).name,'长沙')
})
