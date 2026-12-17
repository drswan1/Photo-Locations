<template>
  <section class="pl-panel">
    <div v-if="store.config?.googleMapsApiKey" class="pl-map-switch" :title="googleFailed">
      <span :class="usingOsm ? 'pl-muted' : 'pl-map-switch-on'" aria-hidden="true" @click="chooseMap('google')">Google Maps</span>
      <oc-switch
        :checked="usingOsm"
        label="Use OpenStreetMap instead of Google Maps"
        :disabled="switching || !provider || !!googleFailed"
        @update:checked="(osm: boolean) => chooseMap(osm ? 'osm' : 'google')"
      />
      <span :class="usingOsm ? 'pl-map-switch-on' : 'pl-muted'" aria-hidden="true" @click="chooseMap('osm')">OpenStreetMap</span>
    </div>
    <div class="pl-search">
      <div v-show="provider?.kind === 'google'" ref="googleSearchEl" class="pl-google-search" />
      <form v-if="provider?.kind === 'osm'" class="pl-osm-search" @submit.prevent="runSearch">
        <input v-model="query" type="search" placeholder="Search an address or place…" aria-label="Search an address or place" />
        <oc-button type="button" size="small" appearance="filled" :disabled="!query.trim() || searching" @click="runSearch">
          Search
        </oc-button>
      </form>
      <ul v-if="results.length" class="pl-results">
        <li v-for="(r, i) in results" :key="i">
          <button @click="useResult(r)">{{ r.label }}</button>
        </li>
      </ul>
      <p v-if="searchMessage" class="pl-muted pl-small">{{ searchMessage }}</p>
    </div>

    <div class="pl-map-wrap">
      <div ref="mapEl" class="pl-map" />
      <div v-if="mapError" class="pl-map-error">{{ mapError }}</div>
    </div>
    <p v-if="mapNotice" class="pl-small pl-muted">{{ mapNotice }}</p>

    <div class="pl-card">
      <template v-if="store.picked">
        <div class="pl-picked-title">
          <span class="pl-pin-dot" />
          <strong>{{ store.picked.label || 'Point on the map' }}</strong>
        </div>
        <div class="pl-muted pl-small">
          {{ formatPoint(store.picked.point) }}
          <button class="pl-link" @click="store.picked = null">clear</button>
        </div>
      </template>
      <p v-else class="pl-muted pl-small">
        <template v-if="provider?.searchSetsPin">
          Search for a place, click on the map or use a suggestion to choose the location to write.
        </template>
        <template v-else>
          Click on the map or use a suggestion to choose the location to write. Search for a place to find it on the map.
        </template>
        Drag the red pin to fine-tune it.
      </p>
    </div>

    <div v-if="store.activeDay" class="pl-card">
      <h3>Suggestions</h3>
      <p v-if="!store.suggestions.length" class="pl-muted pl-small">
        No photo of this {{ store.activeHour ? 'hour or day' : 'day' }} has a location yet.
      </p>
      <div v-for="s in store.suggestions" :key="s.id" class="pl-suggestion">
        <button class="pl-suggestion-text" title="Show on the map" @click="useSuggestion(s)">
          <strong>{{ s.count }} photo{{ s.count === 1 ? '' : 's' }} {{ s.scope === 'hour' ? 'this hour' : 'this day' }}</strong>
          <span class="pl-muted pl-gap">{{ timeRange(s) }}</span>
          <span class="pl-muted pl-small pl-block">{{ addresses[s.id] || formatPoint(s.point) }}</span>
        </button>
        <div class="pl-suggestion-actions">
          <oc-button size="small" appearance="outline" title="Use this location for the selected photos" @click="useSuggestion(s)">
            Use
          </oc-button>
          <oc-button
            v-if="missing(s.scope).length"
            size="small"
            appearance="filled"
            :title="`Write this location into the ${missing(s.scope).length} photos of the ${s.scope} without a location`"
            :disabled="store.writing.running"
            @click="write(missing(s.scope), s.point, false, addresses[s.id] || formatPoint(s.point))"
          >
            Apply to {{ missing(s.scope).length }}
          </oc-button>
        </div>
      </div>
      <p v-if="store.suggestions.length" class="pl-muted pl-small">
        “Apply” writes the location into the photos of that {{ store.activeHour ? 'hour (or day)' : 'day' }} that have none,
        “Use” picks it for the selected photos.
      </p>
    </div>

    <div v-if="store.activeDay" class="pl-card">
      <h3>Selected photos</h3>
      <label class="pl-check-row">
        <input v-model="overwrite" type="checkbox" />
        Also replace locations photos already have
      </label>
      <div class="pl-write-row">
        <div class="pl-buttons">
          <oc-button
            appearance="filled"
            :disabled="!store.picked || !targets.length || store.writing.running"
            @click="write(targets, store.picked!.point, overwrite, store.picked!.label || formatPoint(store.picked!.point))"
          >
            Write location to {{ targets.length }} photo{{ targets.length === 1 ? '' : 's' }}
          </oc-button>
          <oc-button
            appearance="outline"
            :disabled="!lastChange || store.writing.running"
            :title="undoTitle"
            :aria-label="undoTitle"
            @click="store.undo()"
          >
            <oc-icon name="arrow-go-back" fill-type="line" size="small" />
            Undo
          </oc-button>
          <oc-button appearance="outline" :disabled="!withLocation.length || store.writing.running" @click="clear(withLocation)">
            Remove location ({{ withLocation.length }})
          </oc-button>
        </div>
        <div v-if="hint" ref="hintEl" class="pl-hint" role="dialog" aria-labelledby="pl-hint-title">
          <p id="pl-hint-title" class="pl-hint-title">
            <oc-icon name="information" fill-type="line" size="small" />
            Photo Locations changes the photo files
          </p>
          <p>
            OpenCloud keeps the previous version of each photo that changes (about {{ formatBytes(hint.bytes) }}
            {{ hint.count === 1 ? 'for this photo' : `for these ${hint.count} photos` }}). <strong>Undo</strong> puts them back,
            and in Files each photo's <strong>Versions</strong> panel has them too.
          </p>
          <div class="pl-buttons">
            <oc-button size="small" appearance="filled" @click="hint = null">Got it</oc-button>
            <oc-button size="small" appearance="outline" @click="hideHintForGood">Don't show again</oc-button>
          </div>
        </div>
      </div>
      <p v-if="skippedCount" class="pl-muted pl-small">
        {{ skippedCount }} selected photo{{ skippedCount === 1 ? '' : 's' }} already {{ skippedCount === 1 ? 'has' : 'have' }} a location and will be kept.
      </p>

      <div v-if="store.writing.total" class="pl-progress">
        <div class="pl-progress-bar"><span :style="{ width: `${(100 * store.writing.done) / store.writing.total}%` }" /></div>
        <p v-if="store.writing.mode === 'undo'" class="pl-small">
          <template v-if="store.writing.running">Undoing {{ store.writing.done }} / {{ store.writing.total }}…</template>
          <template v-else>
            Undone: {{ store.writing.written }} photo{{ store.writing.written === 1 ? '' : 's' }} back to the previous
            version</template><template v-if="store.writing.failed">, <span class="pl-error">{{ store.writing.failed }} failed</span></template>
          <button v-if="store.writing.running" class="pl-link" @click="store.cancelWrites()">stop</button>
        </p>
        <p v-else class="pl-small">
          <template v-if="store.writing.running">Writing {{ store.writing.done }} / {{ store.writing.total }}…</template>
          <template v-else>Done: {{ store.writing.total }} photo{{ store.writing.total === 1 ? '' : 's' }}.</template>
          {{ store.writing.written }} changed<template v-if="store.writing.skipped">, {{ store.writing.skipped }} unchanged</template><template v-if="store.writing.failed">, <span class="pl-error">{{ store.writing.failed }} failed</span></template>
          <button v-if="store.writing.running" class="pl-link" @click="store.cancelWrites()">stop</button>
        </p>
        <ul v-if="failures.length" class="pl-failures pl-small">
          <li v-for="f in failures" :key="f.fileId"><strong>{{ f.name }}</strong>: {{ f.statusMessage }}</li>
        </ul>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { useStore } from '../store'
