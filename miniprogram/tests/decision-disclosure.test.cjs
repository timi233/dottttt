'use strict'
const { strict: assert } = require('node:assert')
const { test } = require('node:test')
const { readFileSync } = require('node:fs')
const { createRequire } = require('node:module')
const { resolve } = require('node:path')
const vm = require('node:vm')

const src = resolve(__dirname, '../pages/tomorrow/index.js')
function fixture() {
  let spec
  const scrolls = []
  const wx = { getStorageSync() {}, pageScrollTo({ selector }) { scrolls.push([selector, page.data.panelView]) } }
  vm.runInNewContext(readFileSync(src, 'utf8'), { Page(value) { spec = value }, require: createRequire(src), wx })
  const page = { ...spec, data: structuredClone(spec.data),
    setData(values, afterRender) { Object.assign(this.data, values); afterRender?.() } }
  page.onLoad()
  return { page, scrolls }
}
const tap = dataset => ({ currentTarget: { dataset } })

test('home renders no detail by default and only opens one detail before scrolling', () => {
  const { page, scrolls } = fixture()
  assert.equal(page.data.panelView, '')
  assert.equal(page.data.cityPanel, false)
  page.showOutfit()
  assert.deepEqual(scrolls.at(-1), ['#outfit-entry', 'outfit'])
  page.showPlanner()
  assert.deepEqual(scrolls.at(-1), ['#plan-entry', 'planner'])
  page.openCityPicker()
  assert.equal(page.data.cityPanel, true)
  assert.deepEqual(scrolls.at(-1), ['#city-panel', 'weather'])
  page.toggleDetail(tap({ view: 'weather' }))
  assert.equal(page.data.cityPanel, false)
  assert.deepEqual(scrolls.at(-1), ['#decision-top', ''])
  const count = scrolls.length
  page.toggleDetail(tap({ view: 'constructor' }))
  assert.equal(scrolls.length, count)
})

test('one-sentence context stays optional and forced open never closes it', () => {
  const { page, scrolls } = fixture()
  assert.equal(page.data.editingContext, false)
  page.toggleDayContext()
  assert.equal(page.data.editingContext, true)
  page.toggleDayContext(tap({ open: 'true' }))
  assert.equal(page.data.editingContext, true)
  assert.deepEqual(scrolls.at(-1), ['#decision-top', ''])
  page.toggleDayContext()
  assert.equal(page.data.editingContext, false)
  assert.equal(page.data.dayProofOpen, false)
  page.toggleDayProof()
  assert.equal(page.data.dayProofOpen, true)
})
