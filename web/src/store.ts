import { computed, inject, markRaw, provide, reactive, ref, shallowRef, toRaw, watch, type InjectionKey, type UnwrapNestedRefs } from 'vue'
import { useClientService, useSpacesStore, useUserStore } from '@opencloud-eu/web-pkg'
import type { Resource, SpaceResource } from '@opencloud-eu/web-client'
import { ApiError, useApi } from './api'
import { batches, buildGroups, compareText, localStamp, NO_DATE_KEY, suggestionsFor, wallClock } from './grouping'
import { pool, walkFolders, type Listing } from './listing'
import { throttle } from './throttle'
import type {
  ApiConfig,
  FileMetadata,
  GeoPoint,
  PhotoItem,
  PickedLocation,
  ScanOptions,
  SelectedFolder,
  UndoRecord,
  UndoStep
} from './types'

const DEFAULT_OPTIONS: ScanOptions = {
  includeVideos: true,
  includeSubfolders: true,
  skipFolders: 'thumbs, encoded-video, .oc-nodes, .Trash, @eaDir',
  fileTimeFallback: false,
  newestFirst: true,
  onlyMissing: false,
  mapProvider: 'google'
}
const METADATA_BATCH = 100
// folders listed at the same time
const LIST_CONCURRENCY = 16
// the groups are built again at most this often (ms) while photos are read or written
const REGROUP_EVERY = 800
// files written at the same time, unless the backend says otherwise (WRITE_CONCURRENCY)
const WRITE_CONCURRENCY = 3
const MAX_WRITE_CONCURRENCY = 12
// changes Undo can take back, the newest last
const MAX_UNDO = 20
// Undo errors that another try won't fix
const FINAL_UNDO_ERRORS = new Set(['changed', 'no-version', 'not-found', 'forbidden', 'bad-request', 'unsupported'])

