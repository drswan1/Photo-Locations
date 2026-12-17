<template>
  <div class="pl-modal-backdrop" @click.self="$emit('close')">
    <div class="pl-modal" role="dialog" aria-label="Choose folders">
      <header class="pl-modal-header">
        <h2>Choose folders to scan</h2>
        <oc-button appearance="raw" aria-label="Close" @click="$emit('close')">
          <oc-icon name="close" />
        </oc-button>
      </header>
      <div class="pl-picker">
        <nav class="pl-picker-spaces">
          <button
            v-for="space in store.spaces"
            :key="space.id"
            class="pl-picker-space"
            :class="{ 'pl-active': currentSpace?.id === space.id }"
            @click="open(space, '/')"
          >
            <oc-icon :name="space.driveType === 'personal' ? 'user' : 'layout-grid'" size="small" />
            <span>{{ store.spaceLabel(space) }}</span>
          </button>
        </nav>
        <section class="pl-picker-folders">
          <div v-if="currentSpace" class="pl-breadcrumb">
            <button @click="open(currentSpace, '/')">{{ store.spaceLabel(currentSpace) }}</button>
            <template v-for="crumb in crumbs" :key="crumb.path">
              <span>/</span>
              <button @click="open(currentSpace, crumb.path)">{{ crumb.name }}</button>
            </template>
          </div>
          <label v-if="currentSpace" class="pl-folder-row pl-folder-current">
            <input type="checkbox" :checked="isSelected(currentSpace.id, currentPath)" @change="toggle(currentSpace, currentPath)" />
            <span>This folder{{ currentPath === '/' ? ' (whole space)' : '' }}</span>
          </label>
          <p v-if="loading" class="pl-muted">Loading…</p>
          <p v-else-if="error" class="pl-error">{{ error }}</p>
          <p v-else-if="currentSpace && !subfolders.length" class="pl-muted">No subfolders.</p>
          <div v-for="folder in subfolders" :key="folder.path" class="pl-folder-row">
            <input
              type="checkbox"
              :aria-label="`Select ${folder.name}`"
              :checked="isSelected(currentSpace!.id, folder.path)"
              @change="toggle(currentSpace!, folder.path)"
            />
            <button class="pl-folder-name" @click="open(currentSpace!, folder.path)">
              <oc-icon name="folder" fill-type="line" size="small" />
              <span>{{ folder.name }}</span>
            </button>
          </div>
        </section>
      </div>
      <footer class="pl-modal-footer">
        <div class="pl-chips">
          <span v-for="f in store.folders" :key="f.spaceId + f.path" class="pl-chip">
            {{ f.spaceName }}{{ f.path === '/' ? '' : f.path }}
            <button aria-label="Remove" @click="remove(f)">×</button>
          </span>
          <span v-if="!store.folders.length" class="pl-muted">No folders selected.</span>
        </div>
        <oc-button appearance="filled" :disabled="!store.folders.length" @click="$emit('done')">
          Scan {{ store.folders.length }} folder{{ store.folders.length === 1 ? '' : 's' }}
        </oc-button>
      </footer>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useClientService } from '@opencloud-eu/web-pkg'
import type { SpaceResource } from '@opencloud-eu/web-client'
import { useStore } from '../store'
import type { SelectedFolder } from '../types'

defineEmits<{ close: []; done: [] }>()

const store = useStore()
const clientService = useClientService()
const currentSpace = ref<SpaceResource | null>(null)
const currentPath = ref('/')
const subfolders = ref<{ name: string; path: string }[]>([])
const loading = ref(false)
const error = ref('')

const crumbs = computed(() => {
  const parts = currentPath.value.split('/').filter(Boolean)
  return parts.map((name, i) => ({ name, path: '/' + parts.slice(0, i + 1).join('/') }))
})

const open = async (space: SpaceResource, path: string) => {
  currentSpace.value = space
  currentPath.value = path
  loading.value = true
  error.value = ''
  subfolders.value = []
  try {
    const { children } = await clientService.webdav.listFiles(space, { path }, { depth: 1 })
    subfolders.value = (children || [])
      .filter((r) => r.isFolder && !(r.name || '').startsWith('.'))
      .map((r) => ({ name: r.name, path: r.path }))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
  } catch (e) {
    error.value = (e as Error).message
  } finally {
    loading.value = false
  }
}

const isSelected = (spaceId: string, path: string) =>
  store.folders.some((f) => f.spaceId === spaceId && f.path === path)

const toggle = (space: SpaceResource, path: string) => {
  if (isSelected(space.id, path)) {
    store.folders = store.folders.filter((f) => !(f.spaceId === space.id && f.path === path))
  } else {
    store.folders = [...store.folders, { spaceId: space.id, spaceName: store.spaceLabel(space), path }]
  }
}

const remove = (f: SelectedFolder) => {
  store.folders = store.folders.filter((x) => x !== f)
}

onMounted(async () => {
  await store.ensureSpaces()
  const first = store.folders.length
    ? store.spaces.find((s) => s.id === store.folders[0].spaceId)
    : store.spaces.find((s) => s.driveType === 'personal')
  if (first || store.spaces.length) {
    await open(first || store.spaces[0], '/')
  }
})
</script>
