// The structure of this file (app info, routes, app menu entry) follows OpenCloud's
// web-app-skeleton (https://github.com/opencloud-eu/web-app-skeleton, Apache-2.0), changed for
// Photo Locations.
import { computed } from 'vue'
import type { RouteRecordRaw } from 'vue-router'
import {
  defineWebApplication,
  useRouter,
  type ActionExtension,
  type AppMenuItemExtension,
  type Extension,
  type FileActionOptions
} from '@opencloud-eu/web-pkg'
import { urlJoin } from '@opencloud-eu/web-client'
import App from './App.vue'
import './styles.css'

const appId = 'photo-locations'

export default defineWebApplication({
  setup() {
    const router = useRouter()
    const appInfo = {
      id: appId,
      name: 'Photo Locations',
      icon: 'map-pin-2',
      color: '#2e7d32'
    }

    const routes: RouteRecordRaw[] = [
      {
        path: '/',
        name: 'main',
        component: App,
        meta: { authContext: 'user', title: 'Photo Locations' }
      }
    ]

    const extensions = computed<Extension[]>(() => [
      {
        id: `app.${appId}.menuItem`,
        type: 'appMenuItem',
        extensionPointIds: ['app.runtime.header.app-menu'],
        label: () => appInfo.name,
        color: appInfo.color,
        icon: appInfo.icon,
        path: urlJoin(appId)
      } as AppMenuItemExtension,
      {
        id: `com.github.photo-locations.folder-action`,
        type: 'action',
        extensionPointIds: ['global.files.context-actions'],
        action: {
          name: 'photo-locations-open-folder',
          icon: 'map-pin-2',
          category: 'secondary',
          label: () => 'Photo locations',
          // one or more selected folders of the current space
          isVisible: ({ space, resources }: FileActionOptions = {} as FileActionOptions) =>
            !!space && !!resources?.length && resources.every((r) => r.isFolder),
          handler: ({ space, resources }: FileActionOptions) => {
            router.push({ path: `/${appId}/`, query: { space: space.id, path: resources!.map((r) => r.path) } })
          }
        }
      } as ActionExtension
    ])

    return {
      appInfo,
      routes,
      extensions
    }
  }
})
