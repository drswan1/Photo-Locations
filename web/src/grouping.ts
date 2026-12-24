import { toRaw } from 'vue'
import type { DayGroup, GeoPoint, HourGroup, PhotoItem, Suggestion } from './types'

export const NO_DATE_KEY = 'no-date'

const pad = (n: number) => String(n).padStart(2, '0')

/** Wall-clock 'YYYY-MM-DDTHH:MM:SS' of a Date in the viewer's time zone. */
export const localStamp = (d: Date): string =>
  `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`

/** Capture time as the app groups it: EXIF wall-clock time, UTC video times in the viewer's zone. */
export const wallClock = (taken: string, utc: boolean): string => {
  if (!utc) {
    return taken
  }
  const d = new Date(taken + 'Z')
  return isNaN(d.getTime()) ? taken : localStamp(d)
}

const dayFormat = new Intl.DateTimeFormat(undefined, {
  weekday: 'short',
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC'
})

export const dayLabel = (dayKey: string): string => {
  const [y, m, d] = dayKey.split('-').map(Number)
  return dayFormat.format(new Date(Date.UTC(y, m - 1, d)))
}

export const hourLabel = (hour: number): string => `${pad(hour)}:00 – ${pad(hour)}:59`

export const timeOf = (item: PhotoItem): string => (item.taken ? item.taken.slice(11, 19) : '')

// Large libraries are grouped again and again while a scan runs. So this reads the plain objects
// behind Vue's proxies (toRaw) and compares ISO times as they are; only names need the collator.
const collator = new Intl.Collator()
export const compareText = collator.compare
const compare = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0)
const byTaken = (a: PhotoItem, b: PhotoItem) => {
  const [x, y] = [toRaw(a), toRaw(b)]
  return compare(x.taken || '', y.taken || '') || compareText(x.name, y.name)
}
const countLocated = (items: PhotoItem[]) => items.reduce((n, i) => n + (toRaw(i).location ? 1 : 0), 0)

/** The items of each space in lists of at most `size`. */
export const batches = <T extends { spaceId: string }>(items: T[], size: number) => {
  const bySpace = new Map<string, T[]>()
  for (const item of items) {
    const list = bySpace.get(item.spaceId)
    if (list) {
      list.push(item)
    } else {
      bySpace.set(item.spaceId, [item])
    }
  }
  const out: { spaceId: string; list: T[] }[] = []
  for (const [spaceId, list] of bySpace) {
    for (let i = 0; i < list.length; i += size) {
      out.push({ spaceId, list: list.slice(i, i + size) })
    }
  }
  return out
}

/** The first `limit` items of the sections; `all` keeps what the section holds. */
export const firstItems = <T, S extends { items: T[] }>(sections: S[], limit: number) => {
  const out: (S & { all: T[] })[] = []
  for (const section of sections) {
    if (limit <= 0) {
      break
    }
    out.push({ ...section, items: section.items.slice(0, limit), all: section.items })
    limit -= section.items.length
  }
  return out
}

export const buildGroups = (items: PhotoItem[], newestFirst: boolean): DayGroup[] => {
  const days = new Map<string, PhotoItem[]>()
  const noDate: PhotoItem[] = []
  for (const item of items) {
    const { metaLoaded, taken } = toRaw(item)
    if (!metaLoaded) {
      continue
    }
    if (!taken) {
      noDate.push(item)
      continue
    }
    const key = taken.slice(0, 10)
    const list = days.get(key)
    if (list) {
      list.push(item)
    } else {
      days.set(key, [item])
    }
  }
  const groups: DayGroup[] = []
  for (const [key, list] of days) {
    list.sort(byTaken)
    const hours = new Map<number, PhotoItem[]>()
    for (const item of list) {
      const hour = Number(toRaw(item).taken!.slice(11, 13))
      const hl = hours.get(hour)
      if (hl) {
        hl.push(item)
      } else {
        hours.set(hour, [item])
      }
    }
    const hourGroups: HourGroup[] = [...hours.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([hour, hl]) => ({
        key: `${key}T${pad(hour)}`,
        dayKey: key,
        hour,
        label: hourLabel(hour),
        items: hl,
        located: countLocated(hl)
      }))
    groups.push({
      key,
      label: dayLabel(key),
      items: list,
      hours: hourGroups,
      located: countLocated(list),
      noDate: false
    })
  }
  groups.sort((a, b) => (newestFirst ? compare(b.key, a.key) : compare(a.key, b.key)))
  if (noDate.length) {
    noDate.sort((a, b) => compareText(toRaw(a).path, toRaw(b).path))
    groups.push({
      key: NO_DATE_KEY,
      label: 'No capture date',
      items: noDate,
      hours: [],
      located: countLocated(noDate),
      noDate: true
    })
  }
  return groups
}

