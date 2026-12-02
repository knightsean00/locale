# Locale web

SvelteKit (Svelte 5, TypeScript) front end for Locale: a non-profit, ad-free map of what's on near you this week. MapLibre GL JS draws the map from OpenFreeMap tiles (no API key).

## Run

```sh
npm install

# standalone, bundled fixture data, no API needed
PUBLIC_USE_FIXTURES=1 npm run dev

# against the Go API (apps/api listens on :8787; vite proxies /api to it)
npm run dev
```

Open http://localhost:5173. There is no current city: events are fetched for whatever area the map shows (`bbox`, never `city`), so panning from London to New York shows New York events. A viewport the API rejects as `bbox_too_large` shows "Zoom in to see events" with no pins.

Start view, first match wins: a shared link's `ll`, your location (device fix or the spot you set), the last map position in this browser (localStorage `locale-view`), then `PUBLIC_DEFAULT_VIEW` (`lat,lon,zoom`). With none of those set, the centre of the city named by `PUBLIC_DEFAULT_CITY` (default `london`, else the first city) from `GET /api/v1/cities` is used.

Locale: dates, distances and prices follow `navigator.language` (en-GB until the page is mounted, so SSR and hydration agree). Distances are miles and feet for US, LR and MM regions, else km and m; the API always gets metres. Prices use `Intl.NumberFormat` with the event's own currency. "Today", "Tomorrow" and weekday labels are computed in each event's own time zone (`next.tz`). The day filter chips (Today, Tomorrow, This weekend) are turned into local dates in the device's zone and sent as `days`; the API matches them against each occurrence's own local date, so an event in another zone matches by its own calendar day.

## Scripts

- `npm run check`: svelte-check
- `npm test`: vitest (filters, URL state, formatting, geo, map restyle, directions, sheet snapping, card placement, location state)
- `npm run build` then `npm start`: production server (adapter-node, port 3000)

## Static portfolio demo

A frozen, server-less build for GitHub Pages: prerendered routes, `adapter-static`, and a bundled snapshot of real London events instead of the API. The normal `adapter-node` build is unchanged.

```sh
make portfolio-snapshot       # re-export src/lib/fixtures/portfolio.json from the public read API (~20 requests, run rarely)
make portfolio                # build into apps/web/build-portfolio (BASE_PATH=/locale by default)
make portfolio BASE_PATH=     # same, for a custom domain served at the root
PORTFOLIO=1 npm run preview   # serve it locally with the base path: http://localhost:4173/locale/
```

- `PORTFOLIO=1` is read in `svelte.config.js` (adapter, `paths.base`) and `vite.config.ts` (the flag in `src/lib/portfolio.ts`). `BASE_PATH` is the hosting path; nothing hardcodes it and links go through `$app/paths`. If you built with another `BASE_PATH`, pass it to `npm run preview` as well.
- The snapshot stores each event's times as local-day offsets from the export day plus wall-clock time. `src/lib/fixtures/snapshot.ts` re-dates them at load: it shifts by whole weeks (weekday and wall-clock time kept), and an occurrence that would already be over wraps one more week. The next 7 days therefore always draw on the dense first week of the snapshot (about 280 to 360 events), so re-exporting is optional. `src/lib/fixtures/mock.ts` applies the API's filters, sort and visibility rules to them.
- Demo framing (Portfolio pill, About note, no feedback links) is behind `PORTFOLIO`; the theme choice is kept in localStorage instead of a cookie.
- Not in the demo: live data, place search beyond about 30 built-in London places, full-length descriptions (the API's list text is about 300 characters), other cities, the feedback and organiser forms. Unknown paths show the 404 page (`404.html` fallback).
- Publishing is separate: upload the contents of `build-portfolio` (it includes `.nojekyll`).

## Production

The built server serves the app and forwards `/api/*` to the Go API when `LOCALE_API_URL` is set (see `src/routes/api/[...path]/+server.ts`). Alternatively route `/api` to the API at your reverse proxy.

## Notes

- Theme: cookie `locale-theme` is read in `src/hooks.server.ts` so SSR renders the right theme. With no cookie, an inline script in `src/app.html` applies `prefers-color-scheme` before first paint.
- Location: the device fix is read from the browser only if permitted, kept in memory, and sent only as `lat`/`lon` query params to our own API. A spot the user sets by hand (map click, dragging the blue dot, or "Use as my location" on a search suggestion) is stored in this browser only (localStorage `locale-location`) and can be forgotten from the location menu. Device accuracy is drawn as a faint circle; over 1 km the app suggests setting it manually.
- Categories live in a dropdown; each row has Show only (`cats`) and Hide (`exclude_cats` to the API, `xcats` in the URL).
- Directions remembers the last maps app in localStorage (`locale-directions`); only the destination goes into the link.
- URL query holds filters, sort, selected event (`sel`) and map view (`ll=lat,lon,zoom`), so any state is shareable.
- Font: Plus Jakarta Sans is self-hosted in `static/fonts`.
- SvelteKit is pinned to 2.x (3.x drops `$lib` and `svelte.config.js`).
- Map tiles and style come from tiles.openfreemap.org; place search goes through the API's `/geocode`.