import { formatBytes, formatPoint } from '../grouping'
import type { MapProvider, MapView, SearchResult } from '../map/types'
import type { GeoPoint, PhotoItem, Suggestion } from '../types'

const store = useStore()
const mapEl = ref<HTMLElement>()
const googleSearchEl = ref<HTMLElement>()
const provider = shallowRef<MapProvider | null>(null)
const mapError = ref('')
const mapNotice = ref('')
const query = ref('')
const results = ref<SearchResult[]>([])
const searching = ref(false)
const searchMessage = ref('')
const addresses = reactive<Record<string, string>>({})
const overwrite = ref(false)
const switching = ref(false)
/** why Google Maps can't be used right now (the switch is then disabled) */
const googleFailed = ref('')
const usingOsm = computed(() => provider.value?.kind === 'osm')
let resizeObserver: ResizeObserver | null = null

// --- what the buttons act on ---------------------------------------------------------------
const targets = computed(() =>
  store.selectedItems.filter((i) => store.canWrite(i) && (overwrite.value || !i.location))
)
const skippedCount = computed(() => store.selectedItems.filter((i) => i.location && !overwrite.value).length)
const withLocation = computed(() => store.selectedItems.filter((i) => i.location && store.canWrite(i)))
const missing = (scope: 'hour' | 'day') => {
  const items = scope === 'hour' && store.activeHour ? store.activeHour.items : store.activeDay?.items || []
  return items.filter((i) => !i.location && store.canWrite(i))
}
const failures = computed(() => store.activeItems.filter((i) => i.status === 'error').slice(0, 20))

