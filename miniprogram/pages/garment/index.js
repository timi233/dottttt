const wardrobe = require('../../lib/wardrobe')
const photos = require('../../lib/photo')

const CATEGORIES = ['未分类', '上衣', '下装', '连衣裙', '外套', '鞋履', '配饰']
const WARMS = ['未知', '轻薄', '适中', '保暖', '厚实']
const COLORS = ['未知', '黑色', '白色', '灰色', '米色', '棕色', '红色', '粉色', '橙色', '黄色', '绿色', '蓝色', '紫色']
const FIELDS = ['name', 'category', 'color', 'style', 'warmth', 'purchasedAt']
const FILL_FIELDS = ['name', 'category', 'color', 'style', 'warmth']
const DEFAULTS = { name: '', category: '未分类', color: '未知', style: '', warmth: '未知', purchasedAt: '' }

function normalizeDraft(garment) {
  const draft = { ...DEFAULTS }
  FIELDS.forEach(field => {
    if (garment && typeof garment[field] === 'string' && garment[field]) draft[field] = garment[field]
  })
  if (!CATEGORIES.includes(draft.category)) draft.category = '未分类'
  if (!WARMS.includes(draft.warmth)) draft.warmth = '未知'
  if (!COLORS.includes(draft.color)) draft.color = '未知'
  return draft
}

function modelProvider() {
  try {
    const app = getApp()
    return app && typeof app.getWardrobeVisionProvider === 'function' ? app.getWardrobeVisionProvider() : null
  } catch (_) { return null }
}

function indices(draft) {
  return {
    categoryIndex: Math.max(0, CATEGORIES.indexOf(draft.category)),
    warmthIndex: Math.max(0, WARMS.indexOf(draft.warmth)),
    colorIndex: Math.max(0, COLORS.indexOf(draft.color)),
  }
}

function ask(options) {
  return new Promise(resolve => wx.showModal({
    ...options, success: result => resolve(Boolean(result.confirm)), fail: () => resolve(false),
  }))
}

function toText(field, value) {
  if (typeof value !== 'string') return ''
  if (field === 'category') return CATEGORIES.includes(value) && value !== '未分类' ? value : ''
  if (field === 'warmth') return WARMS.includes(value) && value !== '未知' ? value : ''
  if (field === 'color') return COLORS.includes(value) && value !== '未知' ? value : ''
  return value.trim().slice(0, field === 'name' ? 42 : 24)
}

