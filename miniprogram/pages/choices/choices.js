'use strict'
const { createChoiceStore, drawChoice } = require('../../lib/choices')

const CONTEXT_KEY = 'tomorrow-wardrobe:choice-context:v1'
const COPY = {
  food: {
    title: '吃什么', eyebrow: '食物清单 / FOOD', contextTitle: '在哪儿吃？',
    lead: '从你吃过、觉得好吃的记录里抽。',
    scopeLabel: '商场', scopePlaceholder: '如：万象城', resultTitle: '这次吃它',
    empty: '这个范围还没有好吃的记录。吃过满意的，下次记录进来。',
    track: '记一次吃过的', edit: '修改吃过的记录', venue: '餐厅', detail: '菜品或想点的餐食',
    venuePlaceholder: '餐厅名字', detailPlaceholder: '如：椒麻鸡', liked: '好吃', disliked: '不好吃',
    quickPlaceholder: '济南｜万象城｜餐厅｜菜名',
    quickHelp: '用「｜」隔开城市、商场、餐厅和吃的东西。只建议填表，不替你保存。',
    pool: '好吃才进抽取池', single: '这个范围只有这一条好评。',
  },
  play: {
    title: '去哪玩', eyebrow: '玩乐清单 / OUTINGS', contextTitle: '去哪片玩？',
    lead: '从你去过、觉得好玩的地点里抽。',
    scopeLabel: '区县（选填）', scopePlaceholder: '不填就是全城', resultTitle: '这次去这里',
    empty: '这个范围还没有好玩的记录。去过满意的，下次记录进来。',
    track: '记一次去过的', edit: '修改去过的记录', venue: '地点', detail: '备注（选填）',
    venuePlaceholder: '如：趵突泉', detailPlaceholder: '如：周末早上人少',
    liked: '好玩', disliked: '不好玩', quickPlaceholder: '济南｜历下区｜地点｜备注',
    quickHelp: '用「｜」隔开城市、区县、地点，备注可省。只建议填表，不替你保存。',
    pool: '好玩才进抽取池', single: '这个范围只有这一条好评。',
  },
}
const LIMITS = { city: 60, mall: 80, district: 60, venue: 80, detail: 140 }
const FIELDS = Object.keys(LIMITS)
const INITIAL_CONTEXT = { city: '', mall: '', district: '' }
const INITIAL_FORM = { id: '', ...INITIAL_CONTEXT, venue: '', detail: '', rating: '', visitedAt: '' }
const SHOWN = 16

function clean(value, max = 200) {
  return typeof value === 'string' ? value.replace(/[\u0000-\u001f\u007f]/g, ' ').trim().slice(0, max) : ''
}

function fromUrl(value, limit) {
  if (typeof value !== 'string') return ''
  let decoded = value
  if (/%[0-9a-f]{2}/i.test(value)) {
    try { decoded = decodeURIComponent(value) } catch (_) {}
  }
  return clean(decoded, limit)
}

function contextOf(value) {
  const row = value || {}
  return {
    city: clean(row.city, LIMITS.city),
    mall: clean(row.mall, LIMITS.mall),
    district: clean(row.district, LIMITS.district),
  }
}

function keyOf(value) {
  let text = clean(value)
  if (typeof text.normalize === 'function') text = text.normalize('NFKC')
  return text.toLowerCase().replace(/\s+/g, '')
}

function localDate(value) {
  if (value === '' || value === undefined || value === null) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  const pad = x => x < 10 ? '0' + x : String(x)
  return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate())
}

function asDateInput(value) {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : localDate(value)
}

function userError(error, fallback) {
  const known = error && typeof error.message === 'string' && error.message
  return known && /[\u3400-\u9fff]/.test(known) ? clean(known, 100) : fallback
}

function cityKey(value) {
  const key = keyOf(value)
  return /^[\u3400-\u9fff]{2,}市$/.test(key) ? key.slice(0,-1) : key
}

function kindOf(value) { return value === 'play' ? 'play' : 'food' }
function secondKey(kind) { return kind === 'food' ? 'mall' : 'district' }
function extraKey(kind) { return kind === 'food' ? 'district' : 'mall' }
function rowLabels(row) {
  return [row.city, row.district, row.mall].filter(Boolean).join(' · ')
}

function displayRow(row, strings) {
  return {
    ...row, labels: rowLabels(row), dateText: localDate(row.visitedAt),
    ratingText: row.rating === 'liked' ? strings.liked : strings.disliked,
  }
}

function uniqueSuggestions(entries, field) {
  const seen = new Set()
  return entries.map(row => clean(row[field], LIMITS[field])).filter(value => {
    const key = field === 'city' ? cityKey(value) : keyOf(value)
    if (!key || seen.has(key)) return false
    seen.add(key)
    return true
  }).slice(0, 6)
}

