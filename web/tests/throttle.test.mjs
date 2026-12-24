import assert from 'node:assert/strict'
import { test } from 'node:test'
import { throttle } from '../src/throttle.ts'

test('many calls in a row run once at the start and once at the end', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  let runs = 0
  const soon = throttle(() => runs++, 800)
  for (let i = 0; i < 50; i++) {
    soon()
    t.mock.timers.tick(10)
  }
  assert.equal(runs, 1)
  t.mock.timers.tick(800)
  assert.equal(runs, 2)
  t.mock.timers.tick(5000)
  assert.equal(runs, 2)
})

test('now() runs at once and drops the call that was waiting', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  let runs = 0
  const soon = throttle(() => runs++, 800)
  soon()
  soon()
  soon.now()
  assert.equal(runs, 2)
  t.mock.timers.tick(5000)
  assert.equal(runs, 2)
})