Page({
  data: {
    editing: false, invalid: false, choosing: false, analyzing: false, saving: false, deleting: false,
    photo: '', photoNotice: '', error: '', autofilled: '', visionReady: false,
    categories: CATEGORIES, colors: COLORS, warmthLevels: WARMS,
    draft: { ...DEFAULTS }, categoryIndex: 0, colorIndex: 0, warmthIndex: 0,
  },
  onLoad(options) {
    this._photoVersion = 0
    this._alive = true
    this._touched = new Set()
    this._auto = new Set()
    this._savedPhoto = ''
    this._savedItem = null
    this._tryCamera = options && options.camera === '1'
    const provider = modelProvider()
    this.setData({ visionReady: typeof provider === 'function' })
    if (!options || !options.id) return
    try {
      // Mini Program navigator may pass a decoded value; only decode one escaped token.
      const id = String(options.id).includes('%') ? decodeURIComponent(options.id) : String(options.id)
      const found = wardrobe.readGarments(wx).find(item => item.id === id)
      if (!found) throw Error('missing')
      this._savedItem = found
      this._savedPhoto = found.photo || ''
      const draft = normalizeDraft(found)
      wx.setNavigationBarTitle({ title: '编辑衣服' })
      this.setData({ editing: true, photo: this._savedPhoto, draft, ...indices(draft) })
    } catch (_) { this.setData({ invalid: true, error: '这件衣物已不在衣橱，或暂时无法读取。' }) }
  },
  onReady() { if (this._tryCamera && !this.data.editing) this.pick('camera') },
  onUnload() { this._alive = false; this._photoVersion++ },
  camera() { return this.pick('camera') },
  album() { return this.pick('album') },
  pickTap() { return this.pick('auto') },
  async pick(source) {
    if (!this._alive || this.data.choosing || this.data.saving || this.data.deleting) return
    this.setData({ choosing: true, error: '' })
    try {
      const result = await photos.choosePhoto(wx, { source })
      if (!this._alive || !result || typeof result.path !== 'string' || !result.path) return
      const draft = { ...this.data.draft }
      this._auto.forEach(field => {
        if (!this._touched.has(field)) draft[field] = DEFAULTS[field]
      })
      this._auto.clear()
      const version = ++this._photoVersion
      this.setData({ photo: result.path, draft, ...indices(draft), autofilled: '', photoNotice: '正试着找主色…' })
      await this.analyze(result.path, version, null)
    } catch (_) {
      if (this._alive) this.setData({ error: '未能打开照片。可以检查微信相机权限，或试试相册。' })
    } finally {
      if (this._alive) this.setData({ choosing: false })
    }
  },
  async analyze(path, version, visionProvider) {
    if (!this._alive) return
    this.setData({ analyzing: true })
    let predicted
    try { predicted = await photos.analyzePhoto(wx, path, { visionProvider, allowVision: typeof visionProvider === 'function' }) } catch (_) { predicted = null }
    if (!this._alive || this._photoVersion !== version || this.data.photo !== path || this.data.saving) return
    const draft = { ...this.data.draft }
    const applied = []
    const labels = { name: '名称', category: '品类', color: '颜色', style: '风格', warmth: '暖度' }
    FILL_FIELDS.forEach(field => {
      const value = toText(field, predicted && predicted[field])
      if (value && !this._touched.has(field) && (!draft[field] || draft[field] === DEFAULTS[field])) {
        draft[field] = value
        this._auto.add(field)
        applied.push(labels[field])
      }
    })
    this.setData({
      draft, ...indices(draft), analyzing: false,
      autofilled: applied.length ? '已填：' + applied.join('、') + ' · 你可以修改' : this.data.autofilled,
      photoNotice: applied.length ? '' : (visionProvider
        ? '没有能确认的新字段，你可以自己补充。'
        : '主色未能确认，可手选；品类、暖度不乱猜。'),
    })
  },
  async enableVisionForThisPhoto() {
    const provider = modelProvider()
    const path = this.data.photo
    const version = this._photoVersion
    if (!path || typeof provider !== 'function' || this.data.saving || this.data.deleting || this.data.analyzing) return
    const approved = await ask({
      title: '识别这张照片？',
      content: '会把当前这张衣物照片交给已配置的识别服务，只申请这一次。已有内容不会被覆盖。',
      confirmText: '识别一次',
    })
    if (approved && this._alive && version === this._photoVersion && this.data.photo === path) {
      return this.analyze(path, version, provider)
    }
  },
  patchDraft(field, value) {
    if (!FIELDS.includes(field) || this.data.saving || this.data.deleting) return
    this._touched.add(field)
    this._auto.delete(field)
    const draft = { ...this.data.draft, [field]: value }
    this.setData({ draft, ...indices(draft), error: '' })
  },
  textField(e) { this.patchDraft(e.currentTarget.dataset.field, String(e.detail.value || '')) },
  pickCategory(e) { this.patchDraft('category', CATEGORIES[Number(e.detail.value)] || CATEGORIES[0]) },
  pickColor(e) { this.patchDraft('color', COLORS[Number(e.detail.value)] || COLORS[0]) },
  pickWarmth(e) { this.patchDraft('warmth', WARMS[Number(e.detail.value)] || WARMS[0]) },
  pickDate(e) { this.patchDraft('purchasedAt', String(e.detail.value || '')) },
  clearDate() { this.patchDraft('purchasedAt', '') },
  preview() {
    if (this.data.photo) wx.previewImage({ urls: [this.data.photo], current: this.data.photo })
  },
  async save() {
    if (!this._alive || this.data.invalid || this.data.saving || this.data.deleting || this.data.choosing || this.data.analyzing) return
    const draft = { ...this.data.draft, name: this.data.draft.name.trim(), style: this.data.draft.style.trim() }
    const selected = this.data.photo
    const existing = this._savedItem
    if (!selected && !draft.name && draft.category === '未分类') {
      this.setData({ error: '拍张照、填个名字或选一下品类，再保存。' })
      return
    }
    this.setData({ saving: true, error: '' })
    let persisted = selected
    let committed = false
    try {
      if (selected && selected !== this._savedPhoto) persisted = await photos.persistPhoto(wx, selected)
      if (!this._alive) return
      const saved = wardrobe.saveGarment(wx, { ...(existing ? { id: existing.id } : {}), ...draft, photo: persisted })
      if (!saved || !saved.id) throw Error('save not confirmed')
      committed = true
      this._savedItem = saved
      const oldPhoto = this._savedPhoto
      this._savedPhoto = persisted
      const normalized = normalizeDraft(saved)
      this.setData({ editing: true, photo: persisted, draft: normalized, ...indices(normalized) })
      if (oldPhoto && oldPhoto !== persisted) photos.removePhoto(wx, oldPhoto).catch(() => {})
      wx.showToast({ title: existing ? '已更新' : '已收进衣橱', icon: 'success' })
      wx.navigateBack({ delta: 1, fail: () => wx.switchTab({ url: '/pages/closet/index' }) })
    } catch (_) {
      if (this._alive) this.setData({ error: '保存失败，页面上的照片和填写内容都还在。可以再试一次。' })
    } finally {
      if (!committed && persisted && persisted !== selected && persisted !== this._savedPhoto) {
        photos.removePhoto(wx, persisted).catch(() => {})
      }
      if (this._alive) this.setData({ saving: false })
    }
  },
  async remove() {
    if (!this._savedItem || this.data.saving || this.data.deleting || this.data.choosing || this.data.analyzing) return
    this.setData({ deleting: true, error: '' })
    try {
      const approved = await ask({
        title: '从衣橱移除？',
        content: '这件衣服和本地照片会一起移除，暂不支持恢复。',
        confirmText: '移除',
        confirmColor: '#85404a',
      })
      if (!approved || !this._alive) return
      if (!wardrobe.deleteGarment(wx, this._savedItem.id)) {
        this.setData({ error: '没有移除成功，请返回衣橱刷新后重试。' })
        return
      }
      if (this._savedPhoto) photos.removePhoto(wx, this._savedPhoto).catch(() => {})
      wx.showToast({ title: '已移除', icon: 'none' })
      wx.navigateBack({ delta: 1, fail: () => wx.switchTab({ url: '/pages/closet/index' }) })
    } catch (_) {
      if (this._alive) this.setData({ error: '暂时没能移除，请稍后重试。' })
    } finally {
      if (this._alive) this.setData({ deleting: false })
    }
  },
  back() { wx.navigateBack({ delta: 1, fail: () => wx.switchTab({ url: '/pages/closet/index' }) }) },
})
