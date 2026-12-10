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
  require(path.join(__dirname,'../pages',name,'index.js'))
  const render=ctx.$gwx('pages/'+name+'/index.wxml')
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
  assert.match(str(empty),/先从常穿的衣服开始/)
  const ready=render({...def.data,garmentsCount:1,outfit:{status:'ready',items:[garment],missing:[],reason:'预报合适',warnings:['需要雨具']},weather:{feels:'9° ~ 14°',windowLabel:'明晚',wind:'22 km/h',rain:'80%',stale:true}})
  const nodes=flatten(ready)
  assert.ok(nodes.findIndex(n=>matchClass(n,'outfit'))<nodes.findIndex(n=>matchClass(n,'weather')))
  assert.match(str(ready),/测试蓝色上衣.*需要雨具.*缓存预报/s)
  assert.ok(nodes.some(n=>n&&n.attr&&n.attr.bindtap==='swapItem'))
  assertHandlers(empty,def)
  assertHandlers(ready,def)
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
delete global.Page
console.log('Compiled WXML: three page trees, view ordering, exact conditional fields, and bound handlers passed.')
