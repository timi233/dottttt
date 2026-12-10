const wardrobe = require('../../lib/wardrobe')

const GROUPS = ['全部', '上衣', '下装', '连衣裙', '外套', '鞋履', '配饰', '未分类']
const PALETTE = {
  '黑色': '#30302f', '白色': '#f0ece4', '灰色': '#a5a29d', '米色': '#dac6a9',
  '棕色': '#875c48', '红色': '#ab4f57', '粉色': '#d497ac', '橙色': '#c77f51',
  '黄色': '#d5b861', '绿色': '#75845c', '蓝色': '#728cac', '紫色': '#9b84a2',
}

Page({
  data: { garments: [], total: 0, groups: GROUPS, group: '全部', query: '', failed: false },
  onShow() { this.reload() },
  onPullDownRefresh() { this.reload(); wx.stopPullDownRefresh() },
  reload() {
    try {
      this._all = wardrobe.readGarments(wx).slice().reverse()
      this.setData({ failed: false })
      this.filter()
    } catch (_) {
      this._all = []
      this.setData({ failed: true, garments: [], total: 0 })
    }
  },
  filter() {
    const all = this._all || []
    const query = this.data.query.trim().toLowerCase()
    const group = this.data.group
    const garments = all.filter(item => {
      return (group === '全部' || item.category === group) &&
        (!query || [item.name, item.category, item.color, item.style].join(' ').toLowerCase().includes(query))
    }).map(item => ({
      ...item, swatch: PALETTE[item.color] || '#d8c4b3',
      labels: [item.color, item.style].filter(value => value && value !== '未知').join(' · '),
    }))
    this.setData({ garments, total: all.length })
  },
  onFilter(e) { this.setData({ group: e.currentTarget.dataset.group || '全部' }); this.filter() },
  onSearch(e) { this.setData({ query: e.detail.value || '' }); this.filter() },
  clearFilters() { this.setData({ query: '', group: '全部' }); this.filter() },
  add() { wx.navigateTo({ url: '/pages/garment/index' }) },
  edit(e) {
    const id = e.currentTarget.dataset.id
    if (id) wx.navigateTo({ url: '/pages/garment/index?id=' + encodeURIComponent(id) })
  },
})
