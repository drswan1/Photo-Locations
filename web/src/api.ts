import { useClientService, useConfigStore } from '@opencloud-eu/web-pkg'
import { urlJoin } from '@opencloud-eu/web-client'
import type { ApiConfig, FileMetadata, RestoreResult, UserSettings, WriteResult } from './types'

export class ApiError extends Error {
  constructor(
    message: string,
    public code: string,
    public httpStatus: number,
    public retryAfter?: number
  ) {
    super(message)
  }
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

export interface MetadataRequestFile {
  fileId: string
  path: string
  etag: string
  size: number
}

/** Client of the photo-locations backend (served through the OpenCloud proxy, same origin). */
export const useApi = () => {
  const clientService = useClientService()
  const configStore = useConfigStore()

  const url = (endpoint: string) => urlJoin(configStore.serverUrl, 'photo-locations-api', 'v1', endpoint)

  const once = async <T>(method: 'GET' | 'POST', endpoint: string, body?: unknown): Promise<T> => {
    let status = 0
    let text = ''
    try {
      const res = await clientService.httpAuthenticated.request({
        method,
        url: url(endpoint),
        data: body,
        responseType: 'text',
        transformResponse: [(d: unknown) => d],
        validateStatus: () => true
      })
      status = res.status
      text = typeof res.data === 'string' ? res.data : JSON.stringify(res.data)
    } catch (e) {
      throw new ApiError(`network error: ${(e as Error).message}`, 'network', 0)
    }
    let data: any = null
    try {
      data = text.trim() ? JSON.parse(text) : null
    } catch {
      data = null
    }
    if (status >= 200 && status < 300 && data && !data.error) {
      return data as T
    }
    if (data && data.error) {
      throw new ApiError(data.error, data.code || 'error', data.httpStatus || status, data.retryAfter)
    }
    if (status === 502 || status === 503 || status === 504) {
      throw new ApiError('the Photo Locations service is not reachable', 'unavailable', status)
    }
    throw new ApiError(`unexpected answer (HTTP ${status})`, 'error', status)
  }

  /** Retries what is worth retrying: token renewal, OpenCloud post-processing, hiccups. */
  const call = async <T>(method: 'GET' | 'POST', endpoint: string, body?: unknown): Promise<T> => {
    const budget: Record<string, number> = { 'token-expiring': 20, processing: 8, unauthorized: 2, network: 3, unavailable: 3 }
    for (;;) {
      try {
        return await once<T>(method, endpoint, body)
      } catch (e) {
        const err = e as ApiError
        if (!(err instanceof ApiError) || !budget[err.code]) {
          throw err
        }
        budget[err.code]--
        await sleep(err.code === 'token-expiring' ? (err.retryAfter || 5) * 1000 : err.code === 'processing' ? 5000 : 3000)
      }
    }
  }

  // Previews made by the backend (RAW files, and photos OpenCloud made no thumbnail of), as object
  // URLs (the oldest are released)
  const previews = new Map<string, string>()
  const preview = async (f: { spaceId: string; path: string; fileId: string; etag: string }) => {
    const key = `${f.fileId}:${f.etag}`
    const hit = previews.get(key)
    if (hit) {
      return hit
    }
    const q = new URLSearchParams({ spaceId: f.spaceId, path: f.path, fileId: f.fileId, etag: f.etag })
    try {
      const res = await clientService.httpAuthenticated.request({
        method: 'GET',
        url: `${url('preview')}?${q}`,
        responseType: 'blob',
        validateStatus: () => true
      })
      if (res.status !== 200 || !(res.data instanceof Blob)) {
        return undefined
      }
      const objectUrl = URL.createObjectURL(res.data)
      previews.set(key, objectUrl)
      if (previews.size > 1500) {
        const [oldKey, oldUrl] = previews.entries().next().value!
        previews.delete(oldKey)
        URL.revokeObjectURL(oldUrl)
      }
      return objectUrl
    } catch {
      return undefined
    }
  }

  return {
    preview,
    config: () => call<ApiConfig>('GET', 'config'),
    metadata: (spaceId: string, files: MetadataRequestFile[]) =>
      call<{ results: Record<string, FileMetadata> }>('POST', 'metadata', { spaceId, files }),
    setLocation: (
      file: MetadataRequestFile & { spaceId: string },
      location: { latitude: number; longitude: number } | null,
      overwrite: boolean
    ) =>
      call<WriteResult>('POST', 'location', {
        ...file,
        ...(location ? { ...location, overwrite } : { clear: true })
      }),
    /** Undo of a write: puts back the version of the file with the etag previousEtag. */
    restore: (file: { spaceId: string; fileId: string; path: string; etag: string; previousEtag: string }) =>
      call<RestoreResult>('POST', 'restore', file),
    saveSettings: (settings: UserSettings) => call<UserSettings>('POST', 'settings', settings)
  }
}

export type Api = ReturnType<typeof useApi>
