'use strict'
// Compile native templates before testing their browser layout. This harness is
// intentionally not a claim about time-to-open, WeChat screenshots, or a phone.
// Env: WCC + WCSC (Tencent offline compiler), CHROME, optional SHOTS and NODE_PATH.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const {execFileSync}=require('node:child_process'),assert=require('node:assert/strict')
const {chromium}=require('playwright-core')
const dir=path.resolve(__dirname,'../../miniprogram'), name='pages/tomorrow/index'
const code=execFileSync(process.env.WCC||'wcc',['-d',name+'.wxml'],{cwd:dir,encoding:'utf8'})
assert(execFileSync(process.env.WCSC||'wcsc',['-pc','2','app.wxss',name+'.wxss'],{cwd:dir}).length>0)
const ctx=vm.createContext({window:{},console});vm.runInContext(code,ctx)
const draw=ctx.$gwx(name+'.wxml')
const app=JSON.parse(fs.readFileSync(path.join(dir,'app.json'))),pg=JSON.parse(fs.readFileSync(path.join(dir,name+'.json')))
const style=['app.wxss',name+'.wxss'].map(f=>fs.readFileSync(path.join(dir,f),'utf8')).join('\n')
function escape(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function html(node){
 if(node==null)return ''
 if(typeof node!=='object')return escape(node)
 const type=({'wx-button':'button','wx-input':'input','wx-label':'label','wx-image':'img'}[node.tag]||node.tag||'wx-view')
 const attrs=[]
 for(let [key,v] of Object.entries(node.attr||{})){
  if(v===null||v===undefined||v===false||key==='src')continue
  if(key==='bindtap')key='data-tap'
  if(!/^(id|class|value|style|placeholder|aria-[a-z]+|data-[a-z-]+)$/.test(key))continue
  attrs.push(key+'="'+escape(v)+'"')
 }
 return '<'+type+' '+attrs.join(' ')+'>'+((node.children||[]).map(html).join(''))+(['input','img'].includes(type)?'':'</'+type+'>')
}
function sourceCss(width){
 return style.replace(/(-?(?:\d+\.?\d*|\.\d+))rpx\b/g,(_,n)=>Number(n)*width/750+'px')
 .replace(/env\(\s*safe-area-inset-bottom\s*\)/g,'34px')
 .replace(/(^|})([^{}]+)(?=\{)/g,(m,a,sel)=>sel.trim().startsWith('@')?a+sel:a+sel.replace(/(^|[\s+>~,(])(?:view|text|page|image)(?=[\s+>~,:.#\[]|$)/g,z=>z.replace(/(view|text|page|image)$/,v=>v==='image'?'img':'wx-'+v)))
}
const base={panelView:'',editingContext:false,dayProofOpen:false,cityPanel:false,dayHorizon:'tomorrow',dayText:'',dayResult:null,weatherStatus:'needs_location',outfit:{items:[],missing:[]},garmentsCount:0,plans:['日常通勤','见客户'],moods:['舒服一点']}
const demoCity={name:'济南'},weather={feels:'9° ~ 14°',wind:'22 km/h',rain:'80%',windowLabel:'17:00–23:00',stale:false}
const food={key:'food',label:'吃什么',title:'巷口小馆',fact:'砂锅豆腐',basis:'来自你在「万象城」喜欢的店和菜。'}
const play={key:'play',label:'去哪玩',title:'湖畔书店',fact:'二楼看书',basis:'从你在这个区标记喜欢的去处里选出。'}
const clothes={key:'clothes',label:'穿什么',title:'棉外套 · 直筒裤',fact:'',basis:'按行程城市的预报，从你的衣橱搭配。'}
const result={context:'济南 · 历下区 · 万象城',items:[clothes,food,play],notice:''}
const cases=[
 ['home',{}],['city',{city:demoCity,weather}],['input',{editingContext:true,dayText:'明晚想去历下区'}],
 ['ready',{city:demoCity,weather,dayResult:result}],['why',{city:demoCity,weather,dayResult:result,dayProofOpen:true}],
 ['partial',{city:demoCity,dayResult:{...result,items:[food,play],weatherPending:true}}],
 ['waiting',{city:demoCity,dayResult:{title:'先看看出门天气',items:[],weatherPending:true,nextAction:''}}],
 ['long',{city:{name:'中国新疆维吾尔自治区阿勒泰地区'},weather:{...weather,stale:true},dayResult:{...result,items:[{...food,fact:'椒麻鸡'+'A'.repeat(137)}]}}],
 ['no-records',{dayResult:{items:[],title:'先攒几个喜欢的选项',notice:'没有已收藏的餐食。',nextAction:'record'}}],
 ['date',{dayResult:{items:[],title:'先定一下日期',notice:'现在可以安排今天或明天。',nextAction:'date'}}],
 ['outfit',{panelView:'outfit'}],['planner',{panelView:'planner'}],
 ['weather',{panelView:'weather',city:demoCity,weather}],['city-search',{panelView:'weather',cityPanel:true,cityResults:[{name:'济南',region:'山东省',key:'1'}]}]
]
const widths=[320,375,390,430,768,1024]
const componentBase='*{box-sizing:border-box}html,body{margin:0;min-height:100%;width:100%}wx-view,wx-page{display:block}wx-text{display:inline}button{display:block;width:100%;max-width:184px;padding:0 14px;border:0;font:inherit;text-align:center;background:#f8f8f8}input{display:block}header,footer{display:flex;align-items:center;justify-content:center;font-family:sans-serif;color:#344B3C;background:#F6F4ED;height:46px}header{font-size:16px;font-weight:660}footer{position:fixed;left:0;bottom:0;right:0;height:72px;gap:18%;align-items:flex-start;padding-top:11px;border-top:1px solid #DADDD3;background:#FFFCF5;font-size:13px}body{background:#F6F4ED}'
;(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME||undefined})
 const failures=[], shots=process.env.SHOTS
 if(shots)fs.mkdirSync(shots,{recursive:true})
 try {
  for(const width of widths){
   const page=await browser.newPage({viewport:{width,height:width===320?568:width<500?800:850},deviceScaleFactor:1})
   for(const [state,patch] of cases){
    const data={...base,...patch}
    const pageTree=draw(data)
    const markup='<wx-page>'+html(pageTree)+'</wx-page>'
    await page.setContent('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><style>'+componentBase+'\n'+sourceCss(width)+'</style><header>'+escape(pg.navigationBarTitleText)+'</header>'+markup+'<footer>'+app.tabBar.list.map(v=>'<span>'+escape(v.text)+'</span>').join('')+'</footer>')
    await page.evaluate(()=>document.fonts.ready)
    const obs=await page.evaluate(({state})=>{
      const qs=s=>document.querySelector(s),qsa=s=>[...document.querySelectorAll(s)]
      const err=[],bad=s=>err.push(s),view=s=>qs(s)?.getBoundingClientRect(), scroll=window
      if(document.documentElement.scrollWidth>innerWidth+1)bad('horizontal overflow')
      if(['home','city','input','ready','why','partial','waiting','long','no-records','date'].includes(state)){
        if(qs('.outfit')||qs('.planner')||qs('.weather'))bad('mounted drawer on home')
        if(qsa('.day-action').length!==(state==='waiting'?0:1))bad('incorrect primary count')
      }
      if(['home','city','input'].includes(state)&&(!qs('.day-action[data-tap="decideDay"]')||view('.day-action').bottom>view('footer').top))bad('CTA not in first viewport')
      if(['home','city'].includes(state)&&qs('input'))bad('form-first home')
      if(['home','city'].includes(state)&&view('.day-shortcut-row').bottom>view('footer').top+1)bad('single-choice shortcuts below initial fold')
      if(state==='input'&&!qs('#day-input'))bad('missing user context')
      if(['ready','why','partial','long'].includes(state)){
        if(view('.day-result-name').top>view('footer').top-45||qs('.day-hero'))bad('result not first')
        if((state==='why')!==!!qs('.proof-body'))bad('proof disclosure')
        if(state==='long'){
          const line=qs('.day-result-fact'),range=document.createRange()
          if(line.textContent!=='椒麻鸡'+'A'.repeat(137))bad('lost 140-char meal')
          range.selectNodeContents(line);if([...range.getClientRects()].some(r=>r.right>line.getBoundingClientRect().right+1))bad('unwrapped meal')
        }
      }
      if(state==='waiting'&&(!qs('.weather-pending')||qs('.day-prompt button')))bad('premature empty CTA')
      if(state==='partial'&&!qs('.weather-pending'))bad('missing pending cue')
      if(state==='no-records'){
        const primary=qs('.day-action[data-tap="openChoice"]');
        if(!primary)bad('no history route');
        else if(Math.abs(primary.getBoundingClientRect().width-primary.parentElement.getBoundingClientRect().width)>1)bad('native max width squeezed main action');
      }
      if(state==='date'&&!qs('.day-action[data-tap="toggleDayContext"]'))bad('no date fix')
      if(['weather','city-search','outfit','planner'].includes(state)&&qsa('.weather,.outfit,.planner').length!==1)bad('mixed detail modes')
      for(const e of qsa('button,input')){
        const {width:w,height:h,left,right}=e.getBoundingClientRect()
        if(w<43.5||h<43.5||left<-.8||right>innerWidth+.8)bad('tap '+(e.dataset.tap||e.id)+' '+[w,h,left,right].map(Math.round).join('/'))
      }
      scroll.scrollTo(0,document.documentElement.scrollHeight)
      const taps=qsa('button,input'),last=taps[taps.length-1]
      if(last&&last.getBoundingClientRect().bottom>view('footer').top+1)bad('bottom control clipped')
      scroll.scrollTo(0,0)
      return err
    },{state})
    if(obs.length)failures.push({width,state,issues:obs})
    if(shots&&[320,390,1024].includes(width)&&['home','ready','partial','no-records','input','long','city-search'].includes(state))await page.screenshot({path:path.join(shots,width+'-'+state+'.png')})
   }
   await page.close()
  }
 }finally{await browser.close()}
 console.log(JSON.stringify({surfaces:widths.length*cases.length,widths,failures},null,2))
 assert.equal(failures.length,0)
})().catch(e=>{console.error(e);process.exitCode=1})