function quickFields(kind, text, draft) {
  const parts = clean(text).split(/[｜|]/).map(value => value.trim())
  if (parts.some(value => !value) || parts.length < 2 || parts.length > 4) return null
  let next
  if (kind === 'food') {
    if (parts.length === 4) next = { city: parts[0], mall: parts[1], venue: parts[2], detail: parts[3] }
    if (parts.length === 3 && draft.city) next = { mall: parts[0], venue: parts[1], detail: parts[2] }
    if (parts.length === 2 && draft.city && draft.mall) next = { venue: parts[0], detail: parts[1] }
  } else {
    if (parts.length === 4) next = { city: parts[0], district: parts[1], venue: parts[2], detail: parts[3] }
    if (parts.length === 3) next = { city: parts[0], district: parts[1], venue: parts[2] }
    if (parts.length === 2 && draft.city) next = { district: parts[0], venue: parts[1] }
  }
  if (!next) return null
  for (const field of Object.keys(next)) {
    if (next[field].length > LIMITS[field]) return null
    // Explicit suggestions cannot overwrite something already filled.
    if (draft[field] && keyOf(draft[field]) !== keyOf(next[field])) return { conflict: true }
  }
  return { fields: next, summary: [next.city || draft.city, next.mall || draft.mall, next.district || draft.district,
    next.venue || draft.venue, next.detail || draft.detail].filter(Boolean).join(' · ') }
}

