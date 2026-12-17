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

const byTaken = (a: PhotoItem, b: PhotoItem) =>
  (a.taken || '').localeCompare(b.taken || '') || a.name.localeCompare(b.name)

export const buildGroups = (items: PhotoItem[], newestFirst: boolean): DayGroup[] => {
  const days = new Map<string, PhotoItem[]>()
  const noDate: PhotoItem[] = []
  for (const item of items) {
    if (!item.metaLoaded) {
      continue
    }
    if (!item.taken) {
      noDate.push(item)
      continue
    }
    const key = item.taken.slice(0, 10)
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
      const hour = Number(item.taken!.slice(11, 13))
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
        located: hl.filter((i) => i.location).length
      }))
    groups.push({
      key,
      label: dayLabel(key),
      items: list,
      hours: hourGroups,
      located: list.filter((i) => i.location).length,
      noDate: false
    })
  }
  groups.sort((a, b) => (newestFirst ? b.key.localeCompare(a.key) : a.key.localeCompare(b.key)))
  if (noDate.length) {
    noDate.sort((a, b) => a.path.localeCompare(b.path))
    groups.push({
      key: NO_DATE_KEY,
      label: 'No capture date',
      items: noDate,
      hours: [],
      located: noDate.filter((i) => i.location).length,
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