const timeRange = (s: Suggestion) => {
  if (!s.first) {
    return ''
  }
  const a = s.first.slice(11, 16)
  const b = s.last ? s.last.slice(11, 16) : a
  return a === b ? a : `${a}–${b}`
}

// --- writing and undo --------------------------------------------------------------------------
// Changes start with the first click: Undo takes them back. The first change after the page was
// opened explains this, until the user picks "Don't show again".
const WRITE_HINT = 'write-versions'
const hint = ref<null | { count: number; bytes: number }>(null)
const hintEl = ref<HTMLElement>()

const start = (list: PhotoItem[], point: GeoPoint | null, replace: boolean, label: string) => {
  if (!list.length || store.writing.running) {
    return
  }
  if (!store.hiddenHints.has(WRITE_HINT) && !store.shownHints.has(WRITE_HINT)) {
    store.shownHints.add(WRITE_HINT)
    hint.value = { count: list.length, bytes: list.reduce((sum, i) => sum + i.size, 0) }
  }
  store.apply(list, point, replace, label)
}
const write = (items: PhotoItem[], point: GeoPoint, replace: boolean, label: string) =>
  start(
    items.filter((i) => store.canWrite(i) && (replace || !i.location)),
    point,
    replace,
    label
  )
const clear = (items: PhotoItem[]) => start(items, null, true, '')

const hideHintForGood = () => {
  store.hideHint(WRITE_HINT)
  hint.value = null
}
// a click anywhere else, or Escape, closes the hint
const closeHintOutside = (e: PointerEvent) => {
  if (hintEl.value && !hintEl.value.contains(e.target as Node)) {
    hint.value = null
  }
}
const closeHintOnEscape = (e: KeyboardEvent) => {
  if (e.key === 'Escape') {
    hint.value = null
  }
}
watch(hint, (open) => {
  document.removeEventListener('pointerdown', closeHintOutside, true)
  document.removeEventListener('keydown', closeHintOnEscape)
  if (open) {
    document.addEventListener('pointerdown', closeHintOutside, true)
    document.addEventListener('keydown', closeHintOnEscape)
  }
})

