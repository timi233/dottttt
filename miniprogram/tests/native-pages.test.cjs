const vm=require('node:vm'), assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path')
const project=path.resolve(__dirname,'../..')
const paths=['tomorrow','closet','garment'].flatMap(page =>
  ['js','json'].map(ext => 'miniprogram/pages/'+page+'/index.'+ext))
paths.push('miniprogram/lib/wardrobe.js','miniprogram/lib/weather.js')
const files=Object.fromEntries(paths.map(name => [name,fs.readFileSync(path.join(project,name),'utf8')]))

for(const [name,code] of Object.entries(files)){
  if(name.endsWith('.js'))new vm.Script(code,{filename:name});
  if(name.endsWith('.json'))JSON.parse(code);
}
const suite = async (src) => {
  const assert = src.assert
  const storage = new Map()
  let apiAllowed = false, fuzzyCalls = 0, refreshedHours = 0, cancelled = true, activePage = null
  let resolveColor
  let failPersist = false, navigation = null
  const wx = {
    getStorageSync(key){return storage.get(key)},setStorageSync(key,v){storage.set(key,structuredClone(v))},
    removeStorageSync(key){storage.delete(key)},stopPullDownRefresh(){},setNavigationBarTitle(){},showToast(){},
    pageScrollTo(where){navigation=where},navigateBack(){navigation='back'},switchTab(opts){navigation=opts.url},
    navigateTo(opts){navigation=opts.url},previewImage(opts){navigation=opts.current},
    getSetting(opts){opts.success({authSetting:{'scope.userFuzzyLocation':apiAllowed}})},
    getFuzzyLocation(opts){fuzzyCalls++;opts.success({latitude:36.6731,longitude:117.0263})},
    request(opts) {
      if(opts.url.includes('geocoding')){
        assert.equal(opts.data.name,'济南')
        return opts.success({statusCode:200,data:{results:[{name:'济南',admin1:'山东',country:'中国',
          latitude:36.65,longitude:117.03,timezone:'Asia/Shanghai',id:1}]}})
      }
      refreshedHours++
      const now = new Date()
      const sh = new Date(now.getTime() + 8*3600*1000)
      const base = Date.UTC(sh.getUTCFullYear(),sh.getUTCMonth(),sh.getUTCDate()) / 1000 - 28800
      const times = Array.from({length:48},(_,i)=> base+i*3600)
      const list = (base, div) => times.map((_,i)=>base+i%24/div)
      return opts.success({statusCode:200,data:{timezone:'Asia/Shanghai',hourly:{
        time:times,apparent_temperature:list(12,4),wind_speed_10m:list(12,4),
        wind_gusts_10m:list(16,4),precipitation_probability:list(20,4),precipitation:list(0,100),
      }}})
    },
    showModal(opts){opts.success({confirm:!cancelled})},
  }
  globalThis.wx = wx
  let provider = null
  globalThis.getApp=() => ({getWardrobeVisionProvider:()=>provider})
  const removed=[]
  const photo = {
    choosePhoto:async (_wx,opts)=>({path:'wxfile://tmp_' + opts.source}),
    analyzePhoto:async (_wx,path,opts)=>{
      assert.notEqual(opts.allowVision, true)
      if(path==='wxfile://tmp_camera') return new Promise(resolve=>{resolveColor=resolve})
      return {color:'红色',category:'外套'}
    },
    persistPhoto:async (_wx,path)=>{if(failPersist)throw Error('disk');return 'wxfile://usr_wardrobe_a' + path.slice(13)},
    removePhoto:async (_wx,path)=>{removed.push(path);return true},
  }
  function load(name) {
    const mod={exports:{}}
    if(name.endsWith('/photo.js'))return photo
    const require = request => load('miniprogram/lib/' + request.split('/').slice(-1)[0] + '.js')
    const code=new Function('module','exports','require',src.files[name])
    code(mod,mod.exports,require)
    return mod.exports
  }
  const make=(name,opts={})=>{
    activePage=null
    globalThis.Page=spec => {activePage=spec}
    load('miniprogram/pages/' + name + '/index.js')
    const page=activePage
    page.data=structuredClone(page.data)
    page.setData=(v,callback)=>{Object.assign(page.data,v); if (callback) callback()}
    page.onLoad?.(opts)
    return page
  }
  const event=(value,field)=>({detail:{value},currentTarget:{dataset:{field}}})
  const item=(value,index)=>({currentTarget:{dataset:{...index,...value}}})
  const wardrobe=load('miniprogram/lib/wardrobe.js')
  const tomorrow=make('tomorrow')
  tomorrow.onShow()
  tomorrow.onReady()
  await tomorrow.refreshWeather()
  assert.equal(tomorrow.data.weatherStatus,'needs_location')
  assert.equal(fuzzyCalls,0)
  await tomorrow.useLocation()
  assert.equal(fuzzyCalls,1)
  assert.equal(tomorrow.data.weatherStatus,'ready')
  assert.equal(storage.get('tomorrow-wardrobe:prefer-approximate:v1'),true)
  for(const [key,val] of storage) if(key!=='tomorrow-wardrobe:prefer-approximate:v1')assert(!JSON.stringify(val).includes('36.67'))
  const second=make('tomorrow')
  second.onShow()
  second.onReady()
  await second.refreshWeather()
  assert.equal(second.data.weatherStatus,'needs_location')
  assert.equal(fuzzyCalls,1)
  apiAllowed=true
  await second.refreshWeather()
  assert.equal(second.data.weatherStatus,'ready')
  assert.equal(fuzzyCalls,2)
  second.onCityText(event('济南'))
  await second.findCities()
  assert.equal(second.data.cityResults[0].name,'济南')
  await second.chooseCity(item({index:0}))
  assert.equal(second.data.city.name,'济南')
  assert.equal(second.data.weather.locationSource,'city')
  second.onPlan(event('下午见客户'))
  await second.applyPlan()
  assert.equal(second.data.weather.sampleCount,5)
  assert.match(second.data.weather.windowLabel,/13:00.*18:00/)
  assert(refreshedHours >= 3)
  second.showPlanner()
  assert.equal(navigation.selector,'#plan-entry')
  const shirt=wardrobe.saveGarment(wx,{name:'针织衫',category:'上衣',warmth:'适中',color:'灰色'})
  const trousers=wardrobe.saveGarment(wx,{name:'长裤',category:'下装',warmth:'适中',color:'黑色'})
  const shoesA=wardrobe.saveGarment(wx,{name:'鞋 A',category:'鞋履',warmth:'适中',color:'黑色'})
  const shoesB=wardrobe.saveGarment(wx,{name:'鞋 B',category:'鞋履',warmth:'适中',color:'米色'})
  wardrobe.saveGarment(wx,{name:'外套',category:'外套',warmth:'适中',color:'棕色'})
  second.onShow()
  assert.equal(second.data.outfit.status,'ready')
  assert(second.data.outfit.items.some(x=>x.id===shirt.id))
  assert(second.data.outfit.items.some(x=>x.id===trousers.id))
  const original=second.data.outfit.items.map(x=>x.id)
  const shoe=second.data.outfit.items.find(x=>x.category==='鞋履')
  second.swapItem(item({id:shoe.id}))
  const newIds=second.data.outfit.items.map(x=>x.id)
  assert.deepEqual(newIds,original.map(id=>id===shoe.id ? (shoe.id===shoesA.id?shoesB.id:shoesA.id) : id))
  second.undoSwap()
  assert.deepEqual(second.data.outfit.items.map(x=>x.id),original)
  const closet=make('closet')
  closet.onShow()
  assert.equal(closet.data.total,5)
  closet.onFilter(item({group:'鞋履'}))
  assert.equal(closet.data.garments.length,2)
  closet.onSearch(event('B'))
  assert.equal(closet.data.garments[0].id,shoesB.id)
  closet.edit(item({id:shoesB.id}))
  assert.match(navigation,/garment\/index\?id=/)
  const newGarment=make('garment')
  const picker=newGarment.camera()
  await Promise.resolve()
  assert.equal(newGarment.data.photo,'wxfile://tmp_camera')
  assert.equal(newGarment.data.draft.category,'未分类')
  newGarment.textField(event('我改的名字','name'))
  resolveColor({name:'模型候选',color:'藏蓝'})
  await picker
  assert.equal(newGarment.data.draft.name,'我改的名字')
  assert.equal(newGarment.data.draft.color,'藏蓝')
  assert.equal(newGarment.data.colors[newGarment.data.colorIndex],'藏蓝')
  assert.match(newGarment.data.autofilled,/颜色/)
  newGarment.preview()
  assert.equal(navigation,'wxfile://tmp_camera')
  failPersist=true
  await newGarment.save()
  assert.match(newGarment.data.error,/保存失败/)
  assert.equal(newGarment.data.photo,'wxfile://tmp_camera')
  failPersist=false
  await newGarment.save()
  const saved=wardrobe.readGarments(wx).find(x=>x.name==='我改的名字')
  assert.match(saved.photo,/^wxfile:\/\/usr_wardrobe_/)
  assert.equal(newGarment.data.draft.category,'未分类')
  assert.equal(navigation,'back')
  const editing=make('garment',{id:saved.id})
  assert.equal(saved.color,'藏蓝')
  assert.equal(editing.data.draft.color,'藏蓝')
  await editing.remove()
  assert(wardrobe.readGarments(wx).some(item=>item.id===saved.id))
  cancelled=false
  await editing.remove()
  assert(!wardrobe.readGarments(wx).some(item=>item.id===saved.id))
  assert(removed.includes(saved.photo))
  return 'mocked Wx controllers: 3 pages, weather/permission/window, single-swap/undo, closet search and photo edit/failure/delete passed'
}
vm.runInNewContext('(' + suite.toString() + ')(src)',{src:{files,assert},structuredClone,Date,Number,console,URL,setTimeout}).then(console.log).catch(error=>{console.error(error);process.exitCode=1});