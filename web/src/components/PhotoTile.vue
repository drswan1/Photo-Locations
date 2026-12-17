<template>
  <div
    ref="el"
    class="pl-tile"
    :class="{ 'pl-selected': selected, 'pl-readonly': !canWrite }"
    role="checkbox"
    :aria-checked="selected"
    tabindex="0"
    :title="tooltip"
    @click="$emit('toggle', $event)"
    @keydown.space.prevent="$emit('toggle', $event)"
  >
    <div class="pl-thumb">
      <img v-if="src" :src="src" alt="" draggable="false" />
      <div v-else class="pl-thumb-placeholder">
        <oc-icon :name="item.isVideo ? 'film' : 'image'" size="large" fill-type="line" />
        <span>{{ item.ext.toUpperCase() }}</span>
      </div>
      <span class="pl-tick" aria-hidden="true"><oc-icon name="check" size="small" /></span>
      <span v-if="item.location" class="pl-badge pl-badge-loc" title="Has a location"><oc-icon name="map-pin" size="xsmall" /></span>
      <span v-if="!canWrite" class="pl-badge pl-badge-lock" :title="readonlyReason"><oc-icon name="lock" size="xsmall" /></span>
      <span v-if="item.status === 'queued' || item.status === 'writing'" class="pl-state pl-state-busy">
        <oc-spinner v-if="item.status === 'writing'" size="small" aria-label="Writing" />
        <oc-icon v-else name="time" size="small" />
      </span>
      <span v-else-if="item.status === 'written' || item.status === 'cleared'" class="pl-state pl-state-ok" :title="item.status === 'written' ? 'Location written' : 'Location removed'">
        <oc-icon name="check-double" size="small" />
      </span>
      <span v-else-if="item.status === 'restored'" class="pl-state pl-state-ok" title="Previous version restored">
        <oc-icon name="arrow-go-back" fill-type="line" size="small" />
      </span>
      <span v-else-if="item.status === 'error'" class="pl-state pl-state-error" :title="item.statusMessage">
        <oc-icon name="error-warning" size="small" />
      </span>
    </div>
    <div class="pl-tile-name">{{ item.name }}</div>
    <div class="pl-tile-time">
      <span v-if="item.taken">{{ item.taken.slice(11, 16) }}</span>
      <span v-if="item.takenFromFileTime" class="pl-muted pl-gap">file time</span>
      <span v-if="item.metaError" class="pl-error pl-gap" :title="item.metaError">unreadable</span>
      <button v-if="item.location" class="pl-link" @click.stop="$emit('use-location')">use location</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { formatBytes, formatPoint } from '../grouping'
import type { PhotoItem } from '../types'

const props = defineProps<{
  item: PhotoItem
  selected: boolean
  canWrite: boolean
  loadPreview: (item: PhotoItem) => Promise<string | undefined>
}>()
defineEmits<{ toggle: [event: MouseEvent | KeyboardEvent]; 'use-location': [] }>()

const el = ref<HTMLElement>()
const src = ref<string>()
let observer: IntersectionObserver | null = null

const tooltip = computed(() => {
  const i = props.item
  const lines = [i.path, `${formatBytes(i.size)}`]
  if (i.taken) {
    lines.push(`Taken ${i.taken.replace('T', ' ')}${i.offset ? ` (UTC${i.offset})` : ''}${i.takenFromFileTime ? ' – file modification time' : ''}`)
  }
  lines.push(i.location ? `Location ${formatPoint(i.location)}` : 'No location')
  if (i.statusMessage) {
    lines.push(i.statusMessage)
  }
  return lines.join('\n')
})

const readonlyReason = computed(() => {
  if (!props.item.writable) {
    return 'You can only read this file'
  }
  if (!props.item.metaLoaded) {
    return 'Not scanned yet'
  }
  return `Can't write locations into this file (.${props.item.ext} or too large)`
})

onMounted(() => {
  observer = new IntersectionObserver(
    async (entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        observer?.disconnect()
        observer = null
        src.value = await props.loadPreview(props.item)
      }
    },
    { rootMargin: '300px' }
  )
  if (el.value) {
    observer.observe(el.value)
  }
})
onBeforeUnmount(() => observer?.disconnect())
</script>