Page({
  data: {
    kind: 'food', copy: COPY.food, context: INITIAL_CONTEXT, scope: '',
    citySuggestions: [], scopeSuggestions: [], ready: false, contextNote: '',
    result: null, drawMessage: '', error: '', storageError: false,
    entriesCount: 0, likedCount: 0, history: [], moreHistory: false,
    formOpen: false, formExtra: false, form: INITIAL_FORM, formError: '', quick: '', suggestion: null, quickUndo: false,
    saving: false, deleting: '', historyUndo: '', flash: '',
  },

  onLoad(options = {}) {
    this._store = createChoiceStore(wx)
    this._contexts = {}
    try {
      const saved = wx.getStorageSync(CONTEXT_KEY)
      if (saved && typeof saved === 'object') {
        this._contexts = { food: contextOf(saved.food), play: contextOf(saved.play) }
      }
    } catch (_) {}
    const kind = kindOf(options.kind)
    const next = contextOf(this._contexts[kind])
    const incomingCity = fromUrl(options.city, LIMITS.city)
    if (incomingCity && cityKey(incomingCity) !== cityKey(next.city)) {
      next.mall = ''
      next.district = ''
    }
    if (incomingCity) next.city = incomingCity
    for (const field of ['mall', 'district']) {
      const incoming = fromUrl(options[field], LIMITS[field])
      if (incoming) next[field] = incoming
    }
    this.resetKind(kind, next)
  },

  onShow() { if (this._store) this.reload() },

  resetKind(kind, context) {
    this._shown = SHOWN
    this._undoQuick = null
    this._undoRating = null
    this.setData({
      kind, copy: COPY[kind], context, result: null, drawMessage: '', error: '',
      formOpen: false, formExtra: false, form: { ...INITIAL_FORM, ...context }, formError: '', quick: '', suggestion: null,
      quickUndo: false, historyUndo: '', flash: '', contextNote: '',
    })
    try { wx.setNavigationBarTitle({ title: COPY[kind].title }) } catch (_) {}
    this.reload()
  },

  switchKind(e) {
    const incoming = e.currentTarget.dataset.kind
    if (!COPY[incoming] || this.data.kind === incoming || this.data.deleting) return
    this._contexts[this.data.kind] = contextOf(this.data.context)
    this.resetKind(incoming, contextOf(this._contexts[incoming]))
  },

  reload() {
    let entries
    try { entries = this._store.list(this.data.kind) } catch (error) {
      this._entries = []
      this.setData({
        storageError: true, error: userError(error, '暂未读到历史。现有记录不会被清空。'),
        history: [], citySuggestions: [], scopeSuggestions: [], entriesCount: 0, likedCount: 0,
        moreHistory: false, result: null,
      })
      return
    }
    this._entries = entries
    const result = this.data.result
    const current = result && entries.find(row => row.id === result.id && row.rating === 'liked')
    this.setData({
      history: entries.slice(0,this._shown).map(row => displayRow(row,this.data.copy)),
      entriesCount: entries.length,
      likedCount: entries.filter(row => row.rating === 'liked').length,
      moreHistory: entries.length > this._shown,
      result: current ? displayRow(current, this.data.copy) : null,
      storageError: false,
      error: '',
    })
    this.refreshPicks()
  },

  refreshPicks() {
    const { kind, context } = this.data
    const city = clean(context.city)
    const scope = clean(context[secondKey(kind)])
    const entries = this._entries || []
    const inCity = city ? entries.filter(row => cityKey(row.city) === cityKey(city)) : []
    this.setData({
      scope, ready: Boolean(city && (kind === 'play' || scope)),
      citySuggestions: uniqueSuggestions(entries,'city'),
      scopeSuggestions: uniqueSuggestions(inCity,secondKey(kind)),
    })
  },

  onContext(e) {
    const field = e.currentTarget.dataset.field === 'scope' ? secondKey(this.data.kind) : 'city'
    const value = (e.detail && typeof e.detail.value === 'string') ? e.detail.value.slice(0,LIMITS[field]) : ''
    this.setContext(field, value)
  },

  tapContext(e) {
    const { field, value } = e.currentTarget.dataset
    if (typeof value !== 'string') return
    this.setContext(field === 'scope' ? secondKey(this.data.kind) : 'city',value)
  },

  setContext(field,value) {
    const previous = this.data.context
    const context = { ...previous,[field]:value }
    if (field === 'city' && cityKey(previous.city) && cityKey(previous.city) !== cityKey(value)) {
      context.mall = ''; context.district = ''
    }
    this.setData({ context,result:null,drawMessage:'',contextNote:'' })
    this.refreshPicks()
  },

  rememberContext() {
    this._contexts[this.data.kind] = contextOf(this.data.context)
    try {
      wx.setStorageSync(CONTEXT_KEY, this._contexts)
      this.setData({ contextNote: '范围已记在这台设备' })
    } catch (_) {
      this.setData({ contextNote: '本次范围可用，但没能记到下次。' })
    }
  },

  draw() {
    if (!this.data.ready || this.data.storageError) return
    const { kind, result, copy } = this.data
    const context = contextOf(this.data.context)
    this.rememberContext()
    let selected
    try {
      this._entries = this._store.list(kind)
      selected = drawChoice(this._entries, { kind,...context,excludeId: result ? result.id : undefined })
    } catch (error) {
      this.setData({ result:null,drawMessage:userError(error,'暂时没抽到，过一会儿再试。') })
      return
    }
    this.setData({
      context,
      result: selected ? displayRow(selected,copy) : null,
      drawMessage: selected ? (result && selected.id === result.id ? copy.single : '') : copy.empty,
    })
  },

  showHistory() { this.jump('#choice-history') },

  more() { this._shown += SHOWN; this.reload() },

  jump(selector) {
    if (typeof wx.pageScrollTo === 'function') wx.pageScrollTo({ selector, duration: 220 })
  },

  openForm() {
    if (this.data.storageError) return
    this._undoQuick = null
    const context = contextOf(this.data.context)
    this.setData({
      formOpen:true,formExtra:Boolean(context[extraKey(this.data.kind)]),form:{...INITIAL_FORM,...context},
      quick:'',suggestion:null,quickUndo:false,formError:'',
    },() => this.jump('#choice-entry'))
  },

  closeForm() {
    this._undoQuick = null
    this.setData({formOpen:false,formExtra:false,quick:'',suggestion:null,quickUndo:false,formError:''})
  },

  edit(e) {
    const id = e.currentTarget.dataset.id
    const row = (this._entries || []).find(entry => entry.id === id)
    if (!row) return
    this._undoQuick = null
    this.setData({
      formOpen:true,formExtra:Boolean(row[extraKey(this.data.kind)]),form:{...INITIAL_FORM,...row,visitedAt:asDateInput(row.visitedAt)},
      quick:'',suggestion:null,quickUndo:false,formError:'',
    },() => this.jump('#choice-entry'))
  },

  onField(e) {
    const { field } = e.currentTarget.dataset
    if (!FIELDS.includes(field)) return
    const value = typeof e.detail.value === 'string' ? e.detail.value.slice(0,LIMITS[field]) : ''
    const current = this.data.form
    const form = {...current,[field]:value}
    const leftCity = field === 'city' && cityKey(current.city) && cityKey(current.city) !== cityKey(value)
    if (leftCity) {
      form.mall = ''
      form.district = ''
    }
    this.setData({form,suggestion:null,formError:''})
  },

  showExtra() { this.setData({formExtra:true}) },

  onDate(e) { this.setData({form:{...this.data.form,visitedAt:e.detail.value || ''},formError:''}) },

  chooseRating(e) {
    const value = e.currentTarget.dataset.value
    if (value === 'liked' || value === 'disliked') {
      this.setData({form:{...this.data.form,rating:value},formError:''})
    }
  },

  onQuick(e) { this.setData({quick:e.detail.value,suggestion:null,formError:''}) },

  prepareQuick() {
    const suggestion = quickFields(this.data.kind,this.data.quick,this.data.form)
    if (!suggestion || suggestion.conflict) {
      this.setData({
        suggestion:null, formError: suggestion ? '这句与已有字段不一致，没覆盖。改现有字段，或者把那一项留空再试。'
          : '没看懂分隔格式；按示例用「｜」隔开，或直接填下方字段。',
      })
      return
    }
    this.setData({suggestion,formError:''})
  },

  acceptQuick() {
    const suggestion = this.data.suggestion
    if (!suggestion || !suggestion.fields) return
    const old = this.data.form
    const update = {...old}
    const after = {}
    const before = {}
    for (const key of Object.keys(suggestion.fields)) {
      if (!clean(old[key])) {
        before[key] = old[key]; after[key] = suggestion.fields[key]; update[key] = after[key]
      }
    }
    this._undoQuick = {before,after}
    this.setData({form:update,suggestion:null,quickUndo:Boolean(Object.keys(after).length),formError:''})
  },

  undoQuickFill() {
    const snapshot = this._undoQuick
    if (!snapshot) return
    const form = {...this.data.form}
    for (const key of Object.keys(snapshot.after)) {
      if (form[key] === snapshot.after[key]) form[key] = snapshot.before[key]
    }
    this._undoQuick = null
    this.setData({form,suggestion:null,quickUndo:false})
  },

  save() {
    if (!this.data.formOpen || this.data.saving || this.data.storageError) return
    const { kind, form } = this.data
    if (!form.rating) {
      this.setData({formError:'选一下你的评价再保存。'})
      return
    }
    const draft = { ...form,...contextOf(form),kind,venue:clean(form.venue,LIMITS.venue),detail:clean(form.detail,LIMITS.detail) }
    if (!draft.id) delete draft.id
    if (!draft.visitedAt) delete draft.visitedAt
    this.setData({saving:true,formError:''})
    try {
      this._store.save(draft)
      this._undoQuick = null
      this.setData({
        formOpen:false,formExtra:false,quick:'',quickUndo:false,suggestion:null,result:null,drawMessage:'',
        flash: form.rating === 'liked' ? '已记到历史，也加入喜欢池。' : '已记到历史，不会抽中这条差评。',
      },() => this.jump('#choice-history'))
      this.reload()
    } catch (error) {
      this.setData({formError:userError(error,'没能保存，你填的内容还在。')})
    } finally { this.setData({saving:false}) }
  },

  changeRating(e) {
    const id = e.currentTarget.dataset.id
    const row = (this._entries || []).find(entry => entry.id === id)
    if (!row || this.data.storageError) return
    const rating = row.rating === 'liked' ? 'disliked' : 'liked'
    try {
      this._store.save({...row,rating})
      this._undoRating = {id,old:row.rating,after:rating,kind:row.kind}
      this.setData({result:null,drawMessage:''})
      this.reload()
      this.setData({historyUndo:'评价已改为「'+(rating === 'liked' ? this.data.copy.liked : this.data.copy.disliked)+'」。',flash:''})
    } catch (error) { this.setData({flash:userError(error,'暂时没能改评价。')}) }
  },

  undoRating() {
    const token = this._undoRating
    if (!token || token.kind !== this.data.kind) return
    const row = (this._entries || []).find(entry => entry.id === token.id)
    if (!row || row.rating !== token.after) {
      this._undoRating = null
      this.setData({historyUndo:'',flash:'记录已变化，没有覆盖后来修改。'})
      return
    }
    try {
      this._store.save({...row,rating:token.old})
      this.setData({result:null,drawMessage:''})
      this.reload()
      this._undoRating = null
      this.setData({historyUndo:'',flash:'已撤销这次评价修改。'})
    } catch (error) { this.setData({flash:userError(error,'暂时没能撤销。')}) }
  },

  remove(e) {
    if (this.data.deleting) return
    const id = e.currentTarget.dataset.id
    const row = (this._entries || []).find(entry => entry.id === id)
    if (!row) return
    this.setData({deleting:id})
    const finish = () => this.setData({deleting:''})
    wx.showModal({
      title:'移除这条记录？',content:'它会从当前设备的历史与抽取池移除。',confirmText:'移除',
      success:answer => {
        if (!answer.confirm) return
        try {
          if (!this._store.remove(id)) { this.setData({flash:'记录已不在历史，可以刷新查看。'}); return }
          if (this._undoRating && this._undoRating.id === id) {
            this._undoRating = null; this.setData({historyUndo:''})
          }
          if (this.data.formOpen && this.data.form.id === id) this.closeForm()
          this.setData({result:null,drawMessage:''})
          this.reload()
          this.setData({flash:'已移除这条记录。'})
        } catch (error) { this.setData({flash:userError(error,'暂时没能移除。')}) }
      },
      complete:finish,
    })
  },
})
