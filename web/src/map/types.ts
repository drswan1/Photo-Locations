import type { GeoPoint } from '../types'

export interface MapMarker {
  id: string
  point: GeoPoint
  count: number
  title: string
}

export interface MapView {
  center: GeoPoint
  zoom: number
}

export interface SearchResult {
  label: string
  point: GeoPoint
  /** south, west, north, east */
  bounds?: [number, number, number, number]
}

export interface MapProvider {
  readonly kind: 'google' | 'osm'
  readonly attribution: string
  /**
   * true: a search result becomes the location to write (OpenStreetMap/Nominatim).
   * false: a search result is only shown on the map, and the user clicks the exact spot. Google's
   * terms allow keeping coordinates from its place search for at most 30 days, and the app writes
   * locations into files for good, so it never writes them.
   */
  readonly searchSetsPin: boolean
  /** set when the provider had to change something the user should know about */
  notice?: string
  mount(el: HTMLElement, center: GeoPoint, zoom: number): Promise<void>
  /** red, draggable marker of the location that will be written */
  setPicked(point: GeoPoint | null): void
  /** blue markers: locations photos of the current group already have */
  setMarkers(markers: MapMarker[]): void
  focus(points: GeoPoint[], bounds?: [number, number, number, number]): void
  /** center and zoom, to keep the place when switching between the maps */
  getView(): MapView | null
  onPick(cb: (point: GeoPoint) => void): void
  onMarkerClick(cb: (id: string) => void): void
  /** Google renders its own autocomplete input into `el`; OSM uses search() with our input */
  mountSearch?(el: HTMLElement, onSelect: (r: SearchResult) => void): Promise<void>
  /** marks a found place that is not the location to write (searchSetsPin false) */
  showFound?(result: SearchResult | null): void
  search?(query: string): Promise<SearchResult[]>
  reverse(point: GeoPoint): Promise<string | null>
  resize(): void
  destroy(): void
}
