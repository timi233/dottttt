/* Run on the JS output of miniprogram-compiler wcc (offline). */
const assert=require('node:assert/strict')
const fs=require('node:fs')
const vm=require('node:vm')
const path=require('node:path')
const file=process.argv[2]
if(!file) throw Error('Pass the compiled WXML JavaScript file')
const ctx=vm.createContext({window:{},console})
vm.runInContext(fs.readFileSync(file,'utf8'),ctx)
function page(name) {
  let def
  global.Page=x=>{def=x}
  const slug=name==='choices'?'choices':'index'
  require(path.join(__dirname,'../pages',name,slug+'.js'))
  const render=ctx.$gwx('pages/'+name+'/'+slug+'.wxml')
  assert.equal(typeof render,'function')
  return {def,render}
}
const flatten=n=>[n,...(n&&n.children||[]).flatMap(flatten)]
const str=n=>flatten(n).filter(x=>typeof x==='string').join(' ')
const matchClass=(n,name)=>typeof n==='object'&&n!==null&&String(n.attr&&n.attr.class||'').split(/\s+/).includes(name)
function assertHandlers(tree,def) {
  const handlers=flatten(tree).flatMap(n=>!n||typeof n!=='object'?[]:Object.entries(n.attr||{})
    .filter(([key])=>/^(bind|catch)/.test(key)).map(row=>row[1]))
  assert.ok(handlers.length>0)
  for(const handler of handlers) assert.equal(typeof def[handler],'function','binding '+handler)
}
const garment={id:'test-1',name:'测试蓝色上衣',photo:'wxfile://usr/mr-closet-test-1.jpeg',color:'蓝色',category:'上衣'}
{
  const {def,render}=page('tomorrow')
  const empty=render(def.data)
  assert.match(str(empty),/帮我决定/)
  assert.equal(flatten(empty).filter(n=>matchClass(n,'day-action')).length,1)
  assert.equal(flatten(empty).some(n=>['outfit','planner','weather'].some(name=>matchClass(n,name))),false)
  const common={...def.data,garmentsCount:1,outfit:{status:'ready',items:[garment],missing:[],reason:'预报合适',warnings:['需要雨具']},weather:{feels:'9° ~ 14°',windowLabel:'明晚',wind:'22 km/h',rain:'80%',stale:true}}
  const outfit=render({...common,panelView:'outfit'})
  const weather=render({...common,panelView:'weather'})
  const planner=render({...common,panelView:'planner'})
  const dish={key:'food',label:'吃什么',title:'测试餐厅',fact:'长菜名',basis:'之前喜欢'}
  const ready=render({...common,dayResult:{items:[dish]}})
  const proof=render({...common,dayResult:{items:[dish]},dayProofOpen:true})
  const waiting=render({...common,dayResult:{items:[],title:'先看看出门天气',weatherPending:true,nextAction:''}})
  assert.match(str(outfit),/测试蓝色上衣.*需要雨具/s)
  assert.ok(flatten(outfit).some(n=>n&&n.attr&&n.attr.bindtap==='swapItem'))
  assert.match(str(weather),/缓存预报/)
  const city={name:'济南'}
  const manual=render({...common,panelView:'weather',city,savedCity:city,weatherStatus:'ready'})
  const failed=render({...common,panelView:'weather',city,savedCity:city,weather:null,weatherStatus:'weather_unavailable'})
  const fuzzy=render({...common,panelView:'weather',city:null,savedCity:city,weatherStatus:'ready'})
  for(const state of [manual,failed]) {
    assert.ok(flatten(state).some(n=>n?.attr?.bindtap==='useLocation'))
    assert.doesNotMatch(str(state),/用上次选的城市/)
    assertHandlers(state,def)
  }
  assert.ok(flatten(fuzzy).some(n=>n?.attr?.bindtap==='useSavedCity'))
  assert.match(str(fuzzy),/大致位置.*用上次选的城市：济南/s)
  assertHandlers(fuzzy,def)
  assert.match(str(planner),/穿搭偏好/)
  assert.match(str(ready),/测试餐厅.*长菜名.*换个安排/s)
  assert.doesNotMatch(str(ready),/之前喜欢/)
  assert.match(str(proof),/之前喜欢/)
  assert.match(str(waiting),/正在查出门时段的天气/)
  assert.equal(flatten(waiting).some(n=>matchClass(n,'day-action')),false)
  for(const state of [empty,outfit,weather,planner,ready,proof,waiting]) assertHandlers(state,def)
}
{
  const {def,render}=page('closet')
  const ready=render({...def.data,garments:[garment],total:1})
  assert.match(str(ready),/测试蓝色上衣/)
  assertHandlers(ready,def)
}
{
  const {def,render}=page('garment')
  const ready=render({...def.data,photo:garment.photo,draft:{...def.data.draft,color:'蓝色'},autofilled:'已填：颜色'})
  const nodes=flatten(ready)
  const frame=nodes.find(n=>matchClass(n,'photo-frame'))
  const meta=nodes.find(n=>matchClass(n,'photo-meta'))
  assert.ok(flatten(frame).some(n=>n&&n.tag==='wx-image'))
  assert.ok(!str(frame).includes('已填'))
  assert.match(str(meta),/已填：颜色/)
  assert.match(str(nodes.find(n=>matchClass(n,'garment-form'))),/蓝色/)
  assert.ok(!str(ready).includes('识别更多'))
  assertHandlers(ready,def)
}
{
  const {def,render}=page('choices')
  const empty=render(def.data)
  assertHandlers(empty,def)
}
delete global.Page
console.log('Compiled WXML: four pages, decision disclosure, wait state, photo and form fields, and bound handlers passed.')
