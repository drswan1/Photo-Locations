import type { Resource, SpaceResource } from '@opencloud-eu/web-client'

export interface GeoPoint {
  lat: number
  lon: number
}

export interface SelectedFolder {
  spaceId: string
  spaceName: string
  path: string
}

export interface ScanOptions {
  includeVideos: boolean
  includeSubfolders: boolean
  skipFolders: string
  fileTimeFallback: boolean
  newestFirst: boolean
  onlyMissing: boolean
  /** map of the location panel (Google Maps needs GOOGLE_MAPS_API_KEY) */
  mapProvider: 'google' | 'osm'
}

export type ItemStatus =
  | 'idle'
  | 'queued'
  | 'writing'
  | 'written'
  | 'cleared'
  | 'skipped'
  | 'unchanged'
  | 'restored'
  | 'error'

export interface PhotoItem {
  fileId: string
  spaceId: string
  path: string
  name: string
  ext: string
  size: number
  etag: string
  mtime: string
  isVideo: boolean
  writable: boolean
  resource: Resource
  space: SpaceResource
  metaLoaded: boolean
  /** wall-clock capture time 'YYYY-MM-DDTHH:MM:SS' (local time of the camera) */
  taken: string | null
  takenFromFileTime: boolean
  offset: string | null
  takenSource: string | null
  location: GeoPoint | null
  metaError: string | null
  status: ItemStatus
  statusMessage: string
}

export interface HourGroup {
  key: string
  dayKey: string
  hour: number
  label: string
  items: PhotoItem[]
  located: number
}

export interface DayGroup {
  key: string
  label: string
  items: PhotoItem[]
  hours: HourGroup[]
  located: number
  noDate: boolean
}

export interface Suggestion {
  id: string
  point: GeoPoint
  count: number
  first: string | null
  last: string | null
  scope: 'hour' | 'day'
  sample: string
}

export interface PickedLocation {
  point: GeoPoint
  label: string
  source: 'map' | 'search' | 'suggestion' | 'photo'
}

export interface ApiConfig {
  version: string
  googleMapsApiKey: string
  googleMapsMapId: string
  /** OpenStreetMap servers (OSM_TILE_URL, OSM_TILE_ATTRIBUTION, NOMINATIM_URL of the backend) */
  osmTileUrl?: string
  osmTileAttribution?: string
  nominatimUrl?: string
  maxWriteBytes: number
  writeConcurrency?: number
  photoExtensions: string[]
  videoExtensions: string[]
  writableExtensions: string[]
  previewExtensions: string[]
  imagePreviewExtensions?: string[]
  /** what the backend keeps for the user */
  settings?: UserSettings
}

export interface UserSettings {
  /** hints hidden for good ("Don't show again") */
  hiddenHints: string[]
}

export interface FileMetadata {
  taken: string | null
  offset: string | null
  utc: boolean
  takenSource: string | null
  location: GeoPoint | null
  fileType?: string
  etag?: string
  error?: string
  code?: string
}

export interface WriteResult {
  status: 'written' | 'cleared' | 'skipped' | 'unchanged'
  reason?: string
  etag: string
  /** size of the file now */
  size?: number
  metadata: FileMetadata
}

export interface RestoreResult {
  status: 'restored'
  etag: string
  size: number
  /** metadata of the restored file, null if it couldn't be read again */
  metadata: FileMetadata | null
}

/** A file that a change wrote and Undo can put back: OpenCloud kept its content from before. */
export interface UndoStep {
  fileId: string
  spaceId: string
  path: string
  /** etag before the change, the etag of the version OpenCloud kept */
  before: string
  /** etag the change gave the file; Undo only acts while the file still has it */
  after: string
  /** location before the change */
  location: GeoPoint | null
}

/** One change: a write, an "Apply to", or a removal. */
export interface UndoRecord {
  /** the place written, '' when locations were removed */
  place: string
  steps: UndoStep[]
}
