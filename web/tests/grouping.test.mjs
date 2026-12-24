import assert from 'node:assert/strict'
import { test } from 'node:test'
import { reactive } from 'vue'
import { batches, buildGroups, firstItems } from '../src/grouping.ts'

const photo = (name, taken, location = null) =>
  reactive({ fileId: name, name, path: `/x/${name}`, taken, location, metaLoaded: true })
const HERE = { lat: 48, lon: 11 }

test('photos are grouped by day and hour, newest day first, in the order they were taken', () => {
  const groups = buildGroups(
    [
      photo('b.jpg', '2024-05-02T09:30:00'),
      photo('late.jpg', '2024-05-02T21:00:00', HERE),
      photo('a.jpg', '2024-05-02T09:30:00'),
      photo('early.jpg', '2024-05-02T09:05:00', HERE),
      photo('new.jpg', '2024-06-01T00:00:00'),
      photo('z.jpg', null),
      photo('undated.jpg', null, HERE)
    ],
    true
  )
  assert.deepEqual(
    groups.map((g) => [g.key, g.located, g.items.map((i) => i.name)]),
    [
      ['2024-06-01', 0, ['new.jpg']],
      ['2024-05-02', 2, ['early.jpg', 'a.jpg', 'b.jpg', 'late.jpg']],
      ['no-date', 1, ['undated.jpg', 'z.jpg']]
    ]
  )
  assert.deepEqual(
    groups[1].hours.map((h) => [h.key, h.located, h.items.length]),
    [
      ['2024-05-02T09', 1, 3],
      ['2024-05-02T21', 1, 1]
    ]
  )
})

test('photos that are not read yet are in no group', () => {
  const waiting = photo('a.jpg', null)
  waiting.metaLoaded = false
  assert.deepEqual(buildGroups([waiting], true), [])
})

test('batches hold one space each and at most the given number of photos', () => {
  const items = ['s1', 's2', 's1', 's1', 's2'].map((spaceId, i) => ({ spaceId, name: String(i) }))
  assert.deepEqual(
    batches(items, 2).map((b) => [b.spaceId, b.list.map((i) => i.name)]),
    [
      ['s1', ['0', '2']],
      ['s1', ['3']],
      ['s2', ['1', '4']]
    ]
  )
})

test('50,000 photos are split into batches without freezing the page', () => {
  const items = Array.from({ length: 50000 }, () => ({ spaceId: 's' }))
  const start = performance.now()
  assert.equal(batches(items, 100).length, 500)
  assert.ok(performance.now() - start < 500, `took ${Math.round(performance.now() - start)} ms`)
})

test('only the first tiles of a large group are shown, section by section', () => {
  const sections = [
    { key: 'a', items: [1, 2, 3] },
    { key: 'b', items: [4, 5] },
    { key: 'c', items: [6] }
  ]
  assert.deepEqual(firstItems(sections, 4), [
    { key: 'a', items: [1, 2, 3], all: [1, 2, 3] },
    { key: 'b', items: [4], all: [4, 5] }
  ])
  assert.equal(firstItems(sections, 100).length, 3)
})
