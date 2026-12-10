/* Optional, local-only product-photo cutout. Null means keep the original. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.WardrobeCutout = api;
})(typeof window === 'object' ? window : null, function () {
  'use strict';
  const MAX_SIDE = 384;
  function segment(rgba, width, height) {
    if (!Number.isInteger(width) || !Number.isInteger(height) ||
        Math.min(width,height) < 24 || Math.max(width,height) > MAX_SIDE ||
        !rgba || rgba.length !== 4*width*height) return null;
    const n=width*height, patch=Math.max(2, Math.floor(Math.min(width,height)*.055));
    const corners=[], samples=[];
    const median=a=>a.sort((x,y)=>x-y)[Math.floor(a.length/2)];
    const delta=(i,c)=>Math.max(Math.abs(rgba[i*4]-c[0]),Math.abs(rgba[i*4+1]-c[1]),Math.abs(rgba[i*4+2]-c[2]));
    for(const y0 of [0,height-patch]) for(const x0 of [0,width-patch]) {
      const ids=[];
      for(let y=y0;y<y0+patch;y++) for(let x=x0;x<x0+patch;x++) ids.push(y*width+x);
      const c=[0,1,2].map(k=>median(ids.map(i=>rgba[i*4+k])));
      if(ids.some(i=>delta(i,c)>10 || rgba[i*4+3]<250)) return null;
      corners.push(c); samples.push(...ids);
    }
    const bg=[0,1,2].map(k=>median(corners.map(c=>c[k])));
    if(corners.some(c=>c.some((v,k)=>Math.abs(v-bg[k])>7))) return null;
    const noise=samples.map(i=>delta(i,bg)).sort((x,y)=>x-y)[Math.floor(samples.length*.95)];
    const threshold=Math.min(13, Math.max(4,noise+3));
    // An interrupted perimeter often means a cropped garment, textured scene or hanger.
    const edges=[];
    for(let x=0;x<width;x++) edges.push(x,(height-1)*width+x);
    for(let y=1;y<height-1;y++) edges.push(y*width,y*width+width-1);
    if(edges.some(i=>delta(i,bg)>threshold || rgba[4*i+3]<250)) return null;
    const removable=new Uint8Array(n), queue=new Int32Array(n);
    let head=0,tail=0;
    function mark(i) {
      if(!removable[i] && delta(i,bg)<=threshold) { removable[i]=1;queue[tail++]=i; }
    }
    for(const i of edges) mark(i);
    while(head<tail) {
      const i=queue[head++], x=i%width;
      if(x) mark(i-1); if(x<width-1) mark(i+1);
      if(i>=width) mark(i-width); if(i<n-width) mark(i+width);
    }
    const count=n-tail;
    if(count<n*.065 || count>n*.82) return null;
    let left=width,top=height,right=-1,bottom=-1,strong=0,iffyExterior=0, first=-1;
    for(let i=0;i<n;i++) {
      if(rgba[i*4+3]<250) return null; // Reuse the original if already transparent.
      if(removable[i]) { if(delta(i,bg)>noise+2) iffyExterior++; continue; }
      if(first<0) first=i;
      const x=i%width,y=(i/width)|0;
      if(x<left)left=x;if(x>right)right=x;if(y<top)top=y;if(y>bottom)bottom=y;
      if(delta(i,bg)>=Math.max(45,threshold+29)) strong++;
    }
    if(strong<count*.57 || iffyExterior>n*.08 || count<(right-left+1)*(bottom-top+1)*.19) return null;
    // One coherent silhouette; do NOT delete disconnected foreground fragments.
    head=0;tail=0;
    function visit(i) { if(removable[i]===0){removable[i]=2;queue[tail++]=i;} }
    visit(first);
    while(head<tail){
      const i=queue[head++],x=i%width;
      if(x)visit(i-1);if(x<width-1)visit(i+1);
      if(i>=width)visit(i-width);if(i<n-width)visit(i+width);
    }
    if(tail!==count) return null;
    const pad=Math.max(2,Math.round(Math.max(right-left,bottom-top)*.035));
    left=Math.max(0,left-pad);top=Math.max(0,top-pad);
    right=Math.min(width-1,right+pad);bottom=Math.min(height-1,bottom+pad);
    const w=right-left+1,h=bottom-top+1,out=new Uint8ClampedArray(w*h*4);
    for(let y=0;y<h;y++) for(let x=0;x<w;x++) {
      const i=(top+y)*width+left+x,j=(y*w+x)*4;
      if(removable[i]===1)continue;
      out[j]=rgba[i*4];out[j+1]=rgba[i*4+1];out[j+2]=rgba[i*4+2];out[j+3]=rgba[i*4+3];
    }
    return {rgba:out,width:w,height:h,bounds:{x:left,y:top,width:w,height:h}};
  }
  async function fromPhoto(url) {
    if(typeof document==='undefined'||typeof Image==='undefined'||typeof url!=='string'||
       url.length>8*1024*1024 || !/^data:image\/(?:jpeg|png|webp);base64,[a-z0-9+/]+=*$/i.test(url)) return null;
    let image,timer;
    try{
      image=new Image();
      const loaded=await new Promise(resolve=>{
        timer=setTimeout(()=>resolve(false),4000);
        image.onload=()=>resolve(true);image.onerror=()=>resolve(false);image.src=url;
      });
      if(!loaded || !image.naturalWidth || !image.naturalHeight ||
         image.naturalWidth*image.naturalHeight>40e6) return null;
      const scale=Math.min(1,MAX_SIDE/Math.max(image.naturalWidth,image.naturalHeight));
      const canvas=document.createElement('canvas');
      canvas.width=Math.round(image.naturalWidth*scale);canvas.height=Math.round(image.naturalHeight*scale);
      if(Math.min(canvas.width,canvas.height)<24)return null;
      const ctx=canvas.getContext('2d',{willReadFrequently:true});if(!ctx)return null;
      ctx.drawImage(image,0,0,canvas.width,canvas.height);
      const cut=segment(ctx.getImageData(0,0,canvas.width,canvas.height).data,canvas.width,canvas.height);
      if(!cut)return null;
      canvas.width=cut.width;canvas.height=cut.height;
      const data=ctx.createImageData(cut.width,cut.height);data.data.set(cut.rgba);ctx.putImageData(data,0,0);
      const result=canvas.toDataURL('image/webp',.91);
      return /^data:image\/(webp|png);base64,/.test(result) && result.length<=440000 ? result : null;
    }catch(_){return null;}finally{clearTimeout(timer);if(image) image.onload=image.onerror=null;}
  }
  return Object.freeze({fromPhoto,segment,MAX_SIDE});
});