const lastChange = computed(() => store.undoStack[store.undoStack.length - 1] || null)
const undoTitle = computed(() => {
  const c = lastChange.value
  if (!c) {
    return 'Undo: nothing to undo yet'
  }
  const photos = `${c.steps.length} photo${c.steps.length === 1 ? '' : 's'}`
  return c.place
    ? `Undo writing “${c.place}” into ${photos}`
    : `Undo removing the location from ${photos}`
})

// --- map -----------------------------------------------------------------------------------
const located = () => store.items.filter((i) => i.location)

const initialView = (): { center: GeoPoint; zoom: number } => {
  if (store.picked) {
    return { center: store.picked.point, zoom: 14 }
  }
  const any = store.suggestions[0]?.point || located()[0]?.location
  return any ? { center: any, zoom: 12 } : { center: { lat: 48.5, lon: 11 }, zoom: 4 }
}

const mount = async (p: MapProvider, view?: MapView | null) => {
  const { center, zoom } = view || initialView()
  // a fresh element for every map: Leaflet and Google Maps leave classes and styles on theirs
  const canvas = document.createElement('div')
  canvas.className = 'pl-map-canvas'
  mapEl.value!.replaceChildren(canvas)
  await p.mount(canvas, center, zoom)
  p.onPick(onMapPick)
  p.onMarkerClick((id) => {
    const s = store.suggestions.find((x) => x.id === id)
    if (s) {
      useSuggestion(s)
    }
  })
  provider.value = p
  if (p.kind === 'google' && p.mountSearch && googleSearchEl.value) {
    await p.mountSearch(googleSearchEl.value, useResult)
  }
  refreshMarkers(!view)
  p.setPicked(store.picked?.point || null)
  p.resize()
}

const useOsm = async (reason: string, view?: MapView | null) => {
  provider.value?.destroy()
  provider.value = null
  mapNotice.value = reason
  try {
    const { OsmProvider } = await import('../map/osm')
    await mount(new OsmProvider({ url: store.config?.osmTileUrl, attribution: store.config?.osmTileAttribution }), view)
  } catch (e) {
    mapError.value = `The map could not be loaded: ${(e as Error).message}`
  }
}

const useGoogle = async (view?: MapView | null) => {
  const cfg = store.config!
  provider.value?.destroy()
  provider.value = null
  mapNotice.value = ''
  const { GoogleProvider } = await import('../map/google')
  const google = new GoogleProvider(cfg.googleMapsApiKey, cfg.googleMapsMapId, () => {
    googleFailed.value = 'Google Maps rejected the API key'
    useOsm('Google Maps rejected the API key, using OpenStreetMap', provider.value?.getView())
  })
  try {
    await mount(google, view)
  } catch (e) {
    googleFailed.value = `Google Maps unavailable (${(e as Error).message})`
    await useOsm(`${googleFailed.value}, using OpenStreetMap`, view)
  }
}

/** the switch above the map; each browser remembers the choice (store.options.mapProvider) */
const chooseMap = async (kind: 'google' | 'osm') => {
  const current = provider.value
  if (!current || current.kind === kind || switching.value || (kind === 'google' && googleFailed.value)) {
    return
  }
  switching.value = true
  try {
    store.options.mapProvider = kind
    const view = current.getView()
    results.value = []
    searchMessage.value = ''
    // Google's terms: no Google content (its addresses) next to the OpenStreetMap map, so
    // addresses are looked up again with the map in use
    reverseRun++
    for (const id of Object.keys(addresses)) {
      delete addresses[id]
    }
    if (kind === 'osm') {
      await useOsm('', view)
    } else {
      await useGoogle(view)
    }
    if (kind === 'osm' && store.picked?.label && store.picked.source !== 'search') {
      store.picked = { ...store.picked, label: '' }
      describe(store.picked.point)
    }
  } finally {
    switching.value = false
  }
}

