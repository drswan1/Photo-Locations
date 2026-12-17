<template>
  <div class="pl-groups" role="tree" aria-label="Photos by day and hour">
    <div v-for="day in store.visibleGroups" :key="day.key" class="pl-day" role="treeitem" :aria-expanded="isOpen(day.key)">
      <div class="pl-group-row pl-day-row" :class="{ 'pl-active': store.activeKey === day.key }">
        <button
          v-if="day.hours.length"
          class="pl-twisty"
          :aria-label="isOpen(day.key) ? 'Collapse' : 'Expand'"
          @click="toggle(day.key)"
        >
          <oc-icon :name="isOpen(day.key) ? 'arrow-down-s' : 'arrow-right-s'" size="small" />
        </button>
        <span v-else class="pl-twisty" />
        <button class="pl-group-main" @click="store.activate(day.key)">
          <span class="pl-group-label">{{ day.label }}</span>
          <span class="pl-group-meta">
            <span>{{ day.items.length }}</span>
            <span class="pl-located" :class="locatedClass(day.located, day.items.length)" :title="`${day.located} of ${day.items.length} have a location`">
              <oc-icon name="map-pin" size="xsmall" />{{ day.located }}
            </span>
          </span>
        </button>
      </div>
      <div v-if="isOpen(day.key)" role="group">
        <div
          v-for="hour in day.hours"
          :key="hour.key"
          class="pl-group-row pl-hour-row"
          :class="{ 'pl-active': store.activeKey === hour.key }"
          role="treeitem"
        >
          <button class="pl-group-main" @click="store.activate(hour.key)">
            <span class="pl-group-label">{{ hour.label }}</span>
            <span class="pl-group-meta">
              <span>{{ hour.items.length }}</span>
              <span class="pl-located" :class="locatedClass(hour.located, hour.items.length)">
                <oc-icon name="map-pin" size="xsmall" />{{ hour.located }}
              </span>
            </span>
          </button>
        </div>
      </div>
    </div>
    <p v-if="!store.visibleGroups.length && store.scan.phase === 'done'" class="pl-muted pl-pad">
      {{ store.items.length ? 'Every group has locations. Untick “Only groups with missing locations” to see them.' : 'No photos found in the selected folders.' }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { useStore } from '../store'

const store = useStore()
const isOpen = (key: string) => store.expanded.has(key)
const toggle = (key: string) => (store.expanded.has(key) ? store.expanded.delete(key) : store.expanded.add(key))
const locatedClass = (located: number, total: number) =>
  located === 0 ? 'pl-none' : located === total ? 'pl-all' : 'pl-some'
</script>
