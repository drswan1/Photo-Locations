import { defineConfig } from '@opencloud-eu/extension-sdk'

export default defineConfig({
  name: 'photo-locations',
  build: {
    // licenses of the libraries bundled into the app (Leaflet, Module Federation runtime)
    license: { fileName: 'THIRD-PARTY-LICENSES.md' }
  }
})
