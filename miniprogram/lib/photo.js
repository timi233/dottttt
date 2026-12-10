const { inferPhotoColor } = require('./wardrobe')
const MAX_BYTES = 6 * 1024 * 1024
const MAX_EDGE = 12000
const OWNED = /^mr-closet-[0-9a-z]+-[0-9a-z]+\.(?:jpeg|png|webp|gif|heic|bmp|img)$/
const FILL_FIELDS = ['color', 'name', 'category', 'style', 'warmth']
const COLORS = new Set(['黑色','白色','灰色','米色','棕色','红色','粉色','橙色','黄色','绿色','蓝色','紫色'])

function invoke(object, method, options) {
  return new Promise((resolve, reject) => {
    if (!object || typeof object[method] !== 'function') { reject(new Error('当前微信版本不支持此操作')); return }
    object[method]({ ...options, success: resolve, fail: reject })
  })
}

function validLocal(path) {
  return typeof path === 'string' && path.length > 0 && path.length <= 2048 &&
    !/^(?:https?:\/\/(?!tmp\/|usr\/)|data:|javascript:|file:)/i.test(path) &&
    !/\\|[\x00-\x1f]/.test(path) &&
    !path.split('/').some(part => part === '..' || part === '.')
}

function owned(wx, path) {
  const root = wx && wx.env && wx.env.USER_DATA_PATH
  return typeof root === 'string' && validLocal(path) && path.startsWith(root + '/') &&
    OWNED.test(path.slice(root.length + 1))
}

async function choosePhoto(wx, {source = 'auto'} = {}) {
  if (!['auto', 'camera', 'album'].includes(source)) throw new TypeError('照片来源不正确')
  try {
    const picked = await invoke(wx, 'chooseMedia', {
      count: 1, mediaType: ['image'], sizeType: ['compressed'],
      sourceType: source === 'auto' ? ['camera', 'album'] : [source],
      camera: 'back'
    })
    const file = picked && picked.tempFiles && picked.tempFiles[0]
    if (!file || !validLocal(file.tempFilePath) || file.fileType === 'video') {
      throw new Error('没有读到可用照片')
    }
    return {path:file.tempFilePath}
  } catch (error) {
    if (/cancel/i.test(String(error && (error.errMsg || error.message)))) return null
    throw error
  }
}

async function imageInfo(wx, path) {
  if (!validLocal(path)) throw new Error('只能读取本地衣物照片')
  const info = await invoke(wx, 'getImageInfo', {src:path})
  if (!Number.isFinite(info.width) || !Number.isFinite(info.height) ||
      info.width < 1 || info.height < 1 || info.width > MAX_EDGE || info.height > MAX_EDGE) {
    throw new Error('照片尺寸不受支持')
  }
  return info
}

function decode(canvas, path) {
  return new Promise((resolve, reject) => {
    const img = canvas.createImage()
    const timer = setTimeout(() => reject(new Error('照片读取超时')), 3000)
    img.onload = () => { clearTimeout(timer); resolve(img) }
    img.onerror = () => { clearTimeout(timer); reject(new Error('照片读取失败')) }
    try { img.src = path } catch (error) { clearTimeout(timer); reject(error) }
  })
}

async function extractPhotoColor(wx, path) {
  try {
    const info = await imageInfo(wx, path)
    if (typeof wx.createOffscreenCanvas !== 'function') return null
    const scale = 40 / Math.max(info.width, info.height)
    const width = Math.max(1, Math.round(info.width * scale))
    const height = Math.max(1, Math.round(info.height * scale))
    const canvas = wx.createOffscreenCanvas({type:'2d',width,height})
    const context = canvas.getContext('2d')
    const img = await decode(canvas, path)
    context.drawImage(img, 0, 0, width, height)
    const value = inferPhotoColor(context.getImageData(0, 0, width, height).data, width, height)
    return COLORS.has(value) ? value : null
  } catch (_) { return null }
}

function knownVision(value) {
  if (!value || typeof value !== 'object') return {}
  const limited = {}
  for (const key of FILL_FIELDS) {
    const item = value[key]
    if (typeof item === 'string' && item.trim() && item.trim().length <= 40 &&
        (key !== 'color' || COLORS.has(item.trim()))) limited[key] = item.trim()
  }
  return limited
}

async function analyzePhoto(wx, path, {visionProvider = null, allowVision = false} = {}) {
  const color = await extractPhotoColor(wx, path)
  const local = color ? {color} : {}
  if (allowVision !== true || typeof visionProvider !== 'function' || !validLocal(path)) return local
  let timer
  try {
    const result = await Promise.race([
      Promise.resolve().then(() => visionProvider(path)),
      new Promise((resolve) => { timer = setTimeout(() => resolve(null), 6000) })
    ])
    return {...knownVision(result), ...local}
  } catch (_) { return local }
  finally { clearTimeout(timer) }
}

async function persistPhoto(wx, path) {
  if (owned(wx, path)) return path
  const info = await imageInfo(wx, path)
  const fs = wx.getFileSystemManager && wx.getFileSystemManager()
  const root = wx.env && wx.env.USER_DATA_PATH
  if (typeof root !== 'string' || !root) throw new Error('衣物照片无法保存到本机')
  const file = await invoke(fs, 'getFileInfo', {filePath:path})
  if (!Number.isFinite(file.size) || file.size < 1 || file.size > MAX_BYTES) {
    throw new Error('照片太大，请选择压缩后的照片')
  }
  const normalized = String(info.type || '').toLowerCase().replace(/^jpg$/, 'jpeg')
  const ext = /^(jpeg|png|webp|gif|heic|bmp)$/.test(normalized) ? normalized : 'img'
  // Names never use user input. Files are private to this mini-program.
  const target = root + '/mr-closet-' + Date.now().toString(36) + '-' +
    Math.random().toString(36).slice(2, 12).padEnd(10,'0') + '.' + ext
  await invoke(fs, 'copyFile', {srcPath:path, destPath:target})
  return target
}

async function removePhoto(wx, path) {
  if (!owned(wx, path)) return false
  try {
    await invoke(wx.getFileSystemManager(), 'unlink', {filePath:path})
    return true
  } catch (_) { return false }
}

module.exports = {choosePhoto, extractPhotoColor, analyzePhoto, persistPhoto, removePhoto}