const extOf = (name: string) => (name.includes('.') ? name.split('.').pop()!.toLowerCase() : '')
const normEtag = (etag?: string) => (etag || '').replace(/^W\//, '').replace(/"/g, '')

const createStore = () => {
  const clientService = useClientService()
  const spacesStore = useSpacesStore()
  const userStore = useUserStore()
  const api = useApi()

  // --- settings, persisted per user -------------------------------------------------------
  const storageKey = () => `photo-locations:${userStore.user?.id || 'anonymous'}`
  let saved: { folders?: SelectedFolder[]; options?: Partial<ScanOptions>; hiddenHints?: string[] } = {}
  try {
    saved = JSON.parse(localStorage.getItem(storageKey()) || '{}')
  } catch {
    saved = {}
  }
  const folders = ref<SelectedFolder[]>(Array.isArray(saved.folders) ? saved.folders : [])
  const options = reactive<ScanOptions>({ ...DEFAULT_OPTIONS, ...(saved.options || {}) })
  // hints hidden for good ("Don't show again"): the backend keeps them per user (config.settings),
  // this browser too, in case the backend can't be reached
  const hiddenHints = reactive(new Set<string>(Array.isArray(saved.hiddenHints) ? saved.hiddenHints : []))
  watch(
    [folders, options, hiddenHints],
    () =>
      localStorage.setItem(
        storageKey(),
        JSON.stringify({ folders: folders.value, options, hiddenHints: [...hiddenHints] })
      ),
    { deep: true }
  )
  const hideHint = (id: string) => {
    hiddenHints.add(id)
    api.saveSettings({ hiddenHints: [...hiddenHints] }).catch(() => {
      // this browser remembers it anyway
    })
  }
  /** hints shown since the page was opened: each at most once */
  const shownHints = new Set<string>()

  // --- backend configuration --------------------------------------------------------------
  const config = ref<ApiConfig | null>(null)
  const configError = ref('')
  const loadConfig = async () => {
    try {
      config.value = await api.config()
      configError.value = ''
      for (const id of config.value.settings?.hiddenHints || []) {
        hiddenHints.add(id)
      }
    } catch (e) {
      configError.value = (e as Error).message
    }
  }

  // --- spaces -------------------------------------------------------------------------------
  const ensureSpaces = async () => {
    if (!spacesStore.spacesInitialized) {
      await spacesStore.loadSpaces({ graphClient: clientService.graphAuthenticated })
    }
  }
  const spaces = computed<SpaceResource[]>(() =>
    spacesStore.spaces.filter(
      (s: SpaceResource) => ['personal', 'project'].includes(s.driveType) && !(s as any).disabled
    )
  )
  const spaceLabel = (s: SpaceResource) => (s.driveType === 'personal' ? 'Personal' : s.name)

  // --- scanned photos -------------------------------------------------------------------------
  const items = shallowRef<PhotoItem[]>([])
  // The groups and counts follow `revision`, not every field of every photo
  const revision = ref(0)
  const regroup = throttle(() => revision.value++, REGROUP_EVERY)
  const scan = reactive({
    running: false,
    phase: '' as '' | 'listing' | 'reading' | 'done' | 'cancelled',
    folders: 0,
    files: 0,
    read: 0,
    total: 0,
    errors: [] as string[]
  })
  let scanRun = 0
  /** folder listings of earlier scans since the page was opened (see walkFolders) */
  const known = new Map<string, Listing<Resource>>()
  // capture time from the file's metadata, kept so the file-time option can be toggled later
  const exifTaken = new WeakMap<PhotoItem, string | null>()

  const applyTakenOption = (item: PhotoItem) => {
    const exif = exifTaken.get(item) ?? null
    item.takenFromFileTime = false
    item.taken = exif
    if (!exif && options.fileTimeFallback && item.mtime) {
      const d = new Date(item.mtime)
      if (!isNaN(d.getTime())) {
        item.taken = localStamp(d)
        item.takenFromFileTime = true
      }
    }
  }
  watch(
    () => options.fileTimeFallback,
    () => {
      items.value.forEach(applyTakenOption)
      regroup.now()
    }
  )

  const applyMetadata = (item: PhotoItem, m: FileMetadata | undefined) => {
    if (!m) {
      item.metaError = 'no answer from the server'
    } else {
      if (m.etag) {
        item.etag = normEtag(m.etag)
      }
      item.offset = m.offset
      item.takenSource = m.takenSource
      item.location = m.location
      item.metaError = m.error && !m.taken && !m.location ? m.error : null
      exifTaken.set(item, m.taken ? wallClock(m.taken, m.utc) : null)
    }
    applyTakenOption(item)
    item.metaLoaded = true
  }

  const makeItem = (r: Resource, space: SpaceResource, ext: string): PhotoItem =>
    reactive({
      fileId: r.fileId || r.id,
      spaceId: space.id,
      path: r.path,
      name: r.name || r.path.split('/').pop() || '',
      ext,
      size: Number(r.size) || 0,
      etag: normEtag(r.etag),
      mtime: r.mdate || '',
      isVideo: (config.value?.videoExtensions || []).includes(ext),
      writable: (r.permissions || 'W').includes('W'),
      resource: markRaw(r),
      space: markRaw(space),
      metaLoaded: false,
      taken: null,
      takenFromFileTime: false,
      offset: null,
      takenSource: null,
      location: null,
      metaError: null,
      status: 'idle',
      statusMessage: ''
    }) as PhotoItem

  const cancelScan = () => {
    scanRun++
    scan.running = false
    scan.phase = 'cancelled'
  }

  const startScan = async () => {
    if (!config.value) {
      await loadConfig()
      if (!config.value) {
        return
      }
    }
    const run = ++scanRun
    const alive = () => run === scanRun
    Object.assign(scan, { running: true, phase: 'listing', folders: 0, files: 0, read: 0, total: 0, errors: [] })
    items.value = []
    selected.clear()
    activeKey.value = null
    await ensureSpaces()

    const byId = new Map(spaces.value.map((s) => [s.id, s]))
    const skip = new Set(
      options.skipFolders
        .split(',')
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean)
    )
    const exts = new Set([
      ...config.value.photoExtensions,
      ...(options.includeVideos ? config.value.videoExtensions : [])
    ])
    const seen = new Set<string>()
    const found: PhotoItem[] = []
    const roots: { space: SpaceResource; path: string }[] = []
    for (const f of folders.value) {
      const space = byId.get(f.spaceId)
      if (space) {
        roots.push({ space, path: f.path })
      } else {
        scan.errors.push(`${f.spaceName}${f.path}: space not found`)
      }
    }

    await walkFolders<SpaceResource, Resource>({
      roots,
      known,
      concurrency: LIST_CONCURRENCY,
      list: (space, path) => clientService.webdav.listFiles(space, { path }, { depth: 1 }),
      enter: (folder) => {
        const name = (folder.name || '').toLowerCase()
        return options.includeSubfolders && !name.startsWith('.') && !skip.has(name)
      },
      alive,
      onFile: (r, space) => {
        const ext = extOf(r.name || '')
        const id = r.fileId || r.id
        if (exts.has(ext) && !seen.has(id)) {
          seen.add(id)
          found.push(makeItem(r, space, ext))
          scan.files++
        }
      },
      onFolder: () => scan.folders++,
      onError: (space, path, e) => scan.errors.push(`${spaceLabel(space)}${path}: ${e.message}`)
    })
    if (!alive()) {
      return
    }

    found.sort((a, b) => compareText(toRaw(a).path, toRaw(b).path))
    items.value = found
    scan.phase = 'reading'
    scan.total = found.length
    await pool(batches(found, METADATA_BATCH), 2, async ({ spaceId, list }) => {
      if (!alive()) {
        return
      }
      try {
        const res = await api.metadata(
          spaceId,
          list.map((i) => ({ fileId: i.fileId, path: i.path, etag: i.etag, size: i.size }))
        )
        if (!alive()) {
          return
        }
        for (const item of list) {
          applyMetadata(item, res.results[item.fileId])
        }
      } catch (e) {
        if (!alive()) {
          return
        }
        scan.errors.push(`reading metadata: ${(e as Error).message}`)
        for (const item of list) {
          item.metaError = (e as Error).message
          item.metaLoaded = true
        }
      }
      scan.read += list.length
      regroup()
    })
    if (alive()) {
      regroup.now()
      scan.running = false
      scan.phase = 'done'
      if (!activeKey.value && visibleGroups.value.length) {
        const first =
          visibleGroups.value.find((g) => !g.noDate && g.located < g.items.length) ||
          visibleGroups.value.find((g) => !g.noDate) ||
          visibleGroups.value[0]
        activate(first.key)
      }
    }
  }

  // --- groups, active group and selection ---------------------------------------------------------
  const groups = computed(() => {
    void revision.value
    return buildGroups(items.value, options.newestFirst)
  })
  /** how many of the scanned photos have a location and a capture date */
  const counts = computed(() => {
    void revision.value
    const all = items.value.map((i) => toRaw(i))
    return { located: all.filter((i) => i.location).length, dated: all.filter((i) => i.taken).length }
  })
  const visibleGroups = computed(() =>
    options.onlyMissing ? groups.value.filter((g) => g.located < g.items.length) : groups.value
  )
  const activeKey = ref<string | null>(null)
  const activeDay = computed(
    () =>
      groups.value.find(
        (g) => activeKey.value === g.key || (!g.noDate && activeKey.value?.startsWith(g.key + 'T'))
      ) || null
  )
  const activeHour = computed(() => activeDay.value?.hours.find((h) => h.key === activeKey.value) || null)
  const activeItems = computed<PhotoItem[]>(() => activeHour.value?.items || activeDay.value?.items || [])
  const activeLabel = computed(() => {
    if (!activeDay.value) {
      return ''
    }
    return activeHour.value ? `${activeDay.value.label}, ${activeHour.value.label}` : activeDay.value.label
  })
  const expanded = reactive(new Set<string>())
  const selected = reactive(new Set<string>())

  const writableExts = computed(() => new Set(config.value?.writableExtensions || []))
  const canWrite = (item: PhotoItem) =>
    item.writable &&
    item.metaLoaded &&
    writableExts.value.has(item.ext) &&
    item.size <= (config.value?.maxWriteBytes || Infinity)

  const activate = (key: string) => {
    activeKey.value = key
    expanded.add(key.slice(0, key === NO_DATE_KEY ? key.length : 10))
    selected.clear()
    for (const item of activeItems.value) {
      if (!item.location && canWrite(item)) {
        selected.add(item.fileId)
      }
    }
  }
  const selectedItems = computed(() => activeItems.value.filter((i) => selected.has(i.fileId)))
  const selectOnly = (filter: (i: PhotoItem) => boolean) => {
    selected.clear()
    activeItems.value.filter(filter).forEach((i) => selected.add(i.fileId))
  }

  const suggestions = computed(() => suggestionsFor(activeDay.value, activeHour.value))

  // --- location to apply ------------------------------------------------------------------------
  const picked = ref<PickedLocation | null>(null)
  const pick = (point: GeoPoint, label: string, source: PickedLocation['source']) => {
    picked.value = { point: { lat: Number(point.lat.toFixed(7)), lon: Number(point.lon.toFixed(7)) }, label, source }
  }

  // --- writing ----------------------------------------------------------------------------------
  const writing = reactive({
    running: false,
    cancelled: false,
    /** 'undo' while Undo puts files back */
    mode: 'write' as 'write' | 'undo',
    total: 0,
    done: 0,
    written: 0,
    skipped: 0,
    failed: 0,
    label: ''
  })

  const writeConcurrency = () =>
    Math.min(Math.max(1, config.value?.writeConcurrency || WRITE_CONCURRENCY), MAX_WRITE_CONCURRENCY)
  /** changes Undo can take back, the newest last */
  const undoStack = ref<UndoRecord[]>([])

  /** Writes `point` into the photos (null: removes their locations). `label` names the place. */
  const apply = async (targets: PhotoItem[], point: GeoPoint | null, overwrite: boolean, label: string) => {
    targets = targets.filter(canWrite)
    if (!targets.length || writing.running) {
      return
    }
    Object.assign(writing, {
      running: true,
      cancelled: false,
      mode: 'write',
      total: targets.length,
      done: 0,
      written: 0,
      skipped: 0,
      failed: 0,
      label
    })
    for (const item of targets) {
      item.status = 'queued'
      item.statusMessage = ''
    }
    const change: UndoRecord = { place: point ? label : '', steps: [] }
    await pool([...targets], writeConcurrency(), async (item) => {
      if (writing.cancelled) {
        item.status = 'idle'
        return
      }
      item.status = 'writing'
      const before = { etag: item.etag, location: item.location }
      try {
        const res = await api.setLocation(
          { spaceId: item.spaceId, fileId: item.fileId, path: item.path, etag: item.etag, size: item.size },
          point ? { latitude: point.lat, longitude: point.lon } : null,
          overwrite
        )
        item.etag = normEtag(res.etag) || item.etag
        // the next write of the file sends its size: the backend reads at most that much
        item.size = res.size || item.size
        item.location = res.metadata ? res.metadata.location : item.location
        item.status = res.status
        item.statusMessage = res.status === 'skipped' ? 'kept its own location' : ''
        if (res.status === 'written' || res.status === 'cleared') {
          writing.written++
          change.steps.push({
            fileId: item.fileId,
            spaceId: item.spaceId,
            path: item.path,
            before: before.etag,
            after: item.etag,
            location: before.location
          })
        } else {
          writing.skipped++
        }
      } catch (e) {
        item.status = 'error'
        item.statusMessage = e instanceof ApiError ? e.message : String(e)
        writing.failed++
      }
      writing.done++
      regroup()
    })
    regroup.now()
    if (change.steps.length) {
      undoStack.value.push(change)
      if (undoStack.value.length > MAX_UNDO) {
        undoStack.value.shift()
      }
    }
    writing.running = false
  }

  /** Takes back the newest change: every file it changed gets the content it had before again. */
  const undo = async () => {
    const change = undoStack.value[undoStack.value.length - 1]
    if (!change || writing.running) {
      return
    }
    undoStack.value.pop()
    Object.assign(writing, {
      running: true,
      cancelled: false,
      mode: 'undo',
      total: change.steps.length,
      done: 0,
      written: 0,
      skipped: 0,
      failed: 0,
      label: change.place
    })
    const byId = new Map(items.value.map((i) => [i.fileId, i]))
    for (const step of change.steps) {
      const item = byId.get(step.fileId)
      if (item) {
        item.status = 'queued'
        item.statusMessage = ''
      }
    }
    // files that are still to do after a stop or an error another try may fix
    const left: UndoStep[] = []
    await pool([...change.steps], writeConcurrency(), async (step) => {
      const item = byId.get(step.fileId)
      if (writing.cancelled) {
        left.push(step)
        if (item) {
          item.status = 'idle'
        }
        return
      }
      if (item) {
        item.status = 'writing'
      }
      try {
        const res = await api.restore({
          spaceId: step.spaceId,
          fileId: step.fileId,
          path: step.path,
          etag: step.after,
          previousEtag: step.before
        })
        const etag = normEtag(res.etag)
        if (etag) {
          // an older change of this file now starts from the content it had after that change
          for (const older of undoStack.value) {
            for (const s of older.steps) {
              if (s.fileId === step.fileId && s.after === step.before) {
                s.after = etag
              }
            }
          }
        }
        if (item) {
          item.etag = etag || item.etag
          item.size = res.size || item.size
          item.location = res.metadata ? res.metadata.location : step.location
          item.status = 'restored'
          item.statusMessage = 'Previous version restored'
        }
        writing.written++
      } catch (e) {
        const err = e instanceof ApiError ? e : new ApiError(String(e), 'error', 0)
        if (item) {
          item.status = 'error'
          item.statusMessage = `Not undone: ${err.message}`
        }
        writing.failed++
        if (!FINAL_UNDO_ERRORS.has(err.code)) {
          left.push(step)
        }
      }
      writing.done++
      regroup()
    })
    regroup.now()
    if (left.length) {
      undoStack.value.push({ place: change.place, steps: left })
    }
    writing.running = false
  }

  const cancelWrites = () => {
    writing.cancelled = true
  }

  return {
    // settings
    folders,
    options,
    // backend
    config,
    configError,
    loadConfig,
    // spaces
    spaces,
    spaceLabel,
    ensureSpaces,
    // scan
    items,
    counts,
    scan,
    startScan,
    cancelScan,
    // groups and selection
    groups,
    visibleGroups,
    activeKey,
    activeDay,
    activeHour,
    activeItems,
    activeLabel,
    expanded,
    selected,
    selectedItems,
    activate,
    selectOnly,
    canWrite,
    suggestions,
    // location
    picked,
    pick,
    // writing
    writing,
    apply,
    cancelWrites,
    undoStack,
    undo,
    // hints
    hiddenHints,
    shownHints,
    hideHint
  }
}

// The store is wrapped in reactive(), so components read `store.items` instead of `store.items.value`.
export type PhotoLocationsStore = UnwrapNestedRefs<ReturnType<typeof createStore>>
const KEY: InjectionKey<PhotoLocationsStore> = Symbol('photo-locations')

export const provideStore = (): PhotoLocationsStore => {
  const store = reactive(createStore()) as PhotoLocationsStore
  provide(KEY, store)
  return store
}

export const useStore = (): PhotoLocationsStore => inject(KEY)!
