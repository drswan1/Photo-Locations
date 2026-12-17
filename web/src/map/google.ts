import type { GeoPoint } from '../types'
import type { MapMarker, MapProvider, MapView, SearchResult } from './types'
import { nominatimReverse } from './nominatim'

// Google Maps JavaScript API with Place Autocomplete (Places API (New)) and the Geocoder.
// The API key comes from the backend (GOOGLE_MAPS_API_KEY), only logged-in users receive it.
// Google's terms allow keeping coordinates from Places results for at most 30 days, so a place
// search only shows the place (showFound); the location written is always a point the user
// clicks or drags on the map. Addresses from the Geocoder are only displayed.

declare global {
  interface Window {
    __photoLocationsMapsReady?: () => void
    gm_authFailure?: () => void
  }
}

let loader: Promise<void> | null = null
let authFailureHandler: (() => void) | null = null

const loadGoogleMaps = (key: string): Promise<void> => {
  if ((window as any).google?.maps?.importLibrary) {
    return Promise.resolve()
  }
  if (!loader) {
    loader = new Promise((resolve, reject) => {
      window.__photoLocationsMapsReady = () => resolve()
      window.gm_authFailure = () => authFailureHandler?.()
      const q = new URLSearchParams({
        key,
        v: 'weekly',
        loading: 'async',
        callback: '__photoLocationsMapsReady',
        language: navigator.language
      })
      const s = document.createElement('script')
      s.src = `https://maps.googleapis.com/maps/api/js?${q}`
      s.async = true
      s.onerror = () => {
        loader = null
        reject(new Error('Google Maps could not be loaded (network error or blocked by the Content-Security-Policy)'))
      }
      document.head.appendChild(s)
    })
  }
  return loader
}

// Google's Geocoding API refuses keys of projects without billing; remembered while the page is
// open, also when the user switches maps
let googleGeocoding = true

const latLng = (p: any) => ({
  lat: typeof p.lat === 'function' ? p.lat() : p.lat,
  lon: typeof p.lng === 'function' ? p.lng() : p.lng
})

export class GoogleProvider implements MapProvider {
  readonly kind = 'google' as const
  readonly attribution = 'Map data © Google'
  readonly searchSetsPin = false
  private map: google.maps.Map | null = null
  private picked: google.maps.marker.AdvancedMarkerElement | null = null
  private found: google.maps.marker.AdvancedMarkerElement | null = null
  private markers: google.maps.marker.AdvancedMarkerElement[] = []
  private pickCb: ((p: GeoPoint) => void) | null = null
  private markerCb: ((id: string) => void) | null = null
  private markerLib: google.maps.MarkerLibrary | null = null
  private autocomplete: any = null
  notice = ''

  constructor(
    private apiKey: string,
    private mapId: string,
    onAuthFailure: () => void
  ) {
    authFailureHandler = onAuthFailure
  }

  async mount(el: HTMLElement, center: GeoPoint, zoom: number) {
    await loadGoogleMaps(this.apiKey)
    const { Map } = (await google.maps.importLibrary('maps')) as google.maps.MapsLibrary
    this.markerLib = (await google.maps.importLibrary('marker')) as google.maps.MarkerLibrary
    this.map = new Map(el, {
      center: { lat: center.lat, lng: center.lon },
      zoom,
      mapId: this.mapId || 'DEMO_MAP_ID',
      clickableIcons: false,
      streetViewControl: false,
      fullscreenControl: true,
      mapTypeControl: true,
      gestureHandling: 'greedy'
    })
    this.map.addListener('click', (e: google.maps.MapMouseEvent) => {
      if (e.latLng) {
        this.pickCb?.(latLng(e.latLng))
      }
    })
    this.map.addListener('idle', () => {
      if (this.autocomplete && this.map?.getBounds()) {
        this.autocomplete.locationBias = this.map.getBounds()
      }
    })
  }

  private pin(background: string, borderColor: string, glyphText?: string) {
    const pin = new this.markerLib!.PinElement({ background, borderColor, glyphColor: '#fff', ...(glyphText ? { glyphText } : {}) })
    // current API: the PinElement is the element; older versions wrap it in .element
    return pin instanceof HTMLElement ? pin : (pin as any).element
  }

  setPicked(point: GeoPoint | null) {
    if (!this.map || !this.markerLib) {
      return
    }
    if (!point) {
      if (this.picked) {
        this.picked.map = null
      }
      this.picked = null
      return
    }
    const position = { lat: point.lat, lng: point.lon }
    if (this.picked) {
      this.picked.position = position
      return
    }
    this.picked = new this.markerLib.AdvancedMarkerElement({
      map: this.map,
      position,
      content: this.pin('#d93025', '#a50e0e'),
      gmpDraggable: true,
      zIndex: 1000,
      title: 'Location to write (drag to adjust)'
    })
    this.picked.addEventListener('gmp-dragend', () => {
      if (this.picked?.position) {
        this.pickCb?.(latLng(this.picked.position))
      }
    })
  }

