<template>
  <section class="pl-grid-wrap">
    <template v-if="store.activeDay">
      <header class="pl-grid-header">
        <div>
          <h2>{{ store.activeLabel }}</h2>
          <p class="pl-muted">
            {{ store.activeItems.length }} file{{ store.activeItems.length === 1 ? '' : 's' }} ·
            {{ located }} with location · <strong>{{ store.selectedItems.length }} selected</strong>
          </p>
        </div>
        <div class="pl-grid-tools" role="group" aria-label="Select">
          <span class="pl-muted">Select</span>
          <oc-button size="small" appearance="outline" @click="store.selectOnly((i) => !i.location && store.canWrite(i))">
            without location
          </oc-button>
          <oc-button size="small" appearance="outline" @click="store.selectOnly((i) => store.canWrite(i))">all</oc-button>
          <oc-button size="small" appearance="outline" @click="store.selectOnly(() => false)">none</oc-button>
        </div>
      </header>
      <div ref="scroller" class="pl-grid-scroll">
        <template v-for="section in shown" :key="section.key">
          <div v-if="section.label" class="pl-grid-section">
            <span>{{ section.label }}</span>
            <span class="pl-muted">{{ section.all.length }}</span>
            <button class="pl-link" @click="selectSection(section.all)">select</button>
            <button class="pl-link" @click="store.activate(section.key)">open hour</button>
          </div>
          <div class="pl-grid">
            <PhotoTile
              v-for="item in section.items"
              :key="item.fileId"
              :item="item"
              :selected="store.selected.has(item.fileId)"
              :can-write="store.canWrite(item)"
              :load-preview="loadPreview"
              @toggle="(e) => onToggle(item, e)"
              @use-location="useLocation(item)"
            />
          </div>
        </template>
        <p v-if="limit < flat.length" ref="more" class="pl-muted pl-pad">{{ flat.length - limit }} more…</p>
      </div>
    </template>
    <div v-else class="pl-empty">
      <oc-icon name="map-pin-2" size="xxlarge" fill-type="line" />
      <h2>Give your photos a place</h2>
      <ol>
        <li>Choose one or more folders and scan them. Photos are grouped by the day and hour they were taken (from their metadata).</li>
        <li>Pick a day or an hour on the left; its photos without a location are selected.</li>
        <li>Search for a place, click the map or use a suggestion from photos of the same hour or day that already have a location.</li>
        <li>Write the location into the selected photos. Single photos can be (de)selected by clicking them, ranges with Shift.</li>
      </ol>
      <p v-if="store.scan.running" class="pl-muted">Scanning…</p>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { usePreviewService } from '@opencloud-eu/web-pkg'
import { useApi } from '../api'
import { firstItems } from '../grouping'
import { useStore } from '../store'
import PhotoTile from './PhotoTile.vue'
import type { PhotoItem } from '../types'

const store = useStore()
const previewService = usePreviewService()
const api = useApi()

const located = computed(() => store.activeItems.filter((i) => i.location).length)

// A day is shown in hour sections, an hour (or "no date") as one block.
const sections = computed(() => {
  if (store.activeHour || !store.activeDay || store.activeDay.noDate) {
    return [{ key: store.activeKey || '', label: '', items: store.activeItems }]
  }
  return store.activeDay.hours.map((h) => ({ key: h.key, label: h.label, items: h.items }))
})
const flat = computed(() => sections.value.flatMap((s) => s.items))

// A group can hold thousands of photos: tiles are added as the end of the list comes near
const TILES = 200
const limit = ref(TILES)
const shown = computed(() => firstItems<PhotoItem, (typeof sections.value)[number]>(sections.value, limit.value))
const scroller = ref<HTMLElement>()
const more = ref<HTMLElement>()
let observer: IntersectionObserver | null = null
watch(
  () => store.activeKey,
  () => {
    limit.value = TILES
    scroller.value?.scrollTo(0, 0)
  }
)
watch(
  [more, limit],
  () => {
    observer?.disconnect()
    if (more.value) {
      const add = (entries: IntersectionObserverEntry[]) => {
        if (entries.some((e) => e.isIntersecting)) {
          limit.value += TILES
        }
      }
      observer = new IntersectionObserver(add, { root: scroller.value, rootMargin: '1500px' })
      observer.observe(more.value)
    }
  },
  { flush: 'post' }
)
onBeforeUnmount(() => observer?.disconnect())

// previews: at most 6 requests at a time, cached per file version
const cache = new Map<string, Promise<string | undefined>>()
let running = 0
const waiting: (() => void)[] = []
const slot = async () => {
  if (running >= 6) {
    await new Promise<void>((resolve) => waiting.push(resolve))
  }
  running++
}
const release = () => {
  running--
  waiting.shift()?.()
}
const loadPreview = (item: PhotoItem) => {
  const key = `${item.fileId}:${item.etag}`
  if (!cache.has(key)) {
    cache.set(
      key,
      (async () => {
        // RAW files: OpenCloud makes no thumbnails, the backend extracts their embedded preview
        const raw = (store.config?.previewExtensions || []).includes(item.ext)
        // Ordinary photos OpenCloud makes no thumbnail of (its thumbnailer refuses, for example,
        // JPEGs with a zero-length EXIF entry): the backend makes the preview from the whole file
        const fallback = (store.config?.imagePreviewExtensions || []).includes(item.ext)
        const opencloud = !item.resource.hasPreview || item.resource.hasPreview()
        if (!raw && !opencloud && !fallback) {
          return undefined
        }
        await slot()
        try {
          if (raw) {
            return await api.preview(item)
          }
          const url = opencloud
            ? await previewService.loadPreview({ space: item.space, resource: item.resource, dimensions: [320, 320] }, true, true)
            : undefined
          if (url || !fallback) {
            return url
          }
          return await api.preview(item)
        } catch {
          return undefined
        } finally {
          release()
        }
      })()
    )
  }
  return cache.get(key)!
}

let anchor: PhotoItem | null = null
const onToggle = (item: PhotoItem, event: MouseEvent | KeyboardEvent) => {
  const on = !store.selected.has(item.fileId)
  const list = flat.value
  if (event.shiftKey && anchor && list.includes(anchor)) {
    const [a, b] = [list.indexOf(anchor), list.indexOf(item)].sort((x, y) => x - y)
    for (const i of list.slice(a, b + 1)) {
      if (on && store.canWrite(i)) {
        store.selected.add(i.fileId)
      } else if (!on) {
        store.selected.delete(i.fileId)
      }
    }
  } else if (on) {
    store.selected.add(item.fileId)
  } else {
    store.selected.delete(item.fileId)
  }
  anchor = item
}

const selectSection = (items: PhotoItem[]) => {
  const all = items.filter((i) => store.canWrite(i))
  const allOn = all.every((i) => store.selected.has(i.fileId))
  all.forEach((i) => (allOn ? store.selected.delete(i.fileId) : store.selected.add(i.fileId)))
}

const useLocation = (item: PhotoItem) => {
  if (item.location) {
    store.pick(item.location, item.name, 'photo')
  }
}
</script>
