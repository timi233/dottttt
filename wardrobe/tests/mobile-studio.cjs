'use strict';
const assert=require('node:assert/strict');
const {chromium,devices}=require('playwright');
const base=process.env.WARDROBE_TEST_URL||'http://127.0.0.1:8766/';
const dateZone=(zone)=>{const d=new Date(),parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(d);return Object.fromEntries(parts.map(x=>[x.type,x.value]));};
(async()=>{
 const b=await chromium.launch({executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE||undefined,args:['--no-sandbox'],headless:true});
 try{
  const ctx=await b.newContext({...devices['iPhone 13'],defaultBrowserType:'chromium',acceptDownloads:true});
  const p=await ctx.newPage();p.setDefaultTimeout(12000);
  const external=[],errors=[];p.on('pageerror',e=>errors.push(e.message));
  p.on('request',r=>{if(/^https?:/.test(r.url())&&!r.url().startsWith(base))external.push([r.method(),r.url()]);});
  const mocks={geo:0,forecast:0};
  const city={name:'济南',admin1:'山东',country:'中国',latitude:36.65,longitude:117.0,timezone:'Asia/Shanghai'};
  await ctx.route('https://geocoding-api.open-meteo.com/**',r=>{mocks.geo++;return r.fulfill({json:{results:[city]},headers:{'access-control-allow-origin':'*'}});});
  await ctx.route('https://api.open-meteo.com/**',r=>{
   mocks.forecast++;const d=dateZone(city.timezone);const start=(Date.UTC(+d.year,+d.month-1,+d.day)/1000)-8*3600;
   const ts=Array.from({length:72},(_,i)=>start+i*3600);
   return r.fulfill({json:{timezone:city.timezone,hourly:{time:ts,apparent_temperature:ts.map((_,i)=>10+i%8),precipitation_probability:ts.map(()=>15),wind_speed_10m:ts.map(()=>12)}},headers:{'access-control-allow-origin':'*'}});
  });
  const send=async(text,on=p)=>{await on.locator('#stylist-input').fill(text);await on.getByRole('button',{name:'发送',exact:true}).click();};
  const outfit=(on=p)=>on.locator('#studio-strip .studio-tag').allTextContents();
  await p.goto(base);assert.equal(await p.locator('#stylist-input').isVisible(),true);
  await send('先试一套');await p.locator('.studio-piece img').first().waitFor();
  assert.equal(await p.locator('#save-look').isVisible(),false);
  await p.evaluate(async()=>Promise.all([...document.querySelectorAll('#look img')].map(x=>x.decode())));
  const original=await outfit();
  const piece=p.locator('.studio-piece[data-slot=top]');
  await piece.click();await p.locator('#swap-sheet[open]').waitFor();
  await p.locator('#swap-list button').first().click();
  assert.equal(await p.locator('#swap-sheet').isVisible(),false);
  assert.notDeepEqual(await outfit(),original);
  await send('撤回');await p.getByText('已恢复到上一步。',{exact:true}).waitFor();assert.deepEqual(await outfit(),original);
  await send('先别保存');assert.equal(await p.locator('#save-look').isVisible(),false);
  await p.locator('#end-demo').click();
  await p.locator('.dock a[href="#closet"]').click();await p.locator('#add-garment').click();
  const image=await p.evaluate(()=>{const c=document.createElement('canvas');c.width=160;c.height=160;const g=c.getContext('2d');g.fillStyle='#eeebe7';g.fillRect(0,0,160,160);g.fillStyle='#284cc2';g.fillRect(35,20,90,100);return c.toDataURL('image/png').split(',')[1];});
  await p.locator('#photo').setInputFiles({name:'fixture-blue.png',mimeType:'image/png',buffer:Buffer.from(image,'base64')});
  await p.locator('#preview img').waitFor();
  assert.equal(await p.locator('#g-color').inputValue(),'蓝色');
  const add=async(name,category,color,style,warmth,{heel='',waterproof=false}={})=>{
   await p.locator('#g-name').fill(name);await p.locator('#g-cat').selectOption(category);await p.locator('#g-warmth').selectOption(warmth);await p.locator('#g-color').fill(color);
   await p.evaluate(()=>{document.querySelector('#extra-tags').open=true});await p.locator('#g-style').selectOption(style);
   if(heel)await p.locator('#g-heel').selectOption(heel);
   if(waterproof)await p.locator('#g-water').check();
   await p.getByRole('button',{name:'保存到衣橱',exact:true}).click();await p.locator('#items').getByText(name,{exact:true}).waitFor();
  };
  await add('蓝色通勤上衣','top','蓝色','smart','medium');
  await add('白色薄衬衫','top','白色','smart','light');
  await add('灰色西装裤','bottom','灰色','smart','medium');
  await add('米色短风衣','outer','米色','smart','medium');
  await add('棕色厚外套','outer','棕色','smart','heavy');
  await add('棕色平底乐福鞋','shoes','棕色','smart','medium',{heel:'flat'});
  await add('黑色平底鞋','shoes','黑色','smart','medium',{heel:'flat'});
  await add('紫色细跟鞋','shoes','紫色','formal','light',{heel:'high'});
  assert.equal(external.length,0,'local pictures never make an external request');
  await p.locator('.dock a[href="#tomorrow"]').click();
  await p.locator('#location-open').click();await p.locator('#city').fill('济南');
  await p.getByRole('button',{name:'查找',exact:true}).click();await p.getByRole('button',{name:/济南.*山东/}).click();
  await p.locator('.studio-piece[data-slot=shoes]').waitFor();
  assert(mocks.geo===1&&mocks.forecast>=1,'background weather lookup');
  const auto=await outfit();assert.equal(auto.length,4);
  await send('换成平底鞋，其他别动');await p.locator('#stylist-reply').getByText(/换成了|没有符合/).waitFor();
  const changed=await outfit();
  const shoes=x=>x.filter(v=>/鞋/.test(v));assert(shoes(changed).every(v=>!/细跟/.test(v)));
  assert.deepEqual(auto.filter(v=>!/鞋/.test(v)),changed.filter(v=>!/鞋/.test(v)));
  const beforeNext=mocks.forecast;
  await send('明天晚上有约会');await p.waitForFunction(()=>/搭好了/.test(document.querySelector('#stylist-reply').textContent));
  assert(mocks.forecast>beforeNext,'spoken time selected evening forecast');
  await send('先别保存');await p.waitForTimeout(120);
  assert.equal(await p.locator('#look-badge').isVisible(),false);
  await send('就穿这套');await p.locator('#look-badge').waitFor();
  const pinned=await outfit();
  await p.reload();await p.locator('#look-badge').waitFor();assert.deepEqual(await outfit(),pinned);
  assert.equal(mocks.geo,1);
  await p.locator('.dock a[href="#journal"]').click();
  await p.getByRole('button',{name:'偏冷',exact:true}).click();await p.locator('#history [aria-pressed=true]').waitFor();
  await p.locator('.icon-link').click();
  const [download]=await Promise.all([p.waitForEvent('download'),p.locator('#export').click()]);
  const payload=JSON.parse(require('node:fs').readFileSync(await download.path()));
  assert.equal(payload.items.length,8);assert.equal(payload.looks[0].feedback,'cold');
  for(const width of [320,390,768,1280]){
   await p.setViewportSize({width,height:844});
   for(const tag of ['tomorrow','closet','journal','settings']){
    await p.evaluate(x=>location.hash=x,tag);await p.locator('#'+tag).waitFor();
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),width+' '+tag+' overflow');
   }
  }
  assert.deepEqual(errors,[]);
  assert(external.every(([method,url])=>method==='GET'&&/open-meteo\.com/.test(url)));
  console.log('PASS · styling board with photo assets; offline-safe preview, tap swap and undo, local photo intake, automatic weather, spoken a single-piece request and evening intent, explicit save across refresh, feedback/backup and 4 viewport sizes.');
 }finally{await b.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