  showFound(result: SearchResult | null) {
    if (this.found) {
      this.found.map = null
      this.found = null
    }
    if (!result || !this.map || !this.markerLib) {
      return
    }
    // a ring centered on the place (styles.css). It is not clickable, so a click on it reaches the
    // map and picks that spot.
    const ring = document.createElement('div')
    ring.className = 'pl-found-ring'
    this.found = new this.markerLib.AdvancedMarkerElement({
      map: this.map,
      position: { lat: result.point.lat, lng: result.point.lon },
      content: ring,
      zIndex: 500
    })
  }

  setMarkers(markers: MapMarker[]) {
    for (const m of this.markers) {
      m.map = null
    }
    if (!this.map || !this.markerLib) {
      this.markers = []
      return
    }
    this.markers = markers.map((m) => {
      const marker = new this.markerLib!.AdvancedMarkerElement({
        map: this.map,
        position: { lat: m.point.lat, lng: m.point.lon },
        content: this.pin('#1a73e8', '#0b57d0', m.count > 99 ? '99+' : String(m.count)),
        title: m.title,
        gmpClickable: true
      })
      marker.addEventListener('gmp-click', () => this.markerCb?.(m.id))
      return marker
    })
  }

  focus(points: GeoPoint[], bounds?: [number, number, number, number]) {
    if (!this.map) {
      return
    }
    if (bounds) {
      this.map.fitBounds({ south: bounds[0], west: bounds[1], north: bounds[2], east: bounds[3] })
    } else if (points.length === 1) {
      this.map.panTo({ lat: points[0].lat, lng: points[0].lon })
      if ((this.map.getZoom() || 0) < 15) {
        this.map.setZoom(15)
      }
    } else if (points.length > 1) {
      const b = new google.maps.LatLngBounds()
      points.forEach((p) => b.extend({ lat: p.lat, lng: p.lon }))
      this.map.fitBounds(b, 60)
    }
  }

  onPick(cb: (p: GeoPoint) => void) {
    this.pickCb = cb
  }

  onMarkerClick(cb: (id: string) => void) {
    this.markerCb = cb
  }

  async mountSearch(el: HTMLElement, onSelect: (r: SearchResult) => void) {
    await loadGoogleMaps(this.apiKey)
    const places = (await google.maps.importLibrary('places')) as any
    const ac = new places.PlaceAutocompleteElement({})
    ac.placeholder = 'Search an address or place…'
    ac.style.width = '100%'
    el.replaceChildren(ac)
    this.autocomplete = ac
    const handle = async (place: any) => {
      await place.fetchFields({ fields: ['displayName', 'formattedAddress', 'location', 'viewport'] })
      if (!place.location) {
        return
      }
      const vp = place.viewport
      onSelect({
        label: place.formattedAddress || place.displayName || '',
        point: latLng(place.location),
        bounds: vp
          ? [vp.getSouthWest().lat(), vp.getSouthWest().lng(), vp.getNorthEast().lat(), vp.getNorthEast().lng()]
          : undefined
      })
    }
    // current API: gmp-select with a placePrediction; older versions: gmp-placeselect with a place
    ac.addEventListener('gmp-select', (ev: any) => ev.placePrediction && handle(ev.placePrediction.toPlace()))
    ac.addEventListener('gmp-placeselect', (ev: any) => ev.place && handle(ev.place))
  }

  async reverse(point: GeoPoint) {
    if (googleGeocoding) {
      try {
        const { Geocoder } = (await google.maps.importLibrary('geocoding')) as google.maps.GeocodingLibrary
        const res = await new Geocoder().geocode({ location: { lat: point.lat, lng: point.lon } })
        return res.results[0]?.formatted_address || null
      } catch (e) {
        if ((e as { code?: string })?.code === 'ZERO_RESULTS') {
          return null
        }
        // REQUEST_DENIED: the key's project has no billing, or the Geocoding API is not enabled
        googleGeocoding = false
      }
    }
    this.notice = 'Addresses of map points: © OpenStreetMap contributors (Google Geocoding is not available for this key)'
    return nominatimReverse(point)
  }

  resize() {
    // the Maps API observes its container itself
  }

  getView(): MapView | null {
    const c = this.map?.getCenter()
    const zoom = this.map?.getZoom()
    return c && zoom !== undefined ? { center: { lat: c.lat(), lon: c.lng() }, zoom: Math.round(zoom) } : null
  }

  destroy() {
    this.setMarkers([])
    this.setPicked(null)
    this.showFound(null)
    this.autocomplete?.remove()
    this.autocomplete = null
    this.map = null
  }
}
