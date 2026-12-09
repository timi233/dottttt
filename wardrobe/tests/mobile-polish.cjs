'use strict';
// End-to-end acceptance of the actual app, not a screenshot or a mock of app.js.
// Start start.py first. Only the public weather provider is intercepted. No real photos/location.
const assert = require('node:assert/strict');
const {chromium, devices} = require('playwright');
const base = process.env.WARDROBE_TEST_URL || 'http://127.0.0.1:8766/';
const origin = new URL(base).origin;
const city = {name:'济南', admin1:'山东', country:'中国', latitude:36.65, longitude:117, timezone:'Asia/Shanghai'};

const fixtures = [
  {name:'蓝色羊毛上衣',cat:'top',color:'蓝色',weight:'medium',photo:true},
  {name:'白色薄衬衫',cat:'top',color:'白色',weight:'light'},
  {name:'深灰直筒裤',cat:'bottom',color:'灰色',weight:'medium'},
  {name:'米色短风衣',cat:'outer',color:'米色',weight:'medium'},
  {name:'棕色平底乐福鞋',cat:'shoes',color:'棕色',weight:'medium',heel:'flat'},
  {name:'细跟高跟鞋',cat:'shoes',color:'黑色',weight:'light',heel:'high'}
];
function hourly() {
  const start = Math.floor((Date.now()+8*3600000)/86400000)*86400-8*3600;
  const time = Array.from({length:72},(_,i)=>start+i*3600);
  return {timezone:city.timezone, hourly:{time,apparent_temperature:time.map(()=>14),
    precipitation_probability:time.map(()=>23),wind_speed_10m:time.map(()=>11)}};
}
async function setup(browser) {
  const context = await browser.newContext({...devices['iPhone 13'],defaultBrowserType:'chromium',
    locale:'zh-CN',timezoneId:'Asia/Shanghai',acceptDownloads:true});
  // In the first run no permission has been granted. If an implementation asks, deny it,
  // instead of relying on browser UI or someone's real coordinates.
  await context.addInitScript(()=>{
    if(navigator.geolocation) Object.defineProperty(navigator.geolocation,'getCurrentPosition',
      {configurable:true,value:(_ok,err)=>queueMicrotask(()=>err?.({code:1,message:'Test location denied'}))});
  });
  const page=await context.newPage(), calls={city:0,forecast:0,errors:[],external:[],writes:[],down:false};
  page.setDefaultTimeout(12000);
  page.on('pageerror',err=>calls.errors.push(err.message));
  page.on('request',r=>{if(!/^https?:/.test(r.url()))return;
    if(new URL(r.url()).origin!==origin)calls.external.push(r.url());
    if(!['GET','HEAD','OPTIONS'].includes(r.method()))calls.writes.push([r.method(),r.url()]);
  });
  page.on('dialog',d=>d.accept());
  await page.route('https://geocoding-api.open-meteo.com/**',route=>{
    calls.city++; const q=new URL(route.request().url()).searchParams;
    assert.equal(q.get('name'),'济南');return route.fulfill({json:{results:[city]},headers:{'access-control-allow-origin':'*'}});
  });
  await page.route('https://api.open-meteo.com/**',route=>{
    calls.forecast++;const q=new URL(route.request().url()).searchParams;
    assert.equal(Number(q.get('latitude')),city.latitude);assert.equal(Number(q.get('longitude')),city.longitude);
    return calls.down?route.abort('failed'):route.fulfill({json:hourly(),headers:{'access-control-allow-origin':'*'}});
  });
  return {page,calls,context};
}
async function gotoTab(page,tab){
  const link=tab==='settings'?page.locator('.mast a[href="#settings"]'):page.locator('.dock a[href="#'+tab+'"]');
  await link.click();
  await page.locator('section[data-page]#'+tab).waitFor({state:'visible'});
  assert.equal(await page.locator('section[data-page]:visible').count(),1,'only the selected app page is exposed');
}
async function checkWidth(page) {
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page must not scroll sideways');
}
async function selectCity(page) {
  if(!await page.locator('#city').isVisible())await page.locator('#location-open').click();
  await page.locator('#city').fill('济南');
  await page.locator('#weather-form button[type="submit"]').click();
  await page.locator('#city-options button').filter({hasText:'济南'}).first().click();
}
async function enterGarment(page,f,photo){
  if(!await page.locator('#g-cat').isVisible())await page.locator('#add-garment').click();
  if(f.photo){
    await page.locator('#photo').setInputFiles({name:'qa-blue.png',mimeType:'image/png',buffer:photo});
    await page.locator('#preview img').waitFor();
    assert.equal(await page.locator('#g-color').inputValue(),'蓝色');
  }
  await page.locator('#g-name').fill(f.name);
  await page.locator('#g-cat').selectOption(f.cat);
  await page.locator('#g-color').fill(f.color);
  await page.locator('#g-warmth').selectOption(f.weight);
  if(f.heel)await page.locator('#g-heel').selectOption(f.heel);
  await page.getByRole('button',{name:'保存到衣橱',exact:true}).click();
  await page.locator('#items').getByText(f.name,{exact:true}).waitFor();
}
async function selected(page){
  const texts=await page.locator('#look .item').allTextContents();
  return texts.map(t=>fixtures.find(f=>t.includes(f.name))?.name).filter(Boolean);
}
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,args:['--no-sandbox']});
 try {
  const {page:p,calls,context}=await setup(browser);
  await p.goto(base);await p.locator('#demo').waitFor();
  assert.equal(calls.city,0);assert.equal(calls.forecast,0,'no city has been chosen or granted');
  assert.equal(await p.locator('#manual-form,#low,#high,#rain,#wind').count(),0,'weather values are not manual inputs');
  await p.getByRole('button',{name:'用示例衣橱预览'}).click();await p.locator('#look .item').first().waitFor();
  assert.equal(await p.locator('#save-look').isVisible(),false,'cannot pin fictitious demo garments');
  await p.locator('#end-demo').click();await gotoTab(p,'closet');
  assert.match(await p.locator('#closet-count').innerText(),/^0\s*件/);
  const png=await p.evaluate(()=>{const c=document.createElement('canvas');c.width=c.height=120;
    const g=c.getContext('2d');g.fillStyle='#efeeeb';g.fillRect(0,0,120,120);
    g.fillStyle='#284cc2';g.fillRect(22,18,76,84);return c.toDataURL('image/png').split(',')[1];});
  for(const f of fixtures)await enterGarment(p,f,Buffer.from(png,'base64'));
  assert.match(await p.locator('#closet-count').innerText(),/6\s*件/);
  await p.locator('#closet-search').fill('直筒裤');assert.equal(await p.locator('#items .item').count(),1);
  await p.locator('#closet-search').fill('');await checkWidth(p);
  assert.equal(calls.external.length,0,'photo, closet and demo must not access external services');
  await gotoTab(p,'tomorrow');
  await selectCity(p);
  await p.waitForFunction(()=>document.querySelector('#weather-result')?.textContent?.includes('14'));
  assert.equal(calls.city,1);assert(calls.forecast>0);
  // The first real outfit appears after the weather/location choice, with no Generate action.
  await p.locator('#look .item').first().waitFor();
  assert((await selected(p)).length>=3,'auto-outfit uses items from the real wardrobe');
  await p.locator('#intent-open').click();
  await p.locator('#plans').fill('明天见客户，晚上约会，不穿高跟鞋');
  await p.locator('#recommend button[type=submit]').click();
  await p.waitForFunction(()=>document.querySelector('#look')?.textContent.includes('棕色平底乐福鞋'));
  const initial=await selected(p),top=initial.find(x=>fixtures.find(f=>f.name===x)?.cat==='top');
  assert(top);assert(!initial.includes('细跟高跟鞋'));
  await p.locator('#look .item').filter({hasText:top}).getByRole('button',{name:/换/}).click();
  await p.waitForFunction(old=>!document.querySelector('#look')?.textContent.includes(old),top);
  const swapped=await selected(p),other=xs=>xs.filter(x=>fixtures.find(f=>f.name===x)?.cat!=='top').sort();
  assert.equal(initial.length,swapped.length);assert.deepEqual(other(initial),other(swapped));
  await p.locator('#save-look').click();
  await gotoTab(p,'journal');
  await p.getByRole('button',{name:'偏冷',exact:true}).click();
  await p.locator('#history [aria-pressed="true"]').waitFor();
  await gotoTab(p,'settings');
  assert.match(await p.locator('#settings').innerText(),/备份/);
  assert.match(await p.locator('#saved-city').innerText(),/济南/);
  await p.locator('#thermal').selectOption('cold-sensitive');
  calls.down=true;await gotoTab(p,'tomorrow');await p.reload();
  await p.locator('#look .item').first().waitFor();
  await p.waitForFunction(()=>document.querySelector('#weather-result')?.textContent.includes('14'));
  assert.deepEqual((await selected(p)).sort(),[...swapped].sort(),'reload recovers exact pinned outfit');
  assert.equal(calls.city,1,'saved city does not require a second search');
  for(const width of [390,320]){
    await p.setViewportSize({width,height:812});
    for(const tab of ['closet','journal','settings','tomorrow']){await gotoTab(p,tab);await checkWidth(p);}
  }
  await gotoTab(p,'closet');await p.locator('#items img').first().waitFor();await gotoTab(p,'settings');
  assert.equal(await p.locator('#thermal').inputValue(),'cold-sensitive');
  assert.deepEqual(calls.writes,[],'photos/closet should never be sent to a server');
  assert(calls.external.every(url=>['api.open-meteo.com','geocoding-api.open-meteo.com'].includes(new URL(url).hostname)));
  assert.deepEqual(calls.errors,[]);
  const [download]=await Promise.all([p.waitForEvent('download'),p.locator('#export').click()]);
  const backup=require('node:fs').readFileSync(await download.path());
  const saved=JSON.parse(backup);
  assert.equal(saved.items.length,fixtures.length);
  assert(saved.items.some(i=>typeof i.photo==='string'&&i.photo.startsWith('data:image/jpeg;base64,')));
  assert.equal(saved.looks[0].feedback,'cold');

  // An offline first forecast without a stored result must not masquerade as a real forecast.
  const fresh=await setup(browser);fresh.calls.down=true;await fresh.page.goto(base);
  await selectCity(fresh.page);await fresh.page.waitForFunction(()=>/失败|无法|离线|稍后|暂时|暂无|重试|未能/.test(document.querySelector('#weather-status')?.textContent||''));
  assert(fresh.calls.forecast>=1);assert.equal(await fresh.page.locator('#manual-form,#low,#high').count(),0);
  assert(!/14\s*°/.test(await fresh.page.locator('#weather-result').textContent()));
  assert.deepEqual(fresh.calls.errors,[]);
  // Restore through the actual import picker, not via direct IndexedDB writes.
  await gotoTab(fresh.page,'settings');
  await fresh.page.locator('#import').setInputFiles({name:'synthetic-wardrobe.json',mimeType:'application/json',buffer:backup});
  await gotoTab(fresh.page,'closet');await fresh.page.locator('#items img').first().waitFor();
  assert.match(await fresh.page.locator('#closet-count').textContent(),/6\s*件/);
  assert.deepEqual(fresh.calls.writes,[]);
  console.log('PASS · mobile product flows: one-time city, automatic timed weather, truthful outage, no manual weather form; photo stays on-device; album/search and 320/390px tabs; auto outfit, no-heels, single swap, pin/feedback/preferences across reload.');
  await fresh.context.close();await context.close();
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
