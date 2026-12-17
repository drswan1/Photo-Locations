import type { GeoPoint } from '../types'
import type { SearchResult } from './types'

// Address search and reverse geocoding by Nominatim (OpenStreetMap). Used with the OpenStreetMap
// map, and with Google Maps for addresses of clicked points when the key can't use Google's
// Geocoding API. Usage policy: at most 1 request per second, no search-as-you-type, and the
// server can be switched without a software update (NOMINATIM_URL of the backend).

const DEFAULT_URL = 'https://nominatim.openstreetmap.org'
let baseUrl = DEFAULT_URL

export const setNominatimUrl = (url?: string) => {
  baseUrl = (url || DEFAULT_URL).replace(/\/+$/, '')
}

let chain: Promise<void> = Promise.resolve()
let last = 0

/** Resolves when the next request may be sent (requests are spaced 1.1 s apart, in order). */
const nextSlot = () => {
  const turn = chain.then(async () => {
    const wait = last + 1100 - Date.now()
    if (wait > 0) {
      await new Promise((resolve) => setTimeout(resolve, wait))
    }
    last = Date.now()
  })
  chain = turn.catch(() => {})
  return turn
}

const request = async (path: 'search' | 'reverse', params: Record<string, string>) => {
  await nextSlot()
  const q = new URLSearchParams({ format: 'jsonv2', 'accept-language': navigator.language, ...params })
  const res = await fetch(`${baseUrl}/${path}?${q}`, {
    referrerPolicy: 'strict-origin-when-cross-origin'
  })
  if (!res.ok) {
    throw new Error(`OpenStreetMap search failed (HTTP ${res.status})`)
  }
  return res.json()
}

export const nominatimSearch = async (query: string): Promise<SearchResult[]> => {
  const rows = await request('search', { q: query, limit: '6' })
  return (rows || []).map((r: any) => ({
    label: r.display_name,
    point: { lat: Number(r.lat), lon: Number(r.lon) },
    bounds: r.boundingbox
      ? [Number(r.boundingbox[0]), Number(r.boundingbox[2]), Number(r.boundingbox[1]), Number(r.boundingbox[3])]
      : undefined
  }))
}

export const nominatimReverse = async (point: GeoPoint): Promise<string | null> => {
  try {
    const r = await request('reverse', { lat: String(point.lat), lon: String(point.lon), zoom: '17' })
    return r?.display_name || null
  } catch {
    return null
  }
}