const toRad = (d: number) => (d * Math.PI) / 180

/** Great-circle distance in metres. */
export const distance = (a: GeoPoint, b: GeoPoint): number => {
  const dLat = toRad(b.lat - a.lat)
  const dLon = toRad(b.lon - a.lon)
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2
  return 2 * 6371000 * Math.asin(Math.min(1, Math.sqrt(h)))
}

interface Cluster {
  lat: number
  lon: number
  items: PhotoItem[]
}

/** Greedy clustering of located photos (in time order) within `radius` metres. */
const cluster = (items: PhotoItem[], radius: number): Cluster[] => {
  const clusters: Cluster[] = []
  for (const item of [...items].sort(byTaken)) {
    if (!item.location) {
      continue
    }
    let best: Cluster | null = null
    let bestDistance = Infinity
    for (const c of clusters) {
      const d = distance(c, item.location)
      if (d <= radius && d < bestDistance) {
        best = c
        bestDistance = d
      }
    }
    if (best) {
      best.items.push(item)
      const n = best.items.length
      best.lat += (item.location.lat - best.lat) / n
      best.lon += (item.location.lon - best.lon) / n
    } else {
      clusters.push({ lat: item.location.lat, lon: item.location.lon, items: [item] })
    }
  }
  return clusters.sort((a, b) => b.items.length - a.items.length)
}

const toSuggestion = (c: Cluster, scope: 'hour' | 'day'): Suggestion => {
  const times = c.items.map((i) => i.taken).filter(Boolean) as string[]
  return {
    id: `${scope}:${c.lat.toFixed(6)},${c.lon.toFixed(6)}`,
    point: { lat: Number(c.lat.toFixed(7)), lon: Number(c.lon.toFixed(7)) },
    count: c.items.length,
    first: times.length ? times[0] : null,
    last: times.length ? times[times.length - 1] : null,
    scope,
    sample: c.items[0].name
  }
}

/**
 * Locations that photos of the hour (and of its day) already have, as suggestions for the
 * other photos. For a day only the day's clusters are returned.
 */
export const suggestionsFor = (day: DayGroup | null, hour: HourGroup | null, radius = 250): Suggestion[] => {
  const out: Suggestion[] = []
  if (hour) {
    out.push(...cluster(hour.items, radius).map((c) => toSuggestion(c, 'hour')))
  }
  if (day && !day.noDate) {
    for (const c of cluster(day.items, radius)) {
      if (out.some((s) => distance(s.point, c) <= radius)) {
        continue
      }
      out.push(toSuggestion(c, 'day'))
    }
  } else if (day && day.noDate && !hour) {
    out.push(...cluster(day.items, radius).map((c) => toSuggestion(c, 'day')))
  }
  return out.slice(0, 8)
}

export const formatPoint = (p: GeoPoint): string =>
  `${Math.abs(p.lat).toFixed(5)}° ${p.lat >= 0 ? 'N' : 'S'}, ${Math.abs(p.lon).toFixed(5)}° ${p.lon >= 0 ? 'E' : 'W'}`

export const formatBytes = (n: number): string => {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}
