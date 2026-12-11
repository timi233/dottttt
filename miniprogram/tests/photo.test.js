const test = require('node:test')
const assert = require('node:assert/strict')
const {choosePhoto,extractPhotoColor,analyzePhoto,persistPhoto,removePhoto} = require('../lib/photo')
function mock(pixel = [13,37,194,255]) {
  const calls=[], path='wxfile://tmp/garment.jpeg', files=new Set()
  const fs={
    getFileInfo({success}) {success({size:128})},
    copyFile({srcPath,destPath,success}) {calls.push(['copy',srcPath]);files.add(destPath);success({})},
    unlink({filePath,success,fail}) {calls.push(['remove',filePath]); if(files.delete(filePath)) success({}); else fail({errMsg:'not found'})}
  }
  const wx={
    env:{USER_DATA_PATH:'wxfile://usr'},
    chooseMedia(o) {calls.push(['choose',o.sourceType,o.sizeType]);o.success({tempFiles:[{tempFilePath:path,fileType:'image'}]})},
    getImageInfo({src,success}) {calls.push(['decode',src]);success({width:400,height:300,type:'jpg'})},
    getFileSystemManager(){return fs},
    createOffscreenCanvas({width,height}) {
      return {createImage(){return {set src(_){this.onload()}}}, getContext(){
        return {drawImage(){}, getImageData(){
          const data=new Uint8ClampedArray(width*height*4)
          for(let i=0;i<data.length;i+=4) data.set(pixel,i)
          return {data}
        }}
      }}
    }
  }
  return {wx,path,calls,fs,files}
}
test('camera, album, and cancellation',async()=>{
  const m=mock()
  assert.deepEqual(await choosePhoto(m.wx,{source:'camera'}),{path:m.path})
  assert.deepEqual(m.calls[0],['choose',['camera'],['compressed']])
  assert.deepEqual(await choosePhoto(m.wx),{path:m.path})
  assert.deepEqual(m.calls[1][1],['camera','album'])
  m.wx.chooseMedia=o=>o.fail({errMsg:'chooseMedia:fail cancel'})
  assert.equal(await choosePhoto(m.wx),null)
})
test('extracts color from pixels; vision requires an explicit enable',async()=>{
  const m=mock();assert.equal(await extractPhotoColor(m.wx,m.path),'蓝色')
  let used=0
  const visionProvider=async()=>{used++;return {category:'上衣',purchasedAt:'invented',color:'红色'}}
  assert.deepEqual(await analyzePhoto(m.wx,m.path,{visionProvider}),{color:'蓝色'})
  assert.equal(used,0)
  assert.deepEqual(await analyzePhoto(m.wx,m.path,{visionProvider,allowVision:true}),{category:'上衣',color:'蓝色'})
  assert.equal(used,1)
})
test('navy pixels remain a first-class local draft color', async () => {
  const m = mock([22,57,105,255])
  assert.deepEqual(await analyzePhoto(m.wx,m.path), {color:'藏蓝'})
})
test('unsupported images do not fabricate tags or read an external URL',async()=>{
  const m=mock();delete m.wx.createOffscreenCanvas
  assert.deepEqual(await analyzePhoto(m.wx,m.path),{})
  assert.equal(await extractPhotoColor(m.wx,'https://example.com/a.jpg'),null)
  assert.equal(m.calls.filter(x=>x[0]==='decode').length,1)
})
test('managed private file persists; unrelated paths cannot be deleted',async()=>{
  const m=mock(),saved=await persistPhoto(m.wx,m.path)
  assert.match(saved,/^wxfile:\/\/usr\/mr-closet-[a-z0-9-]+\.jpeg$/)
  assert.equal(await persistPhoto(m.wx,saved),saved)
  assert.equal(await removePhoto(m.wx,'wxfile://usr/unrelated.jpg'),false)
  assert.equal(await removePhoto(m.wx,'wxfile://usr/../mr-closet-a-b.jpeg'),false)
  assert.equal(m.calls.filter(x=>x[0]==='remove').length,0)
  assert.equal(await removePhoto(m.wx,saved),true)
  assert.equal(m.files.size,0)
})
test('oversize photo and failed write are not saved',async()=>{
  const m=mock();m.fs.getFileInfo=o=>o.success({size:10*1024*1024})
  await assert.rejects(persistPhoto(m.wx,m.path),/照片太大/)
  await assert.rejects(persistPhoto(m.wx,'https://example.com/a.jpg'),/本地/)
  assert.equal(m.files.size,0)
})
