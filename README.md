# Photo Locations for OpenCloud

[![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-Support-FF5E5B?logo=kofi&logoColor=white)](https://ko-fi.com/drswan)

A web app for [OpenCloud](https://opencloud.eu) that gives photos without GPS data a location.
It scans the folders you choose, groups photos and videos by the day and hour they were taken,
and writes the place you pick on a map into their metadata. If some photos of an hour or a day
already have a location, the app suggests it for the others.

- Works on any folders you can open in OpenCloud: your personal space, project spaces and shares
- Groups by the capture time in the files' metadata (EXIF, XMP, QuickTime), by day and by hour
- Batch editing: select a day, an hour, a range or single photos and write one location into all
- Map with address search: Google Maps (needs an API key) or OpenStreetMap, with a switch to choose
- Photos (JPEG, HEIC, PNG, WebP, TIFF, DNG, camera RAW) and videos (MP4, MOV, …), with previews
  for RAW files
- Writes with ExifTool and checks the result before saving: image data and capture time stay as
  they were
- Uses the signed-in user's own permissions: every file access goes through OpenCloud's WebDAV API

## How it works

Photo Locations has two parts:

- **`web/`**: an OpenCloud web extension (Vue 3, `@opencloud-eu/extension-sdk`). It adds
  **Photo Locations** to the app switcher and **Photo locations** to the context menu of folders
  in Files.
- **`api/`**: a small backend container (Python standard library, its own metadata reader,
  ExifTool, Pillow). OpenCloud's proxy forwards `/photo-locations-api/` to it after checking the
  sign-in.

```
browser ──► OpenCloud proxy ─────────────► photo-locations-api ──► OpenCloud WebDAV
            /photo-locations-api/            reads metadata,         with the user's
            checks the sign-in,              writes it with          own token
            passes the token on              ExifTool
```

To read capture times and locations, the backend fetches only the first 128 KiB of a file (and the
last 128 KiB where they matter, as in videos and HEIC files) and caches the result per user, so
rescans are fast. JPEG, PNG, WebP, HEIC, ARW, DNG, CR2, MP4 and MOV files are read by its own reader
(`api/fast_meta.py`) in 0.1-0.7 ms instead of ExifTool's 3-35 ms. Checked on a real library of
about 47,000 photos and videos, it gave the same answers as ExifTool. ExifTool reads all other
types, and files whose metadata the own reader can't follow to its end. To write a location, the
backend downloads the file, changes it with ExifTool, verifies the result and uploads it again,
but only if nobody changed the file in the meantime. OpenCloud keeps the replaced content as a version of the file;
**Undo** asks OpenCloud to restore that version. The backend has no access to OpenCloud's storage
and needs no admin rights.

## Requirements

- OpenCloud running with Docker Compose, for example set up with
  [opencloud-compose](https://github.com/opencloud-eu/opencloud-compose). Tested with OpenCloud
  9.1.2 (web UI 8.2.4).
- Docker, to build and run it. Building without Docker needs Node.js 22 and pnpm.
- Access to OpenCloud's configuration: one route in `proxy.yaml` and a few sources in the
  Content-Security-Policy.
- Optional: a Google Maps API key. Without one the app uses OpenStreetMap.

## Setup

The steps assume that the repository is cloned as `photo-locations` next to OpenCloud's
`docker-compose.yml`, and that OpenCloud's compose service is called `opencloud`.
`cloud.example.com` stands for your OpenCloud address.

### 1. Get the code and build the web app

```sh
cd /path/to/opencloud        # the directory with docker-compose.yml
git clone https://github.com/<you>/photo-locations.git photo-locations
./photo-locations/build.sh
```

`build.sh` builds in a `node:22-alpine` container, so the host needs no Node.js. The result is
in `photo-locations/web/dist`. Without Docker: `cd photo-locations/web && pnpm install && pnpm build`.

### 2. Add the backend and the web app to Docker Compose

**opencloud-compose:** add `photo-locations/examples/opencloud-compose.yml` to `COMPOSE_FILE` in
`.env`, for example:

```sh
COMPOSE_FILE=docker-compose.yml:yjs/yjs.yml:traefik/opencloud.yml:photo-locations/examples/opencloud-compose.yml
```

**Your own compose file:** copy the services from [`examples/compose.yml`](examples/compose.yml)
into it, or add that file the same way (`COMPOSE_FILE=docker-compose.yml:photo-locations/examples/compose.yml`).
Check two things:

- The backend has to share a network with OpenCloud, and `OC_INTERNAL_URL` has to reach
  OpenCloud's proxy from there. That is `http://opencloud:9200`, unless OpenCloud runs with
  `PROXY_TLS=true`. In that case, use `https://opencloud:9200` and set
  `OC_INTERNAL_TLS_VERIFY: "false"` for its self-signed certificate.
- Don't publish a port for the backend: only OpenCloud's proxy needs to reach it (see
  [Security](#security)).

Both examples mount `web/dist` into OpenCloud as `/var/lib/opencloud/web/assets/apps/photo-locations`.
If you would rather copy the build into your apps directory, set `APPS_DIR` for
[`deploy.sh`](#updating).

### 3. Add the proxy route

At startup, OpenCloud reads extra proxy routes from `proxy.yaml` in its config directory
(`/etc/opencloud`). The route for the backend is in [`examples/proxy.yaml`](examples/proxy.yaml):

```yaml
additional_policies:
  - name: default
    routes:
      - endpoint: /photo-locations-api/
        backend: http://photo-locations-api:8080
        skip_x_access_token: true
```

- **opencloud-compose:** add the route (from `- endpoint:` on) to the `routes:` list in
  `config/opencloud/proxy.yaml`, next to the routes for yjs and CalDAV/CardDAV.
- **Your own setup:** without a `proxy.yaml`, copy `examples/proxy.yaml` into OpenCloud's
  config directory, or mount it as shown in `examples/compose.yml`. If you already have one, add
  the route to it.

### 4. Allow the map in the Content-Security-Policy

OpenCloud's default Content-Security-Policy blocks the map's scripts and tiles. The sources it
needs are in [`examples/csp.yaml`](examples/csp.yaml).

- **opencloud-compose:** add these sources to the same directives in `config/opencloud/csp.yaml`.
  That file writes keywords as `'''self'''`. `https://tile.openstreetmap.org/` is already in it.
- **Your own setup:** use `examples/csp.yaml` as `/etc/opencloud/csp.yaml` and set
  `PROXY_CSP_CONFIG_FILE_LOCATION: /etc/opencloud/csp.yaml`, as `examples/compose.yml` does.
  OpenCloud adds the sources to its default policy. If you already have a CSP file, add the
  sources to it instead.

Without a Google Maps key you can leave out the Google sources. If you use other OpenStreetMap
servers (`OSM_TILE_URL`, `NOMINATIM_URL`), put their addresses into `img-src` and `connect-src`
instead of OpenStreetMap's. OpenCloud replaces environment variables in this file, so don't put a
`$` in it.

### 5. Start it

```sh
docker compose up -d --build
```

This builds the backend and recreates OpenCloud with the new mount and settings. OpenCloud reads
the list of web apps, `proxy.yaml` and the CSP file only when it starts. If its container wasn't
recreated, run `docker compose restart opencloud`.

### 6. Check it

- `docker compose logs photo-locations-api` shows
  `photo-locations api 1.0.0 on :8080, OpenCloud at http://opencloud:9200, Google Maps key not set`.
- `curl -s -o /dev/null -w '%{http_code}\n' https://cloud.example.com/photo-locations-api/v1/config`
  prints `401`: the route works and requires a sign-in. `200` means the route is missing and
  OpenCloud's web UI answered instead.
- Open **Photo Locations** in the app switcher, or `https://cloud.example.com/photo-locations/`.
  If the map stays empty, the browser console names the source the Content-Security-Policy
  blocked.

## Google Maps (optional)

Without a key, the app shows OpenStreetMap: map tiles from tile.openstreetmap.org and address
search with [Nominatim](https://nominatim.org), at most one request per second as its usage
policy asks. With a key, it shows Google Maps with Google's address search.

A switch above the map lets each user choose between Google Maps and OpenStreetMap, and the
browser remembers the choice. If Google rejects the key, the app stays on OpenStreetMap and the
switch says why.

With Google Maps, a search shows the place as a gray ring, and you click the exact spot to pick
it. Google's terms allow keeping coordinates from its Places API for at most 30 days, and the app
writes locations into files for good, so it only writes points that you click or drag the pin to.

1. In the [Google Cloud console](https://console.cloud.google.com), choose or create a project.
2. **APIs & Services → Library:** enable **Maps JavaScript API**, **Places API (New)** and
   **Geocoding API**.
3. **APIs & Services → Credentials → Create credentials → API key**. Then restrict the key:
   - Application restrictions: **Websites**, add `https://cloud.example.com/*`
   - API restrictions: the three APIs above
4. Optional: **Google Maps Platform → Map management → Create map ID** (type JavaScript).
   Without a map ID the app uses Google's `DEMO_MAP_ID`.
5. Put the key into `.env` next to `docker-compose.yml`. Both compose examples pass it to the
   backend:

   ```sh
   GOOGLE_MAPS_API_KEY=AIza...
   GOOGLE_MAPS_MAP_ID=        # optional
   ```

   Then run `docker compose up -d photo-locations-api` and reload the app. OpenCloud needs no
   restart.

The backend hands the key to the browsers of signed-in users. Every Maps JavaScript API key is
visible to the browser that uses it, so the website restriction is what keeps others from using
it. Keep the key in `.env`, out of git.

Google names clicked points with its Geocoding API. If Google refuses those requests, for example
because the project has no billing account, the app gets these addresses from Nominatim instead
and says so under the map. If Google rejects the key altogether, the app falls back to
OpenStreetMap. Google charges for usage above its monthly free amounts; see Google Maps
Platform's pricing.

## Using it

1. **Folders:** pick one or more folders from any space you can open. The browser remembers the
   choice. Subfolders are included. Hidden folders and folders named `thumbs`, `encoded-video`,
   `.Trash` or `@eaDir` are skipped; the ⚙ options change that. You can also right-click a
   folder in Files and choose **Photo locations**.
2. **Scan** lists the photos and videos and reads their capture times and locations. Another scan
   while the page stays open asks OpenCloud only for the folders in which something changed.
3. **Groups** (left): days, newest first, each with its hours. The counts show how many photos
   have a location (red: none, orange: some, green: all). **No capture date** collects the files
   without one; an option uses the file's modification time for them instead.
4. Opening a day or an hour selects its photos that have **no** location. Click photos to select
   or deselect them, or Shift+click to select a range. Buttons select all, none, or the photos
   without a location.
5. **Location** (right): choose Google Maps or OpenStreetMap with the switch at the top. Then
   search an address, click the map, or drag the red pin. With Google Maps, a search shows the
   place as a gray ring: click the exact spot to pick it. With OpenStreetMap, a search result
   becomes the location right away. **Suggestions** are the locations that photos of the open
   hour or day already have; locations within 250 m of each other count as one. **Use** picks a
   suggestion; **Apply to N** writes it into the photos of that hour or day that have no location
   yet.
6. **Write location to N photos** writes right away. Photos that already have a location keep
   it, unless you tick **Also replace locations photos already have**. **Remove location**
   deletes the location of the selected photos. The first change after opening the page shows a
   short note about versions; **Don't show again** hides it for good, for your account in every
   browser.
7. **Undo**, next to the write button, takes back the last change: a write, an **Apply to N** or
   a removal. Every photo it changed gets back the content it had before, byte for byte (the
   version OpenCloud kept). Click again to take back the change before that, and so on, for up to
   20 changes since the page was opened. A photo that changed since in another way is left as it
   is and shown as failed.

A lock on a photo means the app can't change it. Hover over the lock for the reason: a read-only
share, a format ExifTool can't write, or a file larger than `MAX_WRITE_BYTES`.

## What is written

- **Photos** (JPEG, HEIC, AVIF, PNG, WebP, TIFF, JPEG XL, DNG and camera RAW like ARW, CR2, CR3,
  NEF, ORF, RW2, RAF): EXIF GPS latitude and longitude. The old EXIF GPS block is removed first,
  so no altitude or direction of an earlier location remains. If the file also has XMP GPS tags,
  they get the same values.
- **Videos** (MP4, MOV, M4V, 3GP): QuickTime `GPSCoordinates` in the Keys and UserData atoms,
  which phones and most photo managers read.

Before the upload, the backend checks three things: the new location is in the file, the capture
time didn't change, and the image data didn't change (it compares a hash of the image data
without the metadata). For JPEGs it does this itself, so ExifTool's work is checked by other code;
for other types ExifTool reads the file again. The upload uses `If-Match`, so it never overwrites a
file that changed in the meantime.

Writes run in parallel (`WRITE_CONCURRENCY`) and ExifTool keeps running between files, so a JPEG
takes less than 0.1 s on the server and a 50 MB RAW about 0.5 s. With many large files, saving them
into OpenCloud's storage is usually what limits the speed.

**Storage:** OpenCloud keeps the previous content of every changed file as a version, a full
copy. Writing locations into 1,000 RAW files of 45 MB each adds about 45 GB of versions. The note
shown with the first change tells the amount (until you hide it). OpenCloud 9.1 doesn't delete
versions on its own. **Undo** restores the versions of the latest changes; every change can also
be undone in the file's **Versions** panel in Files.

## Configuration

Environment variables of the backend (`photo-locations-api`):

| Variable | Default | Meaning |
|---|---|---|
| `OC_INTERNAL_URL` | `http://opencloud:9200` | OpenCloud's proxy, as the backend reaches it |
| `OC_INTERNAL_TLS_VERIFY` | `true` | `false` accepts a self-signed certificate (OpenCloud with `PROXY_TLS=true`) |
| `GOOGLE_MAPS_API_KEY` | empty | Google Maps API key; empty means OpenStreetMap |
| `GOOGLE_MAPS_MAP_ID` | empty | Google map ID; empty means `DEMO_MAP_ID` |
| `OSM_TILE_URL` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | map tiles of the OpenStreetMap map |
| `OSM_TILE_ATTRIBUTION` | empty | text shown after “© OpenStreetMap contributors”, for example the credit of another tile server |
| `NOMINATIM_URL` | `https://nominatim.openstreetmap.org` | address search of the OpenStreetMap map, and addresses of clicked points when Google's Geocoding API isn't available |
| `MAX_WRITE_BYTES` | `2147483648` (2 GiB) | larger files are not written |
| `WRITE_CONCURRENCY` | `6` | files written at the same time; the web app sends this many at once |
| `METADATA_CONCURRENCY` | `3` | metadata requests processed at the same time |
| `FETCH_THREADS` | `8` | sets the download pool for metadata (twice this many threads, shared by all users) |
| `PREVIEW_CONCURRENCY` | `6` | previews the backend makes at the same time (RAW files, and photos OpenCloud makes no thumbnail of) |
| `IMAGE_PREVIEW_MAX_BYTES` | `67108864` (64 MiB) | largest photo the backend downloads to make a preview when OpenCloud makes no thumbnail |
| `EXIFTOOL_PROCESSES` | `WRITE_CONCURRENCY + METADATA_CONCURRENCY + 2` | ExifTool processes kept running (about 45 MB of memory each); idle ones end after 10 minutes |
| `HEAD_BYTES`, `TAIL_BYTES` | `131072` (128 KiB) each | how much of each file's start and end is read for metadata |
| `DATA_DIR` | `/data` | metadata cache, previews and the notes each user hid (a volume in the examples) |
| `TMP_DIR` | `/data/tmp` | copies of the files being written; each write reserves about twice its file size and waits while parallel writes leave too little |
| `PORT` | `8080` | port the backend listens on |
| `TZ` | `UTC` | time zone of the log |

## Updating

```sh
cd /path/to/opencloud/photo-locations
git pull
./deploy.sh
```

`deploy.sh` builds the web app, rebuilds and restarts the backend, and restarts OpenCloud if the
web app's entry file changed. OpenCloud lists web apps only when it starts, and a build of
changed code gets a new file name. Reload open app pages afterwards.

The script takes its settings from the environment or from a `deploy.env` file next to it, which
git ignores:

```sh
COMPOSE_DIR=/path/to/opencloud   # directory of docker-compose.yml (default: the parent directory)
APPS_DIR=                        # set it if you copy the build instead of mounting web/dist,
                                 # e.g. /path/to/opencloud/config/opencloud/apps
OC_SERVICE=opencloud             # compose service names
API_SERVICE=photo-locations-api
```

Tools that check registries for newer images, such as Dockhand, What's Up Docker or Watchtower,
can't look up the backend image: `deploy.sh` builds it locally, so it is in no registry. Dockhand
then reports "Registry denied access (401)". Exclude the container from their checks with a label
in your compose file, for example `dockhand.update: "false"` or `wud.watch: "false"`.

## Development

- **Web app:** `cd web && pnpm install`, then `pnpm build:w` rebuilds on every change. Watch
  builds always produce `js/remoteEntry.mjs` without a hash, so OpenCloud needs a restart after
  the first one only; after that, reloading the page is enough. `pnpm check:types` runs the
  TypeScript check. See OpenCloud's
  [extension system documentation](https://docs.opencloud.eu/docs/next/dev/web/extension-system/).
- **Backend:** `api/server.py` (HTTP API, WebDAV client, caches), `api/photo_meta.py` (ExifTool
  reading and writing) and `api/fast_meta.py` (reading capture times and locations of common
  formats without ExifTool). Apply changes with `docker compose up -d --build photo-locations-api`.
- **Tests:** `./test.sh` runs them in Docker: the backend's (`api/tests/`) with the real ExifTool and
  Pillow against a small stand-in for OpenCloud, and the web app's (`web/tests/`) with Node.js.

The API sits behind OpenCloud's sign-in: `GET /photo-locations-api/v1/config`,
`POST /photo-locations-api/v1/metadata`, `POST /photo-locations-api/v1/location`,
`POST /photo-locations-api/v1/restore` (Undo), `POST /photo-locations-api/v1/settings` and
`GET /photo-locations-api/v1/preview`. The top of `api/server.py` describes the requests.

## Security

- **Sign-in:** OpenCloud's proxy checks the sign-in. The backend trusts no request header for
  the user's identity: it asks OpenCloud whose token it got (Graph `/me`, remembered for at most
  five minutes). Requests without a valid OpenCloud token get `401`.
- **Permissions:** every file access uses the signed-in user's token, so the backend can do
  exactly what that user can do in OpenCloud, and no more. It has no access to OpenCloud's
  storage, and the container runs as an unprivileged user.
- **Caches:** metadata and previews are cached per user and only returned to the user who
  read the file. Someone who loses access to a file can still get its cached capture time,
  location and preview if they ask with the file's id and old version (etag), but nothing newer.
- **Stored per user:** besides the caches, the backend only keeps the notes a user hid with
  **Don't show again**, under a hash of the user id.
- **Undo** restores a version only while the file still has the etag the write gave it, and only
  the version with the etag the file had before the write. It uses OpenCloud's own version
  restore with the user's token, like the **Versions** panel in Files.
- **Own metadata reader:** it parses what was fetched of a file (at most 256 KiB in a scan) in
  Python, and gives up when a file asks for more work than any normal photo needs, so a damaged or
  crafted file can't keep it busy; `api/tests/` holds such files. A file it gives up on goes to
  ExifTool, which gets a minute for the files of a request and then 15 seconds for each file alone,
  so one file can't cost the others their answers.
- **Previews:** Pillow may open only JPEG, PNG, WebP and TIFF, whatever a file's name says, and only
  up to a size that keeps one preview below about half a gigabyte of memory.
- **Container:** the compose examples run the backend without capabilities, with a read-only system,
  and with limits on memory and processes. Only its data volume is writable.
- **ExifTool:** only fixed arguments are used: the GPS tags with numbers, and file names chosen
  by the backend. ExifTool features that can run code from file metadata (copying tags,
  `-struct`) are not used. Files are processed in temporary copies; nothing is uploaded unless
  the new location, the unchanged capture time and the unchanged image data check out.
- **Network:** don't publish the backend's port anyway: only OpenCloud's proxy needs to reach it,
  and every request can start a lot of work.
- **Google Maps:** the API key is visible to the browsers of signed-in users. Restrict it to
  your website and the three APIs.
- **Content-Security-Policy:** the sources in `examples/csp.yaml` are the minimum for Google Maps
  and OpenStreetMap. Google's CSP guide also lists `'unsafe-eval'`; the app works without it,
  and it would weaken the policy for all of OpenCloud.
- **Updates:** `deploy.sh` rebuilds the backend from the newest Alpine packages every time
  (`--pull --no-cache`), so security fixes for Python, Pillow, ExifTool and OpenSSL arrive with
  every deploy. Check the web app's dependencies with `cd web && pnpm audit`. A few build-time
  tools are pinned to fixed versions in `web/pnpm-workspace.yaml`; none of them end up in the app.
- Please report security problems privately (GitHub: **Security → Report a vulnerability**)
  instead of opening an issue.

## Third-party software and services

This is a summary, not legal advice. Check the terms for your own use.

- **In the built web app:** Leaflet (BSD-2-Clause) and the Module Federation runtime (MIT). The
  build writes their license texts to `web/dist/THIRD-PARTY-LICENSES.md`; keep that file with
  every copy of the build you pass on. The other libraries the code imports (Vue and OpenCloud's
  packages) come from OpenCloud at runtime and are not part of the build.
- **Build tools:** `web/package.json` installs OpenCloud's extension SDK and web packages
  (AGPL-3.0) and tools under the MIT, Apache-2.0, ISC, BSD, BlueOak-1.0.0 and MPL-2.0 licenses.
  `cd web && pnpm licenses list` lists them all. The app runs inside OpenCloud and uses its
  AGPL-3.0 packages there; Apache-2.0 code may be combined with AGPL-3.0 code.
- **Backend image:** `api/Dockerfile` builds it from Alpine Linux packages: Python (PSF-2.0),
  Pillow (MIT-CMU; Alpine builds it with libimagequant, GPL-3.0-or-later), ExifTool (Perl's
  license: Artistic or GPL) and their dependencies, among them GPL programs such as BusyBox. The
  backend runs ExifTool and BusyBox only as separate programs, and Apache-2.0 code may be
  combined with GPL-3.0 code such as libimagequant. If you publish a built image, you pass these
  packages on and have to meet their licenses, for example by offering their source code.
- **Google Maps Platform:** with a key, Google's
  [Maps Platform terms](https://cloud.google.com/maps-platform/terms) apply to the key's
  project. Google's logo and attribution stay on the map, and the app doesn't write coordinates
  from Google's place search (see [Google Maps](#google-maps-optional)). The switch shows one map
  at a time, and addresses Google found aren't shown with the OpenStreetMap map. If other people use your
  instance, your terms of use have to tell them that it includes Google Maps and that Google's
  [Maps terms](https://maps.google.com/help/terms_maps.html) and
  [privacy policy](https://policies.google.com/privacy) apply.
- **OpenStreetMap:** the tile servers and Nominatim are run by the OpenStreetMap Foundation on
  donated servers, with usage policies for [tiles](https://operations.osmfoundation.org/policies/tiles/)
  and [Nominatim](https://operations.osmfoundation.org/policies/nominatim/). The app shows the
  attribution on the map, searches only when you press Enter or **Search**, and sends at most one
  Nominatim request per second from each browser. The limit counts for all users of an instance
  together: with more than a few users, or if the OpenStreetMap Foundation asks, switch to other
  servers with `OSM_TILE_URL` and `NOMINATIM_URL`. Map data © OpenStreetMap contributors, under
  the [Open Database License](https://www.openstreetmap.org/copyright).
- **Privacy:** the browser loads the map from Google or OpenStreetMap and sends them searches and
  clicked points (to find their addresses). They see the user's IP address.

## Removing it

1. Remove the compose file from `COMPOSE_FILE` (or the services from your compose file), the
   route from `proxy.yaml` and the sources from the CSP file.
2. `docker compose up -d --remove-orphans`, which recreates OpenCloud without the app.
3. `docker volume rm <project>_photo-locations-data` and `docker image rm photo-locations-api:local`.

Locations written into files stay in them.

## Limits

- Files larger than 2 GiB are not written (`MAX_WRITE_BYTES`).
- Photos are grouped by the time the camera recorded, its local time. Videos store UTC and are
  shown in the browser's time zone.
- HEIC files and videos show a thumbnail only if OpenCloud makes one; otherwise they show an icon.
- The backend makes no previews of progressive JPEGs above 50 megapixels and of PNG, WebP and TIFF
  files above 60 megapixels.
- OpenCloud's thumbnailer refuses some ordinary photos, for example JPEGs with a zero-length EXIF
  entry (some Huawei phones write an empty `DocumentName`). For JPEG, PNG, WebP and TIFF files the
  backend then makes the preview itself, from the whole file (up to `IMAGE_PREVIEW_MAX_BYTES`).
  OpenCloud's own Files view still shows no thumbnail for them.
- Writing downloads and uploads the whole file: about half a second for a 50 MB RAW file, longer
  for videos; six files at a time (`WRITE_CONCURRENCY`).
- Writing a location, and Undo, set the file's modification time to the time of the change, as
  every new version in OpenCloud does. Photos without a capture date that are grouped by file
  time (⚙ option) then move to that day.
- Undo covers the last 20 changes since the page was opened. Older changes can be restored in
  each file's **Versions** panel in Files.

## Support

Photo Locations is free and made in my spare time. If it saved you some work, you can support it
on [Ko-fi](https://ko-fi.com/drswan). Bug reports, ideas and pull requests help just as much, and a
⭐ on GitHub helps others find the project.

## License

Photo Locations is licensed under the [Apache License 2.0](LICENSE). Third-party components keep
their own licenses (see [Third-party software and services](#third-party-software-and-services)).
`web/src/index.ts` follows the structure of OpenCloud's
[web-app-skeleton](https://github.com/opencloud-eu/web-app-skeleton), which uses the same license.

## Project layout

```
photo-locations/
├── .github/FUNDING.yml  the Ko-fi link behind GitHub's Sponsor button
├── web/                 OpenCloud web extension (Vue 3, @opencloud-eu/extension-sdk 8.2.4)
│   ├── src/             index.ts (app, menu entry, folder action), App.vue, components/,
│   │                    store.ts (scan, groups, selection, writes), listing.ts, grouping.ts,
│   │                    throttle.ts, api.ts, map/ (google.ts, osm.ts with Leaflet, nominatim.ts)
│   └── tests/           tests of listing, grouping and throttling
├── api/                 backend: Python (standard library), ExifTool and Pillow on Alpine
│   ├── server.py        HTTP API, WebDAV client, caches
│   ├── fast_meta.py     reading capture times and locations of common formats
│   ├── photo_meta.py    reading and writing metadata with ExifTool
│   └── tests/           tests with crafted files and a stand-in for OpenCloud
├── examples/            compose files, proxy route, Content-Security-Policy sources
├── build.sh             builds web/dist in Docker
├── deploy.sh            updates a running installation
├── test.sh              runs all tests in Docker
└── LICENSE              Apache License 2.0
```
