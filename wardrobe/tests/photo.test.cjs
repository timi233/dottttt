"use strict";
(function wardrobePhotoTest(p) {
 const test = require("node:test");
 const a = require("node:assert/strict");
 const utf8 = x => Buffer.from(x,"utf8");
 const img = (w,h,pixel) => {
   const data = new Uint8ClampedArray(w*h*4);
   for (let y=0;y<h;y++) for(let x=0;x<w;x++) data.set(pixel(x,y),(y*w+x)*4);
   return data;
 };
 test("recognizes image bytes without trusting extension, blocks text and SVG",() => {
   a.equal(p.photoFormat(Uint8Array.of(255,216,255,0)), "jpeg");
   a.equal(p.photoFormat(Uint8Array.of(137,80,78,71,13,10,26,10)), "png");
   a.equal(p.photoFormat(utf8("RIFF\0\0\0\0WEBPVP8X")), "webp");
   a.equal(p.photoFormat(utf8("\0\0\0\x18ftypmif1\0\0\0\0heicheif")), "heif");
   a.equal(p.photoFormat(utf8("\0\0\0\x18ftypmif1\0\0\0\0avifheic")), "avif");
   a.equal(p.photoFormat(utf8("<svg xmlns='http://www.w3.org/2000/svg'/>")), "");
   a.equal(p.photoFormat(utf8("\0\0\0\x18ftypmp42\0\0\0\0mp41isom")), "");
 });
 test("concentrates on central clothing rather than bright or dark backdrop", () => {
   const inside = (x,y) => x>=4&&x<=12&&y>=4&&y<=12;
   const blue = p.estimateColor(img(17,17,(x,y)=> inside(x,y) ? [31,72,196,255] : [244,244,244,255]),17,17);
   a.equal(blue.color,"蓝色"); a.ok(blue.confidence > .8);
   const white = p.estimateColor(img(17,17,(x,y)=> inside(x,y) ? [236,236,236,255] : [30,30,30,255]),17,17);
   a.equal(white.color,"白色");
 });
 test("retains neutral fabric and refuses ambiguous swatches", () => {
   a.equal(p.estimateColor(img(7,7,()=>[20,20,20,255]),7,7).color,"黑色");
   a.equal(p.estimateColor(img(7,7,()=>[212,193,164,255]),7,7).color,"米色");
   a.deepEqual(p.estimateColor(img(7,7,()=>[0,0,0,0]),7,7),{color:"",confidence:0});
   const striped = p.estimateColor(img(8,8,(x)=>x%2 ? [23,88,195,255] : [221,28,38,255]),8,8);
   a.equal(striped.color,"");
 });
 test("reads Chinese and English fabric labels, including prefix, suffix and decimal percentages",() => {
   a.deepEqual(p.parseLabel("女式通勤西装上衣：棉９５％、氨纶５％"), {
     material:"棉 95%、氨纶 5%",category:"outer",style:"smart"
   });
   a.deepEqual(p.parseLabel("Jogging Running Jacket\nShell: 95.5% recycled polyester; 4.5% Elastane"),{
     material:"聚酯纤维 95.5%、氨纶 4.5%",category:"outer",style:"sport"
   });
   a.deepEqual(p.parseLabel("100% merino wool"),{material:"羊毛 100%"});
   a.deepEqual(p.parseLabel("棉 200%"),{material:"棉"});
   a.equal(p.parseLabel("machine wash cottonwood button-down").material,undefined);
 });
 test("never invents unknown category, style, or warmth from wash symbols", () => {
   a.deepEqual(p.parseLabel("30℃轻柔机洗，不可漂白，平摊晾干"),{});
   a.deepEqual(p.parseLabel("连衣裙／夹克"),{});
   a.deepEqual(p.parseLabel("羽绒服"),{category:"outer"});
   a.equal(p.parseLabel("100% wool").warmth,undefined);
   a.equal(p.parseLabel("Business Casual Blazer").style,"smart");
 });
 test("invalid or unsupported inputs fail before decoding; unavailable OCR is explicit", async () => {
   await a.rejects(p.analyze(new Blob([utf8("<svg/>")],{type:"image/svg+xml"})),{code:"IMAGE_FORMAT"});
   await a.rejects(p.analyze(new Blob([])),{code:"EMPTY_FILE"});
   await a.rejects(p.analyze({size:25*1024*1024,slice(){throw new Error("not reached");}}),{code:"FILE_TOO_LARGE"});
   await a.rejects(p.analyze(Object.assign(new Blob([utf8("not HEIF")]),{name:"garment.HEIC"})),{code:"HEIF_UNSUPPORTED"});
   a.deepEqual(await p.detectLabel(null),{supported:false,text:""});
 });
 test("decodes with orientation, compresses locally, releases bitmap, and returns image measurements", async t => {
   const writes=[];
   t.mock.method(globalThis,"fetch",()=>{throw new Error("No network calls expected");});
   globalThis.createImageBitmap = async (blob,opts) => {
      a.equal(blob.type,"image/jpeg"); a.equal(opts.imageOrientation,"from-image");
      return {width:1400,height:700,close(){writes.push("closed");}};
   };
   globalThis.document = {createElement:() => ({
     getContext(){return {drawImage(){},fillRect(){},getImageData:(x,y,w,h)=>({data:img(w,h,()=>[31,72,196,255])})};},
     toDataURL(mime,q){writes.push([mime,q]);return "data:image/jpeg;base64,AA==";}
   })};
   try {
     const b = new Blob([Uint8Array.of(255,216,255,0)], {type:"application/octet-stream"});
     a.deepEqual(await p.analyze(b),{dataUrl:"data:image/jpeg;base64,AA==",color:"蓝色",confidence:1,width:720,height:360});
     a.deepEqual(writes,[["image/jpeg",.8],"closed"]);
   } finally { delete globalThis.createImageBitmap; delete globalThis.document; }
 });
})(require("../photo.js"));
