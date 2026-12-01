<script lang="ts">
	import 'maplibre-gl/dist/maplibre-gl.css';
	import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url';
	import { onMount, type Snippet } from 'svelte';
	import type { GeoJSONSource, Map as MlMap, Marker, StyleSpecification } from 'maplibre-gl';
	import type { Theme } from '$lib/logic/theme';
	import type { BBox, EventItem, LatLon } from '$lib/types';
	import { circleRing, ringBounds, spreadMetres } from '$lib/logic/geo';
	import { isBlankTap } from '$lib/logic/blanktap';
	import { placeCard, placementStyle } from '$lib/logic/cardpos';
	import { PALETTES, STYLE_URLS } from '$lib/map/palette';
	import { restyle } from '$lib/map/restyle';
	import { ICON_KEYS, clusterCounters, clusterIconExpression, clusterRadius, iconKey } from '$lib/logic/categoryIcons';
	import { renderIcon } from '$lib/map/icons';
	import type { View } from '$lib/logic/urlstate';
	import { readSafeInsets, type SafeInsets } from '$lib/logic/safearea';

	export interface MoveInfo {
		view: View;
		bounds: BBox;
		byUser: boolean;
		search: boolean;
	}
	export interface FlyOpts {
		zoom?: number;
		offset?: [number, number];
		/** treat the resulting move as a fresh search */
		search?: boolean;
		byUser?: boolean;
	}

	let {
		initial,
		theme,
		events,
		selectedId,
		radius,
		user,
		accuracy = null,
		picking = false,
		onpick,
		onready,
		onmoveend,
		onpin,
		oncluster,
		onblank,
		ontap,
		card,
		cardInset = 0
	}: {
		initial: View;
		theme: Theme;
		events: EventItem[];
		selectedId: number | null;
		radius: { center: LatLon; metres: number } | null;
		user: LatLon | null;
		/** metres; drawn as a faint circle around the user when the browser reported one */
		accuracy?: number | null;
		/** the next click, or a drag of the blue dot, chooses the user's location */
		picking?: boolean;
		onpick?: (p: LatLon) => void;
		onready: (bounds: BBox) => void;
		onmoveend: (info: MoveInfo) => void;
		onpin: (id: number) => void;
		oncluster: (ids: number[]) => void;
		/** a click on empty map */
		onblank?: () => void;
		/** any tap on the map, including on a pin or cluster; not while picking (drags do not fire click) */
		ontap?: () => void;
		card?: Snippet;
		/** left inset (px) the on-map card must stay clear of */
		cardInset?: number;
	} = $props();

	let el: HTMLDivElement;
	let wrap: HTMLDivElement;
	let map: MlMap | undefined;
	let ml: typeof import('maplibre-gl');
	let ready = $state(false);
	let failed = $state('');
	let currentTheme: Theme | null = null;
	let youMarker: Marker | undefined;
	const styles = new Map<Theme, StyleSpecification>();

	const SAME_PLACE_M = 30;
	const ICON_PX = 20;
	const INK = '#1A1324';
	const icons = new Map<Theme, [string, ImageData][]>();

	async function iconsFor(t: Theme): Promise<[string, ImageData][]> {
		let set = icons.get(t);
		if (!set) {
			const selInk = PALETTES[t].surface;
			set = await Promise.all(
				ICON_KEYS.flatMap((k) => [
					renderIcon(k, INK, ICON_PX * 2).then((d): [string, ImageData] => [`ic-${k}`, d]),
					renderIcon(k, selInk, ICON_PX * 2).then((d): [string, ImageData] => [`ic-${k}-s`, d])
				])
			);
			icons.set(t, set);
		}
		return set;
	}

	const imageName = (key: any, sel: any): any => ['concat', 'ic-', key, ['case', ['==', sel, 1], '-s', '']];

	async function styleFor(t: Theme): Promise<StyleSpecification> {
		let s = styles.get(t);
		if (!s) {
			const res = await fetch(STYLE_URLS[t]);
			if (!res.ok) throw new Error(`Map style failed to load (${res.status})`);
			s = restyle(await res.json(), PALETTES[t]);
			styles.set(t, s);
		}
		return s;
	}

	const boundsOf = (m: MlMap): BBox => {
		const b = m.getBounds();
		return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
	};

	function addOverlay() {
		if (!map || map.getSource('events')) return;
		const pal = PALETTES[theme];
		const notCluster: any = ['!', ['has', 'point_count']];
		for (const [name, data] of icons.get(theme) ?? []) if (!map.hasImage(name)) map.addImage(name, data, { pixelRatio: 2 });
		map.addSource('radius', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
		map.addLayer({ id: 'radius-fill', type: 'fill', source: 'radius', paint: { 'fill-color': pal.accent, 'fill-opacity': 0.1 } });
		map.addLayer({ id: 'radius-line', type: 'line', source: 'radius', paint: { 'line-color': pal.accent, 'line-opacity': 0.8, 'line-width': 2, 'line-dasharray': [3, 2] } });

		map.addSource('accuracy', { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
		map.addLayer({ id: 'accuracy-fill', type: 'fill', source: 'accuracy', paint: { 'fill-color': pal.you, 'fill-opacity': 0.08 } });
		map.addLayer({ id: 'accuracy-line', type: 'line', source: 'accuracy', paint: { 'line-color': pal.you, 'line-opacity': 0.3, 'line-width': 1 } });

		map.addSource('events', {
			type: 'geojson',
			data: { type: 'FeatureCollection', features: [] },
			cluster: true,
			clusterRadius: 40,
			clusterMaxZoom: 20,
			maxzoom: 22,
			clusterProperties: { hasSel: ['max', ['get', 'sel']], ...clusterCounters() }
		});
		map.addLayer({ id: 'cluster-halo', type: 'circle', source: 'events', filter: ['all', ['has', 'point_count'], ['==', ['get', 'hasSel'], 1]], paint: { 'circle-color': pal.accent, 'circle-opacity': 0.35, 'circle-radius': clusterRadius(7) } });
		map.addLayer({ id: 'pin-halo', type: 'circle', source: 'events', filter: ['all', notCluster, ['==', ['get', 'sel'], 1]], paint: { 'circle-color': pal.accent, 'circle-opacity': 0.35, 'circle-radius': 21 } });
		map.addLayer({
			id: 'clusters', type: 'circle', source: 'events', filter: ['has', 'point_count'],
			paint: {
				'circle-color': ['case', ['==', ['get', 'hasSel'], 1], pal.accentText, pal.accent],
				'circle-radius': clusterRadius(),
				'circle-stroke-width': 3, 'circle-stroke-color': pal.surface
			}
		});
		map.addLayer({
			id: 'cluster-count', type: 'symbol', source: 'events', filter: ['has', 'point_count'],
			layout: {
				'icon-image': imageName(clusterIconExpression(), ['get', 'hasSel']),
				'icon-allow-overlap': true, 'icon-ignore-placement': true, 'icon-offset': [0, -8],
				'text-field': ['get', 'point_count_abbreviated'], 'text-font': ['Noto Sans Bold'], 'text-size': 12,
				'text-offset': [0, 0.9], 'text-allow-overlap': true, 'text-ignore-placement': true
			},
			paint: { 'text-color': ['case', ['==', ['get', 'hasSel'], 1], pal.surface, '#1A1324'] }
		});
		map.addLayer({
			id: 'pins', type: 'circle', source: 'events', filter: notCluster,
			paint: {
				'circle-color': ['case', ['==', ['get', 'sel'], 1], pal.accentText, pal.accent],
				'circle-radius': ['case', ['==', ['get', 'sel'], 1], 15, 13],
				'circle-stroke-width': 3, 'circle-stroke-color': pal.surface
			}
		});

		map.addLayer({
			id: 'pin-icons', type: 'symbol', source: 'events', filter: notCluster,
			layout: { 'icon-image': imageName(['get', 'cat'], ['get', 'sel']), 'icon-allow-overlap': true, 'icon-ignore-placement': true }
		});

		for (const id of ['clusters', 'pins']) {
			map.on('mouseenter', id, () => map && (map.getCanvas().style.cursor = 'pointer'));
			map.on('mouseleave', id, () => map && (map.getCanvas().style.cursor = ''));
		}
		map.on('click', 'pins', (e) => {
			const id = e.features?.[0]?.properties?.id;
			if (typeof id === 'number') onpin(id);
		});
		map.on('click', 'clusters', async (e) => {
			const f = e.features?.[0];
			if (!map || !f) return;
			const src = map.getSource('events') as GeoJSONSource;
			const cid = f.properties.cluster_id as number;
			const leaves = await src.getClusterLeaves(cid, 500, 0);
			const pts = leaves.map((l) => {
				const [lon, lat] = (l.geometry as unknown as { coordinates: number[] }).coordinates;
				return { lat, lon };
			});
			if (spreadMetres(pts) <= SAME_PLACE_M) {
				oncluster(leaves.map((l) => l.properties?.id as number));
			} else {
				const zoom = await src.getClusterExpansionZoom(cid);
				map.easeTo({ center: (f.geometry as unknown as { coordinates: [number, number] }).coordinates, zoom: Math.min(zoom + 0.5, 19) }, { byUser: true });
			}
		});
		syncEvents();
		syncRadius();
		syncAccuracy();
	}

	function syncEvents() {
		const src = map?.getSource('events') as GeoJSONSource | undefined;
		src?.setData({
			type: 'FeatureCollection',
			features: events.map((e) => ({
				type: 'Feature',
				properties: { id: e.id, sel: e.id === selectedId ? 1 : 0, cat: iconKey(e.categories) },
				geometry: { type: 'Point', coordinates: [e.next.lon, e.next.lat] }
			}))
		});
	}

	let lastRadiusKey = '';
	function syncRadius() {
		const src = map?.getSource('radius') as GeoJSONSource | undefined;
		if (!src) return;
		src.setData(
			radius
				? { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [circleRing(radius.center, radius.metres)] } }
				: { type: 'FeatureCollection', features: [] }
		);
	}

	function syncAccuracy() {
		const src = map?.getSource('accuracy') as GeoJSONSource | undefined;
		if (!src) return;
		src.setData(
			user && accuracy
				? { type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [circleRing(user, accuracy)] } }
				: { type: 'FeatureCollection', features: [] }
		);
	}

	function syncUser() {
		if (!map || !ml) return;
		if (!user) {
			youMarker?.remove();
			youMarker = undefined;
			return;
		}
		if (!youMarker) {
			const dot = document.createElement('div');
			dot.className = 'you-dot';
			dot.setAttribute('role', 'img');
			dot.setAttribute('aria-label', 'You are here');
			dot.innerHTML = '<span class="pulse"></span><span class="core"></span>';
			youMarker = new ml.Marker({ element: dot }).setLngLat([user.lon, user.lat]).addTo(map);
			youMarker.on('dragend', () => {
				const c = youMarker!.getLngLat();
				onpick?.({ lat: c.lat, lon: c.lng });
			});
		} else youMarker.setLngLat([user.lon, user.lat]);
		youMarker.setDraggable(picking);
	}

	export function getCentre(): LatLon | null {
		const c = map?.getCenter();
		return c ? { lat: c.lat, lon: c.lng } : null;
	}

	export function flyTo(p: LatLon, o: FlyOpts = {}) {
		if (!map) return;
		map.easeTo(
			{ center: [p.lon, p.lat], zoom: Math.max(map.getZoom(), o.zoom ?? 0), offset: o.offset ?? [0, 0], duration: 600 },
			{ search: !!o.search, byUser: !!o.byUser }
		);
	}
	export function jumpTo(p: LatLon, zoom?: number, search = false) {
		if (!map) return;
		map.jumpTo({ center: [p.lon, p.lat], zoom: zoom ?? map.getZoom() }, { search });
	}
	export function zoomBy(d: number) {
		map?.easeTo({ zoom: map.getZoom() + d, duration: 200 }, { byUser: true });
	}
	export function getBounds(): BBox | null {
		return map ? boundsOf(map) : null;
	}

	// on-map card placement, in container pixels
	let pos = $state<{ x: number; y: number } | null>(null);
	let box = $state({ w: 0, h: 0 });
	let safe = $state<SafeInsets>({ top: 0, right: 0, bottom: 0, left: 0 });
	let cardH = $state(0);
	const selectedEvent = $derived(events.find((e) => e.id === selectedId) ?? null);

	function place() {
		if (!map || !selectedEvent) {
			pos = null;
			return;
		}
		const p = map.project([selectedEvent.next.lon, selectedEvent.next.lat]);
		pos = { x: p.x, y: p.y };
		box = { w: wrap.clientWidth, h: wrap.clientHeight };
		safe = readSafeInsets();
	}
	let raf = 0;
	const schedulePlace = () => {
		cancelAnimationFrame(raf);
		raf = requestAnimationFrame(place);
	};

	const GAP = 28;
	// search card bottom, right-hand map controls, small bottom margin
	const INSETS = { top: 136, right: 84, bottom: 16 };
	// landscape phones: tighter top edge, and the card may shrink further and scroll
	const short = $derived(box.h > 0 && box.h <= 500);
	const cardStyle = $derived.by(() => {
		if (!pos) return '';
		const insets = {
			top: (short ? 124 : INSETS.top) + safe.top,
			right: INSETS.right + safe.right,
			bottom: (short ? 8 : INSETS.bottom) + safe.bottom,
			left: cardInset + 8 + safe.left
		};
		return placementStyle(placeCard({ pin: pos, box, cardH, insets, maxWidth: 460, gap: GAP, minHeight: short ? 140 : undefined }));
	});

	onMount(() => {
		let disposed = false;
		(async () => {
			try {
				ml = await import('maplibre-gl');
				ml.setWorkerUrl(workerUrl);
				const [style] = await Promise.all([styleFor(theme), iconsFor(theme)]);
				if (disposed) return;
				currentTheme = theme;
				map = new ml.Map({
					container: el,
					style,
					center: [initial.lon, initial.lat],
					zoom: initial.zoom,
					attributionControl: false,
					dragRotate: false,
					pitchWithRotate: false,
					maxPitch: 0,
					maxZoom: 19
				});
				map.touchZoomRotate.disableRotation();
				map.on('style.load', addOverlay);
				map.on('move', schedulePlace);
				map.on('click', (e) => {
					if (picking) onpick?.({ lat: e.lngLat.lat, lon: e.lngLat.lng });
					else ontap?.();
					const onFeature = map!.queryRenderedFeatures(e.point, { layers: ['pins', 'clusters'] }).length > 0;
					if (isBlankTap({ picking, onCanvas: e.originalEvent.target === map!.getCanvas(), onFeature })) onblank?.();
				});
				map.on('moveend', (e) => {
					const c = map!.getCenter();
					const ev = e as unknown as { originalEvent?: unknown; byUser?: boolean; search?: boolean };
					onmoveend({
						view: { lat: c.lat, lon: c.lng, zoom: map!.getZoom() },
						bounds: boundsOf(map!),
						byUser: !!(ev.originalEvent || ev.byUser),
						search: !!ev.search
					});
				});
				map.on('load', () => {
					ready = true;
					syncUser();
					place();
					onready(boundsOf(map!));
				});
				map.on('error', (e) => {
					if (!ready) failed = e.error?.message ?? 'The map failed to load';
				});
			} catch (e) {
				failed = e instanceof Error ? e.message : 'The map failed to load';
			}
		})();
		return () => {
			disposed = true;
			cancelAnimationFrame(raf);
			map?.remove();
		};
	});

	$effect(() => {
		events;
		selectedId;
		if (ready) syncEvents();
	});
	$effect(() => {
		const r = radius;
		if (!ready) return;
		syncRadius();
		const key = r ? `${r.center.lat},${r.center.lon},${r.metres}` : '';
		if (r && key !== lastRadiusKey) {
			map!.fitBounds(ringBounds(circleRing(r.center, r.metres, 16)), { padding: { top: 180, bottom: 60, left: cardInset + 40, right: 80 }, maxZoom: 17, duration: 600 }, { byUser: false });
		}
		lastRadiusKey = key;
	});
	$effect(() => {
		user;
		picking;
		if (ready) syncUser();
	});
	$effect(() => {
		user;
		accuracy;
		if (ready) syncAccuracy();
	});
	$effect(() => {
		if (ready) map!.getCanvas().style.cursor = picking ? 'crosshair' : '';
	});
	$effect(() => {
		selectedEvent;
		if (ready) place();
	});
	$effect(() => {
		const t = theme;
		if (!ready || !map || t === currentTheme) return;
		currentTheme = t;
		Promise.all([styleFor(t), iconsFor(t)])
			.then(([s]) => map?.setStyle(s, { diff: false }))
			.catch((e) => (failed = e instanceof Error ? e.message : 'Map style failed'));
	});
</script>

<div class="wrap" bind:this={wrap}>
	<div class="map" bind:this={el} role="application" aria-label="Map of events"></div>
	{#if picking}
		<div class="crosshair" aria-hidden="true"></div>
	{/if}
	{#if card && selectedEvent && pos}
		<div class="card-pos" style={cardStyle} bind:clientHeight={cardH}>
			{@render card()}
		</div>
	{/if}
	{#if !ready && !failed}
		<div class="veil" role="status">Loading map</div>
	{/if}
	{#if failed}
		<div class="veil" role="alert">{failed}</div>
	{/if}
</div>

<style>
	.wrap {
		position: absolute;
		inset: 0;
		overflow: hidden;
	}
	.map {
		width: 100%;
		height: 100%;
		background: var(--bg);
	}
	.map :global(.maplibregl-canvas) {
		outline: none;
	}
	.veil {
		position: absolute;
		inset: 0;
		display: flex;
		align-items: center;
		justify-content: center;
		pointer-events: none;
		color: var(--muted);
		font-size: 14px;
		font-weight: 600;
	}
	.card-pos {
		position: absolute;
		z-index: 25;
		display: flex;
		flex-direction: column;
	}
	.crosshair {
		position: absolute;
		left: 50%;
		top: 50%;
		width: 22px;
		height: 22px;
		margin: -11px 0 0 -11px;
		pointer-events: none;
		background:
			linear-gradient(var(--you), var(--you)) center / 2px 100% no-repeat,
			linear-gradient(var(--you), var(--you)) center / 100% 2px no-repeat;
		opacity: 0.8;
	}
	:global(.you-dot) {
		position: relative;
		width: 14px;
		height: 14px;
	}
	:global(.you-dot .core) {
		position: absolute;
		inset: 0;
		border-radius: 50%;
		background: var(--you);
		border: 3px solid var(--surface);
		box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25);
	}
	:global(.you-dot .pulse) {
		position: absolute;
		left: 50%;
		top: 50%;
		width: 18px;
		height: 18px;
		border-radius: 50%;
		background: var(--you);
		animation: pulse 2.4s ease-out infinite;
	}
	@keyframes pulse {
		0% {
			transform: translate(-50%, -50%) scale(0.6);
			opacity: 0.55;
		}
		100% {
			transform: translate(-50%, -50%) scale(2.4);
			opacity: 0;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		:global(.you-dot .pulse) {
			animation: none;
			opacity: 0.25;
		}
	}
</style>
