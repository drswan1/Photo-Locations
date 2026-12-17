<template>
  <div class="pl-app">
    <header class="pl-toolbar">
      <div class="pl-title">
        <oc-icon name="map-pin-2" fill-type="fill" />
        <h1>Photo Locations</h1>
      </div>
      <div class="pl-chips pl-toolbar-folders">
        <button v-for="f in store.folders" :key="f.spaceId + f.path" class="pl-chip" title="Change folders" @click="pickerOpen = true">
          <oc-icon name="folder" fill-type="line" size="xsmall" />
          {{ f.spaceName }}{{ f.path === '/' ? '' : f.path }}
        </button>
      </div>
      <oc-button size="small" appearance="outline" @click="pickerOpen = true">
        <oc-icon name="folder-add" fill-type="line" size="small" /> Folders
      </oc-button>
      <oc-button
        size="small"
        appearance="filled"
        :disabled="!store.folders.length || store.scan.running || !store.config"
        @click="store.startScan()"
      >
        <oc-icon name="refresh" size="small" /> {{ store.items.length ? 'Rescan' : 'Scan' }}
      </oc-button>
      <oc-button
        size="small"
        appearance="raw"
        :aria-expanded="optionsOpen"
        aria-label="Options"
        title="Options"
        @click="optionsOpen = !optionsOpen"
      >
        <oc-icon name="settings-3" fill-type="line" />
      </oc-button>
    </header>

    <div v-if="optionsOpen" class="pl-options">
      <label><input v-model="store.options.includeSubfolders" type="checkbox" /> Include subfolders</label>
      <label><input v-model="store.options.includeVideos" type="checkbox" /> Include videos</label>
      <label title="For files without a capture date in their metadata">
        <input v-model="store.options.fileTimeFallback" type="checkbox" /> Use the file's modification time when there's no capture date
      </label>
      <label><input v-model="store.options.newestFirst" type="checkbox" /> Newest days first</label>
      <label><input v-model="store.options.onlyMissing" type="checkbox" /> Only groups with missing locations</label>
      <label class="pl-skip">
        Skip folders named
        <input v-model.lazy="store.options.skipFolders" type="text" />
      </label>
    </div>

    <div v-if="store.configError" class="pl-banner pl-banner-error">
      The Photo Locations service is not reachable ({{ store.configError }}).
      <button class="pl-link" @click="store.loadConfig()">retry</button>
    </div>

    <div v-if="store.scan.phase && store.scan.phase !== 'done'" class="pl-scanbar">
      <template v-if="store.scan.phase === 'listing'">
        Looking for photos… {{ store.scan.folders }} folders, {{ store.scan.files }} files
      </template>
      <template v-else-if="store.scan.phase === 'reading'">
        Reading capture times and locations… {{ store.scan.read }} / {{ store.scan.total }}
        <span class="pl-progress-bar pl-inline"><span :style="{ width: `${(100 * store.scan.read) / (store.scan.total || 1)}%` }" /></span>
      </template>
      <template v-else-if="store.scan.phase === 'cancelled'">Scan stopped.</template>
      <button v-if="store.scan.running" class="pl-link" @click="store.cancelScan()">stop</button>
    </div>
    <div v-else-if="store.scan.phase === 'done'" class="pl-scanbar pl-scanbar-done">
      {{ store.items.length }} photos and videos · {{ withDate }} with a capture date ·
      {{ locatedCount }} with a location · {{ store.items.length - locatedCount }} without
      <span v-if="store.scan.errors.length" class="pl-error" :title="store.scan.errors.join('\n')">
        · {{ store.scan.errors.length }} problem{{ store.scan.errors.length === 1 ? '' : 's' }}
      </span>
    </div>

    <div class="pl-body">
      <aside class="pl-sidebar">
        <GroupList />
      </aside>
      <PhotoGrid />
      <LocationPanel />
    </div>

    <FolderPicker v-if="pickerOpen" @close="pickerOpen = false" @done="onPickerDone" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from '@opencloud-eu/web-pkg'
import { provideStore } from './store'
import FolderPicker from './components/FolderPicker.vue'
import GroupList from './components/GroupList.vue'
import PhotoGrid from './components/PhotoGrid.vue'
import LocationPanel from './components/LocationPanel.vue'

const store = provideStore()
const route = useRoute()
const pickerOpen = ref(false)
const optionsOpen = ref(false)

const locatedCount = computed(() => store.items.filter((i) => i.location).length)
const withDate = computed(() => store.items.filter((i) => i.taken).length)

const onPickerDone = () => {
  pickerOpen.value = false
  store.startScan()
}

// "Photo locations" in the context menu of one or more folders in Files opens the app with
// ?space=…&path=…[&path=…]
const fromRoute = async () => {
  const spaceId = route.value.query.space
  const paths = ([] as unknown[]).concat(route.value.query.path ?? []).filter((p): p is string => typeof p === 'string')
  if (typeof spaceId !== 'string' || !paths.length) {
    return false
  }
  await store.ensureSpaces()
  const space = store.spaces.find((s) => s.id === spaceId)
  if (!space) {
    return false
  }
  const spaceName = store.spaceLabel(space)
  store.folders = [...new Set(paths)].map((path) => ({ spaceId, spaceName, path }))
  await store.startScan()
  return true
}

watch(() => [route.value.query.space, route.value.query.path], fromRoute)

onMounted(async () => {
  await store.loadConfig()
  if (!(await fromRoute()) && store.folders.length && store.config) {
    await store.startScan()
  }
})
</script>
