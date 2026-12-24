/** Runs fn for every job; jobs may be appended to `queue` while it runs. */
export const pool = <T>(queue: T[], concurrency: number, fn: (job: T) => Promise<void>) =>
  new Promise<void>((resolve) => {
    let active = 0
    const next = () => {
      if (!queue.length && !active) {
        resolve()
        return
      }
      while (active < concurrency && queue.length) {
        const job = queue.shift()!
        active++
        fn(job)
          .catch(() => {})
          .finally(() => {
            active--
            next()
          })
      }
    }
    next()
  })

export interface Entry {
  path: string
  isFolder?: boolean
  etag?: string
}

/** What a folder held when it had this etag. */
export interface Listing<R> {
  etag: string
  children: R[]
}

/**
 * Lists the folders in `roots` and everything below them. OpenCloud gives a folder a new etag when
 * something in it or anywhere below it changes, so a folder that still has the etag in `known` is
 * not asked for again, and neither is anything below it.
 */
export const walkFolders = <S extends { id: string | number }, R extends Entry>(walk: {
  roots: { space: S; path: string }[]
  list: (space: S, path: string) => Promise<{ resource?: R; children?: R[] }>
  known: Map<string, Listing<R>>
  concurrency: number
  /** whether to go into a folder */
  enter: (folder: R) => boolean
  /** false stops the walk */
  alive: () => boolean
  onFile: (file: R, space: S) => void
  onFolder: () => void
  onError: (space: S, path: string, error: Error) => void
}) => {
  const queue: { space: S; path: string; etag?: string }[] = [...walk.roots]
  return pool(queue, walk.concurrency, async ({ space, path, etag }) => {
    if (!walk.alive()) {
      return
    }
    const key = `${space.id}|${path}`
    const before = walk.known.get(key)
    let children: R[]
    if (etag && before?.etag === etag) {
      children = before.children
    } else {
      try {
        const answer = await walk.list(space, path)
        children = answer.children || []
        if (answer.resource?.etag) {
          walk.known.set(key, { etag: answer.resource.etag, children })
        }
      } catch (e) {
        walk.onError(space, path, e as Error)
        return
      }
    }
    if (!walk.alive()) {
      return
    }
    walk.onFolder()
    for (const child of children) {
      if (!child.isFolder) {
        walk.onFile(child, space)
      } else if (walk.enter(child)) {
        queue.push({ space, path: child.path, etag: child.etag })
      }
    }
  })
}