const initMap = async () => {
  const cfg = store.config
  if (!cfg || provider.value || !mapEl.value) {
    return
  }
  const { setNominatimUrl } = await import('../map/nominatim')
  setNominatimUrl(cfg.nominatimUrl)
  if (!cfg.googleMapsApiKey) {
    await useOsm('No Google Maps API key configured, using OpenStreetMap')
  } else if (store.options.mapProvider === 'osm') {
    await useOsm('')
  } else {
    await useGoogle()
  }
}

const refreshMarkers = (focus: boolean) => {
  const p = provider.value
  if (!p) {
    return
  }
  p.setMarkers(
    store.suggestions.map((s) => ({
      id: s.id,
      point: s.point,
      count: s.count,
      title: `${s.count} photo${s.count === 1 ? '' : 's'} ${s.scope === 'hour' ? 'this hour' : 'this day'}`
    }))
  )
  if (focus && store.suggestions.length) {
    p.focus(store.suggestions.map((s) => s.point))
  }
}

let reverseRun = 0
const showNotice = () => {
  if (provider.value?.notice) {
    mapNotice.value = provider.value.notice
  }
}

const describe = async (point: GeoPoint) => {
  const run = ++reverseRun
  const p = provider.value
  const address = await p?.reverse(point)
  if (p !== provider.value) {
    return // the user switched maps meanwhile
  }
  showNotice()
  if (run === reverseRun && address && store.picked && store.picked.point.lat === Number(point.lat.toFixed(7))) {
    store.picked = { ...store.picked, label: address }
  }
}

const onMapPick = (point: GeoPoint) => {
  searchMessage.value = ''
  store.pick(point, '', 'map')
  describe(point)
}

const useResult = (r: SearchResult) => {
  results.value = []
  searchMessage.value = ''
  provider.value?.focus([r.point], r.bounds)
  if (provider.value?.searchSetsPin) {
    store.pick(r.point, r.label, 'search')
  } else {
    // Google: the place is only shown, the user clicks the exact spot (see MapProvider.searchSetsPin)
    provider.value?.showFound?.(r)
    searchMessage.value = `${r.label}: click the exact spot on the map to use it.`
  }
}

const useSuggestion = async (s: Suggestion) => {
  store.pick(s.point, addresses[s.id] || '', 'suggestion')
  provider.value?.focus([s.point])
  if (!addresses[s.id]) {
    const p = provider.value
    const address = await p?.reverse(s.point)
    if (p !== provider.value) {
      return // the user switched maps meanwhile
    }
    showNotice()
    if (address) {
      addresses[s.id] = address
      if (store.picked && store.picked.point.lat === s.point.lat && store.picked.point.lon === s.point.lon) {
        store.picked = { ...store.picked, label: address }
      }
    }
  }
}

const runSearch = async () => {
  const q = query.value.trim()
  if (!q || !provider.value?.search) {
    return
  }
  searching.value = true
  searchMessage.value = ''
  try {
    results.value = await provider.value.search(q)
    if (!results.value.length) {
      searchMessage.value = 'Nothing found.'
    } else if (results.value.length === 1) {
      useResult(results.value[0])
    }
  } catch (e) {
    searchMessage.value = (e as Error).message
  } finally {
    searching.value = false
  }
}

watch(() => store.config, initMap)
watch(
  () => store.activeKey,
  () => refreshMarkers(true)
)
watch(
  () => store.suggestions,
  () => refreshMarkers(false)
)
watch(
  () => store.picked,
  (picked) => {
    provider.value?.setPicked(picked?.point || null)
    if (picked && picked.source !== 'map' && picked.source !== 'search' && picked.source !== 'suggestion') {
      provider.value?.focus([picked.point])
    }
  }
)

onMounted(async () => {
  await nextTick()
  if (mapEl.value) {
    resizeObserver = new ResizeObserver(() => provider.value?.resize())
    resizeObserver.observe(mapEl.value)
  }
  await initMap()
})
onBeforeUnmount(() => {
  hint.value = null
  document.removeEventListener('pointerdown', closeHintOutside, true)
  document.removeEventListener('keydown', closeHintOnEscape)
  resizeObserver?.disconnect()
  provider.value?.destroy()
})
</script>
