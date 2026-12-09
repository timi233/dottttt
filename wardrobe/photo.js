/* Private, on-device photo suggestions. No upload and no visual garment recognition. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.WardrobePhoto = factory();
})(globalThis, function wardrobePhotoFactory() {
  "use strict";
  const MAX_BYTES = 24 * 1024 * 1024;
  const DATA_LIMIT = 260000;
  const COLORS = Object.freeze(["黑色","白色","灰色","米色","棕色","红色","粉色",
    "橙色","黄色","绿色","蓝色","紫色"]);
  const HEIF = new Set(["heic","heix","hevc","hevx","heim","heis","hevm","hevs","mif1","msf1"]);
  const makeError = (message, code) => Object.assign(new Error(message), {code});
  const ascii = (b, n) => String.fromCharCode(...b.slice(n, n + 4));

  function photoFormat(b) {
    if (b.length >= 3 && b[0] === 255 && b[1] === 216 && b[2] === 255) return "jpeg";
    if (b.length >= 8 && [137,80,78,71,13,10,26,10].every((x, i) => b[i] === x)) return "png";
    if (b.length >= 16 && ascii(b,0) === "RIFF" && ascii(b,8) === "WEBP") return "webp";
    if (b.length >= 16 && ascii(b,4) === "ftyp") {
      const box = new DataView(b.buffer, b.byteOffset, b.byteLength).getUint32(0);
      if (box < 16 || box > 4096) return "";
      const brands = [ascii(b,8)];
      for (let n = 16; n + 4 <= Math.min(b.length, box); n += 4) brands.push(ascii(b,n));
      if (brands.some(b => b === "avif" || b === "avis")) return "avif";
      if (brands.some(b => HEIF.has(b))) return "heif";
    }
    return "";
  }

  async function open(file) {
    if (!file || typeof file.slice !== "function" || !Number.isFinite(file.size) || !file.size)
      throw makeError("请先选择一张照片。", "EMPTY_FILE");
    if (file.size > MAX_BYTES) throw makeError("照片大于 24 MB，请先缩小后再试。", "FILE_TOO_LARGE");
    const format = photoFormat(new Uint8Array(await file.slice(0, 512).arrayBuffer()));
    if (!format || /(?:svg|html|xml)/i.test(file.type || "")) {
      if (/\.(?:heic|heif)$/i.test(file.name || "") || /^image\/hei[cf]/i.test(file.type || ""))
        throw makeError("未能读取这张 HEIC 照片，请转为 JPG 或 PNG 后重试。", "HEIF_UNSUPPORTED");
      throw makeError("请使用 JPG、PNG、WebP、AVIF 或设备支持的 HEIC 照片。", "IMAGE_FORMAT");
    }

    const mime = format === "heif" ? "image/heic" : "image/" + format;
    const blob = file.type === mime ? file : file.slice(0, file.size, mime);
    let image;
    let url;
    try {
      try {
        if (typeof createImageBitmap === "function") {
          // Respect EXIF; do not re-rotate already oriented pixels.
          image = await createImageBitmap(blob, {imageOrientation:"from-image"});
        }
      } catch { /* Some Safari versions support decoding only through Image. */ }
      if (!image) {
        url = URL.createObjectURL(blob);
        image = new Image();
        await new Promise((resolve, reject) => {
          image.onload = resolve;
          image.onerror = reject;
          image.src = url;
        });
      }
      const width = image.naturalWidth || image.width;
      const height = image.naturalHeight || image.height;
      if (!width || !height || width > 12000 || height > 12000 || width * height > 64000000)
        throw makeError("照片分辨率过大，请先裁剪或缩小。", "IMAGE_DIMENSIONS");
      const cleanup = () => {
        if (url) URL.revokeObjectURL(url);
        if (typeof image.close === "function") image.close();
      };
      return {image,width,height,cleanup};
    } catch (err) {
      if (url) URL.revokeObjectURL(url);
      if (image && typeof image.close === "function") image.close();
      if (err && err.code === "IMAGE_DIMENSIONS") throw err;
      if (format === "heif")
        throw makeError("当前浏览器打不开这张 HEIC 照片。可改用 JPG，或用相机「兼容性最佳」格式重拍。", "HEIF_UNSUPPORTED");
      throw makeError("浏览器无法解码这张照片。请另选一张或转成 JPG。", "IMAGE_DECODE");
    }
  }

  function frame(opened, maxEdge) {
    const c = document.createElement("canvas");
    const ratio = Math.min(1, maxEdge / Math.max(opened.width, opened.height));
    c.width = Math.max(1, Math.round(opened.width * ratio));
    c.height = Math.max(1, Math.round(opened.height * ratio));
    const context = c.getContext("2d", {willReadFrequently:maxEdge <= 64});
    if (!context) throw makeError("当前浏览器无法处理照片。", "CANVAS_UNSUPPORTED");
    context.drawImage(opened.image,0,0,c.width,c.height);
    return {canvas:c,context};
  }

  function colorOf(r,g,b) {
    const hi = Math.max(r,g,b), lo = Math.min(r,g,b), span = hi-lo;
    const light = (hi+lo)/2;
    if (light < 36 || (light < 48 && hi < 72)) return "黑色";
    if (span < Math.max(15, light * .12)) return light >= 217 ? "白色" : "灰色";
    let hue;
    if (hi === r) hue = (g-b)/span;
    else if (hi === g) hue = 2+(b-r)/span;
    else hue = 4+(r-g)/span;
    hue = (hue*60+360)%360;
    const muted = span < Math.max(26,light*.39);
    if (hue >= 26 && hue < 62 && light > 162 && muted) return "米色";
    if ((hue < 59 || hue > 345) && light < 136 && (hue >= 17 || muted)) return "棕色";
    if (hue >= 342 || hue < 19 || hue >= 311 && light > 153)
      return light > 151 && lo > 56 ? "粉色" : "红色";
    if (hue < 47) return light > 187 && muted ? "米色" : "橙色";
    if (hue < 72) return "黄色";
    if (hue < 172) return "绿色";
    if (hue < 253) return "蓝色";
    return "紫色";
  }

  function estimateColor(rgba, w, h) {
    if (!Number.isSafeInteger(w) || !Number.isSafeInteger(h) || w < 1 || h < 1 ||
        w * h > 65536 || !rgba || rgba.length !== w * h * 4)
      return {color:"",confidence:0};
    const edge = new Map(), rim = [];
    const distance = (a,b) => Math.hypot(a[0]-b[0],a[1]-b[1],a[2]-b[2]);
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (Math.min(x,y,w-1-x,h-1-y) > 0) continue;
      const i = (y*w+x)*4;
      if (rgba[i+3] < 160) continue;
      const pixel = [rgba[i],rgba[i+1],rgba[i+2]];
      // Quantize only the perimeter, then confirm the estimate against raw pixels.
      const k = pixel.map(n => n >> 5).join(",");
      const acc = edge.get(k) || [0,0,0,0];
      for (let c = 0; c < 3; c++) acc[c] += pixel[c];
      acc[3]++;
      edge.set(k,acc); rim.push(pixel);
    }
    let bg = null;
    const peak = [...edge.values()].sort((a,b) => b[3]-a[3])[0];
    if (peak && rim.length >= 4) {
      const mean = peak.slice(0,3).map(n => n/peak[3]);
      if (rim.filter(p => distance(p, mean) <= 50).length / rim.length >= .62) bg = mean;
    }
    const all = new Map(), foreground = new Map();
    let total = 0, front = 0;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      const i=(y*w+x)*4;
      if (rgba[i+3] < 160) continue;
      const r=rgba[i],g=rgba[i+1],b=rgba[i+2];
      const aX=(x+.5)/w, aY=(y+.5)/h;
      const center = 1 + 3 * Math.max(0,1-2*Math.abs(aX-.5)) * Math.max(0,1-2*Math.abs(aY-.5));
      const col = colorOf(r,g,b);
      all.set(col,(all.get(col)||0)+center); total+=center;
      if (bg && aX >= .12 && aX <= .88 && aY >= .1 && aY <= .9 && distance([r,g,b],bg) > 46) {
        foreground.set(col,(foreground.get(col)||0)+center); front+=center;
      }
    }
    // If most edge pixels share a color, prefer a substantial contrasting center. A
    // frame filled by the fabric also works with the all-pixel centered vote.
    const useFront = front >= total*.12 && bg;
    const tally = useFront ? foreground : all;
    const amount = useFront ? front : total;
    const [first, second] = [...tally.entries()].sort((a,b) => b[1]-a[1]);
    if (!first || !amount) return {color:"",confidence:0};
    const share = first[1]/amount;
    const gap = share-(second ? second[1]/amount : 0);
    const confidence = Math.round((.75*share+.25*gap)*100)/100;
    if (share < .43 || (second && gap < .12)) return {color:"",confidence};
    return {color:first[0],confidence};
  }

  async function analyze(file) {
    const opened = await open(file);
    let swatch;
    try {
      const sample = frame(opened, 56);
      swatch = estimateColor(sample.context.getImageData(0,0,sample.canvas.width,sample.canvas.height).data,
                             sample.canvas.width,sample.canvas.height);
      for (const edge of [720,560,420,320]) {
        const {canvas,context} = frame(opened,edge);
        // JPEG omits metadata including location; use white behind transparent fabric cutouts.
        context.globalCompositeOperation = "destination-over";
        context.fillStyle = "#fff";
        context.fillRect(0,0,canvas.width,canvas.height);
        for (const quality of [.8,.67,.52,.38]) {
          const dataUrl = canvas.toDataURL("image/jpeg", quality);
          if (/^data:image\/jpeg;base64,/.test(dataUrl) && dataUrl.length <= DATA_LIMIT)
            return {dataUrl,...swatch,width:canvas.width,height:canvas.height};
        }
      }
      throw makeError("无法压缩这张照片，请先裁剪后重试。", "IMAGE_COMPRESS");
    } finally { opened.cleanup(); }
  }

  async function detectLabel(file) {
    if (typeof globalThis.TextDetector !== "function") return {supported:false,text:""};
    let detector;
    try { detector = new globalThis.TextDetector(); }
    catch { return {supported:false,text:""}; }
    const opened = await open(file);
    try {
      const {canvas} = frame(opened,1600);
      const hits = await detector.detect(canvas);
      const text = Array.from(hits || [], item => item.rawValue || "").filter(Boolean)
        .join("\n").slice(0,4000);
      return {supported:true,text};
    } catch {
      // OCR availability can depend on browser/platform even when the constructor exists.
      return {supported:false,text:""};
    } finally { opened.cleanup(); }
  }

  const FIBERS = [
    ["聚酯纤维", "再生聚酯(?:纤维)?|聚对苯二甲酸乙二醇酯|聚酯(?:纤维)?|涤纶|(?:recycled\\s+)?polyester|rpet"],
    ["莫代尔", "莫代尔|modal"],
    ["莱赛尔", "莱赛尔(?:纤维)?|天丝|lyocell|tencel"],
    ["粘胶纤维", "粘胶(?:纤维)?|黏胶(?:纤维)?|人造丝|viscose|rayon"],
    ["氨纶", "氨纶|弹性纤维|莱卡|spandex|elastane|lycra"],
    ["锦纶", "锦纶|尼龙|nylon|polyamide"],
    ["腈纶", "腈纶|聚丙烯腈|acrylic"],
    ["醋酸纤维", "三醋酸(?:纤维)?|醋酸(?:纤维)?|triacetate|acetate"],
    ["山羊绒", "山羊绒|羊绒|cashmere"],
    ["羊毛", "美利奴羊毛|绵羊毛|羊毛|merino(?:\\s+wool)?|wool"],
    ["桑蚕丝", "桑蚕丝|蚕丝|真丝|mulberry\\s+silk|silk"],
    ["亚麻", "亚麻|linen|flax"],
    ["苎麻", "苎麻|ramie"],
    ["棉", "有机棉|再生棉|纯棉|全棉|棉|(?:organic|recycled)\\s+cotton|cotton"],
    ["羽绒", "鹅绒|鸭绒|羽绒|(?:goose|duck)\\s+down|down"],
    ["羽毛", "羽毛|feather(?:s)?"],
    ["皮革", "牛皮|羊皮|真皮|皮革|leather"],
  ];
  const fiberMatch = new RegExp(FIBERS.map(([, p]) => "(?:" + p + ")").join("|"),"giu");
  const fiberName = FIBERS.map(([name,p]) => [name,new RegExp("^(?:" + p + ")$","iu")]);

  const PAIR_SPACE = /^[\s:：\-]*$/u;
  function materialOf(source) {
    // Protect English substrings (e.g. cotton in "cottonwood"), while allowing 95%cotton.
    const found = [...source.matchAll(fiberMatch)].filter(m => {
      if (/^[a-z]/i.test(m[0]) && /[a-z]/i.test(source[m.index-1] || "")) return false;
      if (/[a-z]$/i.test(m[0]) && /[a-z]/i.test(source[m.index+m[0].length] || "")) return false;
      if (/^down$/i.test(m[0]) && /(?:button|zip|fold|turn)[-\s]*$/i.test(source.slice(0,m.index))) return false;
      if (m[0] === "棉" && /[衣裤袜帽鞋被袄服花]/u.test(source[m.index+1] || "")) return false;
      if (m[0] === "羽绒" && /[服被枕]/u.test(source[m.index+2] || "")) return false;
      return true;
    }).map(m => ({
      value:fiberName.find(([,p])=>p.test(m[0]))?.[0], start:m.index, end:m.index+m[0].length
    }));
    if (!found.length) return "";
    const numbers = [...source.matchAll(/(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?)\s*%/gu)].flatMap(m => {
      const number = Number(m[1].replace(",","."));
      return number >= 0 && number <= 100 ? [{number,start:m.index,end:m.index+m[0].length}] : [];
    });
    const pairings = ["before","after"].map(direction => {
      const pairs = new Map(), used = new Set();
      found.forEach((f, i) => {
        const n = numbers.find((n, j) => !used.has(j) && (direction === "before" ?
          n.end <= f.start && PAIR_SPACE.test(source.slice(n.end,f.start)) :
          n.start >= f.end && PAIR_SPACE.test(source.slice(f.end,n.start))));
        if (n) { pairs.set(i,n.number); used.add(numbers.indexOf(n)); }
      });
      return pairs;
    });
    const chosen = pairings[0].size >= pairings[1].size ? pairings[0] : pairings[1];
    const unique = new Map();
    found.forEach((f,i) => {
      if (!f.value) return;
      const pct = chosen.get(i);
      if (!unique.has(f.value)) unique.set(f.value,pct);
      else if (unique.get(f.value) == null || pct != null && unique.get(f.value) !== pct)
        unique.set(f.value, pct == null ? unique.get(f.value) : undefined);
    });
    return [...unique].map(([name,pct]) => pct == null ? name : name+" "+pct+"%").join("、");
  }

  const CATEGORIES = {
    shoes: /运动鞋|跑鞋|皮鞋|高跟鞋|平底鞋|帆布鞋|乐福鞋|凉鞋|短靴|长靴|雪地靴|\b(?:shoes?|sneakers?|loafers?|boots?|sandals?|heels?)\b/iu,
    dress: /连衣裙|连身裙|一件式裙|\b(?:maxi |midi |mini )?dress(?:es)?\b(?![- ](?:shirts?|pants?|trousers?))/iu,
    outer: /外套|风衣|大衣|羽绒服|冲锋衣|夹克|西装上衣|西装外套|皮衣|棉服|羊羔绒上衣|\b(?:jackets?|coats?|blazers?|parkas?|windbreakers?|cardigans?)\b/iu,
    bottom: /半身裙|短裙|长裙|牛仔裤|休闲裤|阔腿裤|打底裤|运动裤|裤子|西裤|短裤|长裤|\b(?:pants|jeans|skirts?|shorts|trousers?|leggings)\b/iu,
    top: /衬衫|卫衣|T\s*恤|背心|毛衣|打底衫|针织衫|上衣|长袖衫|短袖衫|\b(?:t-?shirts?|shirts?|hoodies?|blouses?|sweaters?|tanks?|tops?)\b/iu,
  };
  const STYLES = {
    sport: /运动风|跑步|健身|瑜伽|运动裤|运动鞋|\b(?:sporty|activewear|running|training|athletic|yoga)\b/iu,
    formal: /礼服|正装|晚宴服|燕尾服|\b(?:tuxedo|formalwear|formal|gown)\b/iu,
    smart: /通勤|商务|职业装|西装外套|西裤|\b(?:smart[- ]casual|officewear|business[- ]casual|blazer)\b/iu,
    casual: /休闲|日常|居家|牛仔裤|\b(?:casual|denim|loungewear|everyday)\b/iu,
  };
  function parseLabel(text) {
    if (typeof text !== "string" || !text.trim()) return {};
    const source = text.slice(0,4000).normalize("NFKC");
    const result = {};
    const m = materialOf(source);
    if (m) result.material = m;
    const categories = Object.entries(CATEGORIES).filter(([,p])=>p.test(source)).map(([n])=>n);
    // Resolve compound categories only where the phrase itself is conventionally specific.
    if (categories.length === 1) result.category = categories[0];
    else if (categories.join(",") === "outer,top" && /(?:西装|羊羔绒)上衣/u.test(source))
      result.category = "outer";
    const styles = Object.entries(STYLES).filter(([,p])=>p.test(source)).map(([n])=>n);
    if (styles.length === 1) result.style = styles[0];
    else if (styles.join(",") === "smart,casual" && /\b(?:smart|business)[- ]casual\b/iu.test(source))
      result.style = "smart";
    return result;
  }

  return Object.freeze({COLORS,analyze,detectLabel,parseLabel,estimateColor,photoFormat});
});
