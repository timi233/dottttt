'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {existsSync}=require('node:fs'),{join}=require('node:path');
const C=require(existsSync(join(__dirname,'../cutout.js'))?'../cutout.js':'./cutout.js');
const make=(w=80,h=80,bg=[246,244,242])=>{
 const a=new Uint8ClampedArray(w*h*4);
 function box(x0,y0,x1,y1,c){for(let y=y0;y<y1;y++) for(let x=x0;x<x1;x++) a.set([...c,255],4*(y*w+x));}
 box(0,0,w,h,bg);return {a,box};
};
test('preserves enclosed white logo and exact garment RGB; crops background only and does not change original',()=>{
 const {a,box}=make();box(16,13,64,67,[80,90,110]);box(34,26,42,35,[246,244,242]);
 const orig=a.slice(), cut=C.segment(a,80,80);
 assert.ok(cut);assert.deepEqual(a,orig);
 const pixel=(x,y)=>Array.from(cut.rgba.slice(((y-cut.bounds.y)*cut.width+x-cut.bounds.x)*4,((y-cut.bounds.y)*cut.width+x-cut.bounds.x)*4+4));
 assert.deepEqual(pixel(36,30),[246,244,242,255]);assert.deepEqual(pixel(20,30),[80,90,110,255]);
 assert.equal(cut.rgba[3],0);assert.ok(cut.width<80&&cut.height<80);
});
test('uncertain low-contrast beige on white is never cut from the original',()=>{
 const {a,box}=make();box(12,12,68,70,[232,227,220]);box(32,38,46,50,[90,80,70]);
 assert.equal(C.segment(a,80,80),null);
});
test('rejects patterned corner, nonuniform edges, two separate subjects, transparent input, blank frames and oversized buffers',()=>{
 for(const kind of ['corner','edge','pair','transparent','blank']){
  const {a,box}=make();if(kind!=='blank') box(15,15,58,66,[60,95,105]);
  if(kind==='corner') box(0,0,5,5,[180,105,90]);
  if(kind==='edge') box(0,18,4,48,[55,66,77]);
  if(kind==='pair') box(63,33,70,48,[90,95,100]);
  if(kind==='transparent') a[(38*80+39)*4+3]=30;
  assert.equal(C.segment(a,80,80),null,kind);
 }
 assert.equal(C.segment(new Uint8ClampedArray(4*385*30),385,30),null);
});
test('caps allocation, never enlarges output and accepts real cutout only within source',()=>{
 const {a,box}=make(384,200);box(16,22,369,181,[10,90,75]);const cut=C.segment(a,384,200);
 assert.ok(cut);assert.ok(cut.width<=C.MAX_SIDE&&cut.height<=200);assert.equal(cut.rgba.length,cut.width*cut.height*4);
});
test('safe fallback for remote URLs and untrusted image formats',async()=>{
 for(const input of ['https://example.invalid/photo','data:image/svg+xml;base64,aaaa','',null])
  assert.equal(await C.fromPhoto(input),null);
});
