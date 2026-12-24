import assert from 'node:assert/strict'
import { test } from 'node:test'
import { walkFolders } from '../src/listing.ts'

const space = { id: 'space' }
const folder = (path, etag) => ({ path, name: path.split('/').pop(), isFolder: true, etag })
const file = (path) => ({ path, name: path.split('/').pop(), isFolder: false, etag: 'f' })

/** A small tree; `asked` holds the folders the server was asked for. */
const server = () => {
  const tree = {
    '/p': { etag: 'p1', children: [folder('/p/a', 'a1'), folder('/p/b', 'b1'), file('/p/0.jpg')] },
    '/p/a': { etag: 'a1', children: [folder('/p/a/x', 'x1'), file('/p/a/1.jpg')] },
    '/p/a/x': { etag: 'x1', children: [file('/p/a/x/2.jpg')] },
    '/p/b': { etag: 'b1', children: [file('/p/b/3.jpg')] }
  }
  const asked = []
  const list = async (_space, path) => {
    asked.push(path)
    if (!tree[path]) {
      throw new Error('gone')
    }
    return { resource: folder(path, tree[path].etag), children: tree[path].children }
  }
  return { tree, asked, list }
}
const walk = async (s, known, more = {}) => {
  const files = []
  const errors = []
  await walkFolders({
    roots: [{ space, path: '/p' }], list: s.list, known, concurrency: 3, enter: () => true, alive: () => true,
    onFile: (f) => files.push(f.path), onFolder: () => {}, onError: (_space, path) => errors.push(path), ...more
  })
  return { files: files.sort(), errors }
}
const ALL = ['/p/0.jpg', '/p/a/1.jpg', '/p/a/x/2.jpg', '/p/b/3.jpg']

test('every folder of the tree is listed once', async () => {
  const s = server()
  assert.deepEqual((await walk(s, new Map())).files, ALL)
  assert.deepEqual(s.asked.sort(), ['/p', '/p/a', '/p/a/x', '/p/b'])
})

test('a second walk asks only for the top folder when nothing changed', async () => {
  const s = server()
  const known = new Map()
  await walk(s, known)
  s.asked.length = 0
  assert.deepEqual((await walk(s, known)).files, ALL)
  assert.deepEqual(s.asked, ['/p'])
})

test('a second walk asks for the folders on the way to a change, and only those', async () => {
  const s = server()
  const known = new Map()
  await walk(s, known)
  s.asked.length = 0
  // a new photo in /p/a/x: its folder and all folders above it get a new etag
  s.tree['/p/a/x'] = { etag: 'x2', children: [file('/p/a/x/2.jpg'), file('/p/a/x/new.jpg')] }
  s.tree['/p/a'] = { etag: 'a2', children: [folder('/p/a/x', 'x2'), file('/p/a/1.jpg')] }
  s.tree['/p'] = { etag: 'p2', children: [folder('/p/a', 'a2'), folder('/p/b', 'b1'), file('/p/0.jpg')] }
  assert.deepEqual((await walk(s, known)).files, [...ALL, '/p/a/x/new.jpg'].sort())
  assert.deepEqual(s.asked, ['/p', '/p/a', '/p/a/x'])
})

test('folders the caller does not want are not entered', async () => {
  const s = server()
  assert.deepEqual((await walk(s, new Map(), { enter: (f) => f.name !== 'a' })).files, ['/p/0.jpg', '/p/b/3.jpg'])
  assert.deepEqual(s.asked.sort(), ['/p', '/p/b'])
})

test('a folder that cannot be listed is reported and the others are still read', async () => {
  const s = server()
  delete s.tree['/p/a']
  assert.deepEqual(await walk(s, new Map()), { files: ['/p/0.jpg', '/p/b/3.jpg'], errors: ['/p/a'] })
})

test('a stopped walk asks for nothing more', async () => {
  const s = server()
  let on = true
  await walk(s, new Map(), { concurrency: 1, alive: () => on, onFolder: () => (on = false) })
  assert.deepEqual(s.asked, ['/p'])
})

test('an answer that comes after the stop counts for nothing', async () => {
  const s = server()
  let on = true
  let folders = 0
  const list = async (...args) => {
    const answer = await s.list(...args)
    on = false // stopped while the server was answering
    return answer
  }
  const { files } = await walk(s, new Map(), { list, alive: () => on, onFolder: () => folders++ })
  assert.deepEqual([files, folders], [[], 0])
})
