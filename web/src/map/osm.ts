import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import type { GeoPoint } from '../types'
import type { MapMarker, MapProvider, MapView, SearchResult } from './types'
import { nominatimReverse, nominatimSearch } from './nominatim'

// OpenStreetMap tiles and Nominatim search, used while no Google Maps API key is configured.

// Leaflet inserts the icon as HTML: escape everything that goes into it
const esc = (s: string) => s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)

const pin = (color: string, text = '') =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="28" height="40" viewBox="0 0 28 40">` +
  `<path d="M14 0C6.3 0 0 6.2 0 13.9 0 24.3 14 40 14 40s14-15.7 14-26.1C28 6.2 21.7 0 14 0z" fill="${esc(color)}" stroke="rgba(0,0,0,.35)"/>` +
  (text
    ? `<text x="14" y="18" text-anchor="middle" font-size="11" font-family="sans-serif" font-weight="700" fill="#fff">${esc(text)}</text>`
    : `<circle cx="14" cy="14" r="5" fill="#fff"/>`) +
  `</svg>`

const icon = (color: string, text = '') =>
  L.divIcon({ className: 'pl-pin', html: pin(color, text), iconSize: [28, 40], iconAnchor: [14, 40] })

export class OsmProvider implements MapProvider {
  readonly kind = 'osm' as const
  readonly attribution = 'Map data © OpenStreetMap contributors, search by Nominatim'
  readonly searchSetsPin = true
  private map: L.Map | null = null
  private picked: L.Marker | null = null
  private markers: L.LayerGroup | null = null
  private pickCb: ((p: GeoPoint) => void) | null = null
  private markerCb: ((id: string) => void) | null = null

  /** tiles: OSM_TILE_URL and OSM_TILE_ATTRIBUTION of the backend (default: tile.openstreetmap.org) */
  constructor(private tiles: { url?: string; attribution?: string } = {}) {}

  async mount(el: HTMLElement, center: GeoPoint, zoom: number) {
    this.map = L.map(el, { worldCopyJump: true }).setView([center.lat, center.lon], zoom)
    const extra = this.tiles.attribution ? `, ${esc(this.tiles.attribution)}` : ''
    L.tileLayer(this.tiles.url || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors' + extra
    }).addTo(this.map)
    this.markers = L.layerGroup().addTo(this.map)
    this.map.on('click', (e: L.LeafletMouseEvent) => this.pickCb?.({ lat: e.latlng.lat, lon: wrap(e.latlng.lng) }))
  }

  setPicked(point: GeoPoint | null) {
    if (!this.map) {
      return
    }
    if (!point) {
      this.picked?.remove()
      this.picked = null
      return
    }
    if (!this.picked) {
      this.picked = L.marker([point.lat, point.lon], { draggable: true, icon: icon('#d93025'), zIndexOffset: 1000 })
      this.picked.on('dragend', () => {
        const ll = this.picked!.getLatLng()
        this.pickCb?.({ lat: ll.lat, lon: wrap(ll.lng) })
      })
      this.picked.addTo(this.map)
    } else {
      this.picked.setLatLng([point.lat, point.lon])
    }
  }

  setMarkers(markers: MapMarker[]) {
    this.markers?.clearLayers()
    for (const m of markers) {
      const marker = L.marker([m.point.lat, m.point.lon], {
        icon: icon('#1a73e8', m.count > 99 ? '99+' : String(m.count)),
        title: m.title
      })
      marker.on('click', () => this.markerCb?.(m.id))
      this.markers?.addLayer(marker)
    }
  }

  focus(points: GeoPoint[], bounds?: [number, number, number, number]) {
    if (!this.map) {
      return
    }
    if (bounds) {
      this.map.fitBounds([
        [bounds[0], bounds[1]],
        [bounds[2], bounds[3]]
      ], { maxZoom: 17 })
    } else if (points.length === 1) {
      this.map.setView([points[0].lat, points[0].lon], Math.max(this.map.getZoom(), 15))
    } else if (points.length > 1) {
      this.map.fitBounds(L.latLngBounds(points.map((p) => [p.lat, p.lon] as [number, number])), {
        padding: [40, 40],
        maxZoom: 16
      })
    }
  }

  onPick(cb: (p: GeoPoint) => void) {
    this.pickCb = cb
  }

  onMarkerClick(cb: (id: string) => void) {
    this.markerCb = cb
  }

  search(query: string): Promise<SearchResult[]> {
    return nominatimSearch(query)
  }

  reverse(point: GeoPoint) {
    return nominatimReverse(point)
  }

  resize() {
    this.map?.invalidateSize()
  }

  getView(): MapView | null {
    if (!this.map) {
      return null
    }
    const c = this.map.getCenter()
    return { center: { lat: c.lat, lon: wrap(c.lng) }, zoom: this.map.getZoom() }
  }

  destroy() {
    this.map?.remove()
    this.map = null
  }
}

const wrap = (lon: number) => ((((lon + 180) % 360) + 360) % 360) - 180
