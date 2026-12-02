<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { env } from '$env/dynamic/public';
	import { fetchCities } from '$lib/api';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { PORTFOLIO } from '$lib/portfolio';
	import { replaceState } from '$app/navigation';
	import Icon from '$lib/components/Icon.svelte';
	import MapView from '$lib/components/MapView.svelte';
	import SearchCard from '$lib/components/SearchCard.svelte';
	import ListPanel from '$lib/components/ListPanel.svelte';
	import EventCard from '$lib/components/EventCard.svelte';
	import Carousel from '$lib/components/Carousel.svelte';
	import LocationMenu from '$lib/components/LocationMenu.svelte';
	import ThemeToggle from '$lib/components/ThemeToggle.svelte';
	import InfoMenu from '$lib/components/InfoMenu.svelte';
	import { App, provideApp } from '$lib/state/app.svelte';
	import { useTheme } from '$lib/state/theme.svelte';
	import { shouldFly } from '$lib/logic/fly';
	import { feedbackHref } from '$lib/logic/feedback';
	import { controlsDock } from '$lib/logic/dock';
	import { readSafeInsets } from '$lib/logic/safearea';
	import { toMetres } from '$lib/logic/filters';
	import { isPoorAccuracy, locationLabel } from '$lib/logic/location';
	import { browserLocale, fmtAccuracy } from '$lib/logic/locale';
	import { defaultView, loadLastView, pickStartView, saveLastView } from '$lib/logic/startview';
	import { decodeState, encodeState, type View } from '$lib/logic/urlstate';
	import type { LatLon, Place } from '$lib/types';

	const app = new App();
	provideApp(app);
	const theme = useTheme();

	// list panel plus its gaps; landscape phones get the narrower panel (see --panel-w in app.css)
	const PANEL_INSET = 432;
	const COMPACT_PANEL_INSET = 332;
	let urlView: View | null = null;
	let startView = $state<View | null>(null);

	let map = $state<ReturnType<typeof MapView>>();
	let list = $state<ReturnType<typeof ListPanel>>();
	let mapReady = false;
	let mobile = $state(false);
	let compact = $state(false);
	let safeTop = $state(0);
	let mounted = $state(false);
	let view = $state<View | null>(null);
	let placeLabel = $state('');
	let notice = $state('');
	let noticeTimer: ReturnType<typeof setTimeout>;
	let picking = $state(false);
	let menuOpen = $state(false);
	let mapH = $state(800);
	let cardH = $state(0);
	let sheetH = $state(0);
	let carouselH = $state(0);

	const metres = $derived(toMetres(app.filters.distMode, app.filters.distVal));
	const radius = $derived(metres !== null && app.ref ? { center: app.ref, metres } : null);
	const cardBottom = $derived(cardH + 12 + safeTop);
	const dock = $derived(controlsDock({ mapH, dockH: app.selected ? carouselH : sheetH, cardBottom }));
	const level = $derived(mobile ? dock.level : 'full');
	const controlsShown = $derived(level !== 'none');
	const panelInset = $derived(compact ? COMPACT_PANEL_INSET : PANEL_INSET);
	const selId = $derived(app.selected?.id ?? null);

	const flyOffset = (): [number, number] =>
		mobile ? [0, -110] : [panelInset / 2, compact ? -Math.round(window.innerHeight * 0.12) : Math.round(window.innerHeight * 0.3)];

	function flyToEvent(p: LatLon) {
		map?.flyTo(p, { zoom: 14, offset: flyOffset() });
	}

	function say(msg: string, ms = 4000) {
		notice = msg;
		clearTimeout(noticeTimer);
		noticeTimer = setTimeout(() => (notice = ''), ms);
	}

	const sourceLabel = () => (app.loc.source ? locationLabel(app.loc.source) : '');

	function locate(fromButton: boolean) {
		if (!navigator.geolocation) {
			if (fromButton) say('Location is not available in this browser.');
			return;
		}
		navigator.geolocation.getCurrentPosition(
			(pos) => {
				// device fixes stay in memory; only a spot the user sets is stored, in this browser
				const acc = Number.isFinite(pos.coords.accuracy) ? pos.coords.accuracy : null;
				if (!app.loc.setDevice({ lat: pos.coords.latitude, lon: pos.coords.longitude }, acc)) return;
				if (fromButton || (mapReady && !urlView)) {
					placeLabel = sourceLabel();
					map?.flyTo(app.user!, { zoom: 14, search: true });
				}
				if (isPoorAccuracy(acc)) say(`Your device places you only within about ${fmtAccuracy(acc, app.locale)}. Open the location menu to set it yourself.`, 8000);
			},
			() => fromButton && say('Location is off. Allow it in your browser to centre the map on you, or set your location by hand.'),
			{ timeout: 8000, maximumAge: 60000 }
		);
	}

	function goToMe() {
		if (app.loc.source === 'manual' && app.user) map?.flyTo(app.user, { zoom: 14, search: true });
		else locate(true);
	}

	function startPicking() {
		menuOpen = false;
		app.closeSelection();
		picking = true;
	}
	const stopPicking = () => (picking = false);

	function setMyLocation(p: LatLon) {
		app.loc.setManual(p);
		picking = false;
		placeLabel = sourceLabel();
		say('Location set. Distances now measure from there.');
	}

	function useCentre() {
		const c = map?.getCentre();
		if (c) setMyLocation(c);
	}

	function resetToDevice() {
		menuOpen = false;
		app.loc.forget();
		placeLabel = '';
		locate(true);
	}

	function forgetLocation() {
		menuOpen = false;
		app.loc.forget();
		placeLabel = '';
		say('Location forgotten.');
	}

	function onWindowKey(e: KeyboardEvent) {
		if (e.key === 'Escape' && menuOpen) menuOpen = false;
		else if (e.key === 'Escape' && picking) stopPicking();
		else if (e.key === 'Enter' && picking) {
			const t = e.target as HTMLElement;
			if (t === document.body || t.closest('.maplibregl-map')) {
				e.preventDefault();
				useCentre();
			}
		}
	}

	function onWindowClick(e: MouseEvent) {
		if (menuOpen && !(e.target as HTMLElement).closest('.zoom, .menu')) menuOpen = false;
	}

	function onready(bounds: [number, number, number, number]) {
		mapReady = true;
		app.centre = { lat: (bounds[1] + bounds[3]) / 2, lon: (bounds[0] + bounds[2]) / 2 };
		if (app.user && !urlView) {
			placeLabel = sourceLabel();
			map?.jumpTo(app.user, 14, true);
		} else app.searchBbox = bounds;
	}

	function onmoveend(i: { view: View; bounds: [number, number, number, number]; byUser: boolean; search: boolean }) {
		view = i.view;
		app.centre = { lat: i.view.lat, lon: i.view.lon };
		saveLastView(i.view);
		if (i.search) {
			app.searchBbox = i.bounds;
			app.moved = false;
		} else if (i.byUser) app.moved = true;
		if (i.byUser) framed = null;
	}

	function searchHere() {
		const b = map?.getBounds();
		if (!b) return;
		app.searchBbox = b;
		app.moved = false;
	}

	function usePlaceAsLocation(p: Place) {
		app.closeSelection();
		app.loc.setManual({ lat: p.lat, lon: p.lon });
		placeLabel = sourceLabel();
		map?.flyTo(p, { zoom: 14, search: true });
		say('Location set. Distances now measure from there.');
	}

	function onplace(p: Place) {
		placeLabel = p.name;
		app.closeSelection();
		map?.flyTo(p, { zoom: 14, search: true });
	}

	function selectFromUi(id: number) {
		app.pickEvent(id);
	}

	onMount(() => {
		const url = page.url.searchParams;
		const st = decodeState(url);
		app.filters = st.filters;
		app.sort = st.sort;
		app.sel = st.sel;
		urlView = st.view;

		const mq = matchMedia('(max-width: 768px)');
		const cq = matchMedia('(min-width: 769px) and (max-height: 500px)');
		const onMq = () => {
			mobile = mq.matches;
			compact = cq.matches;
			safeTop = readSafeInsets().top;
		};
		onMq();
		mq.addEventListener('change', onMq);
		cq.addEventListener('change', onMq);
		const tick = setInterval(() => (app.now = new Date()), 30000);

		app.locale = browserLocale();
		app.setup();
		if (!app.loc.restore()) locate(false);
		resolveStartView();
		mounted = true;
		return () => {
			mq.removeEventListener('change', onMq);
			cq.removeEventListener('change', onMq);
			clearInterval(tick);
			clearTimeout(noticeTimer);
		};
	});

	async function resolveStartView() {
		const picked = pickStartView({ url: urlView, user: app.user, saved: loadLastView() });
		if (picked) {
			startView = picked;
			return;
		}
		const cities = await fetchCities().catch(() => []);
		startView = defaultView(env.PUBLIC_DEFAULT_VIEW, cities, env.PUBLIC_DEFAULT_CITY);
	}

	// fetch events whenever the effective query changes
	$effect(() => {
		const p = app.params;
		if (!p || !mounted) return;
		// status is read untracked: load() flips it, and tracking it here refetches forever
		const t = setTimeout(() => untrack(() => app.load(p)), untrack(() => app.status) === 'idle' ? 0 : 200);
		return () => clearTimeout(t);
	});

	// shareable URL
	$effect(() => {
		if (!mounted) return;
		const qs = encodeState({ filters: app.filters, sort: app.sort, sel: app.sel, view });
		const t = setTimeout(() => replaceState(`?${qs}`, {}), 300);
		return () => clearTimeout(t);
	});

	// bring a newly selected event into the free part of the map
	let framed: LatLon | null = null;
	$effect(() => {
		if (selId === null) {
			framed = null;
			return;
		}
		untrack(() => {
			const e = app.selected;
			if (!e) return;
			const p = { lat: e.next.lat, lon: e.next.lon };
			if (!shouldFly(framed, p)) return;
			framed = p;
			flyToEvent(p);
		});
	});

	const carouselItems = $derived(app.cluster ? app.shown : app.selected ? [app.selected] : []);
	const carouselTitle = $derived.by(() => {
		if (app.cluster) {
			const names = [...new Set(app.shown.map((e) => e.venue?.name).filter(Boolean))];
			return names.length === 1 ? names[0]! : `${app.shown.length} events nearby`;
		}
		return app.selected?.venue?.name ?? app.selected?.title ?? '';
	});
</script>

<svelte:window onkeydown={onWindowKey} onclick={onWindowClick} />

<main bind:clientHeight={mapH} style={mobile ? `--card-b:${cardBottom}px;--dock-b:${dock.bottom}px` : ''}>
	{#if startView}
		<MapView
			bind:this={map}
			initial={startView}
			theme={theme.value}
			events={app.events}
			selectedId={app.sel}
			{radius}
			user={app.user}
			accuracy={app.loc.source === 'device' ? app.loc.accuracy : null}
			{picking}
			onpick={setMyLocation}
			{onready}
			{onmoveend}
			onpin={(id) => !picking && app.pickPin(id)}
			oncluster={(ids) => !picking && app.pickCluster(ids)}
			onblank={() => app.closeSelection()}
			ontap={() => mobile && list?.collapse()}
			cardInset={mobile ? 0 : panelInset}
			card={mobile || !app.selected ? undefined : card}
		/>
	{/if}

	<div class="brands">
		<a class="brand floating" href={resolve('/')} aria-label="Locale home">
			<svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 22s7-6.2 7-12a7 7 0 1 0-14 0c0 5.8 7 12 7 12z" fill="#9C86D6" /><circle cx="12" cy="10" r="2.6" fill="var(--surface)" /></svg>
			<span>locale</span>
		</a>
		{#if PORTFOLIO}
			<a class="playtest floating" href={resolve('/about')} aria-label="Portfolio demo: about this project"><span class="full">Portfolio demo</span><span class="short">Demo</span></a>
		{:else}
			<a class="playtest floating" href={feedbackHref()} aria-label="Playtest · Send feedback"><span class="full">Playtest · Send feedback</span><span class="short">Feedback</span></a>
		{/if}
	</div>

	<SearchCard mobile={mobile || compact} {placeLabel} bind:height={cardH} {onplace} onuseplace={usePlaceAsLocation} onlocate={goToMe} />

	<div class="theme"><ThemeToggle /></div>
	{#if controlsShown}
	<div class="zoom floating" class:zoomonly={level === 'zoom'} role="group" aria-label="Map controls">
		<button type="button" aria-label="Zoom in" onclick={() => map?.zoomBy(1)}>+</button>
		<button type="button" class="zout" aria-label="Zoom out" onclick={() => map?.zoomBy(-1)}>&#8722;</button>
		{#if level !== 'zoom'}
			<button type="button" class="loc" class:last={level === 'locate'} aria-label="Go to my location" onclick={goToMe}><Icon name="locate" size={18} /></button>
			{#if level !== 'locate'}
				<button type="button" class="setloc" aria-label="Set or reset my location" aria-haspopup="true" aria-expanded={menuOpen} onclick={() => (menuOpen = !menuOpen)}><Icon name="target" size={18} /></button>
			{/if}
		{/if}
	</div>
	{#if level === 'full' && !picking}<InfoMenu />{/if}
	{/if}
	{#if menuOpen && (level === 'full' || level === 'group')}
		<LocationMenu source={app.loc.source} accuracy={app.loc.accuracy} locale={app.locale} onset={startPicking} onreset={resetToDevice} onforget={forgetLocation} />
	{/if}

	{#if picking}
		<div class="pickbar floating" role="status">
			<span>Click the map or drag the blue dot to set where you are. Or pan the map and press Enter.</span>
			<button type="button" class="btn-primary" onclick={useCentre}>Use map centre</button>
			<button type="button" class="btn-ghost" onclick={stopPicking}>Cancel</button>
		</div>
	{/if}

	{#if app.moved && !picking}
		<button type="button" class="here floating" onclick={searchHere}><Icon name="refresh" size={14} />Search this area</button>
	{/if}
	{#if notice}<div class="notice floating" role="status">{notice}</div>{/if}

	<ListPanel bind:this={list} {mobile} bind:height={sheetH} hidden={mobile && !!app.selected} onselect={selectFromUi} onretry={() => app.params && app.load(app.params)} />
	{#if mobile && app.selected}
		<Carousel bind:height={carouselH} items={carouselItems} selId={app.sel} title={carouselTitle} now={app.now} onselect={(id) => app.pickEvent(id)} onclose={() => app.closeSelection()} />
	{/if}

	<div class="attr" hidden={!controlsShown}>&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a> &middot; <a href="https://openfreemap.org" target="_blank" rel="noopener noreferrer">OpenFreeMap</a> &middot; <a href="https://www.openmaptiles.org/" target="_blank" rel="noopener noreferrer">&copy; OpenMapTiles</a></div>
</main>

{#snippet card()}
	{#if app.selected}
		<EventCard
			event={app.selected}
			now={app.now}
			position={Math.max(app.selIndex, 0)}
			total={app.cluster ? app.shown.length : 1}
			onclose={() => app.closeSelection()}
			onstep={(d) => app.step(d)}
		/>
	{/if}
{/snippet}

<style>
	main {
		position: fixed;
		inset: 0;
		overflow: hidden;
	}
	.brands {
		position: absolute;
		z-index: 31;
		left: calc(24px + env(safe-area-inset-left));
		top: var(--edge-t);
		display: flex;
		gap: 8px;
	}
	.brand {
		display: flex;
		align-items: center;
		gap: 8px;
		height: 48px;
		padding: 0 18px 0 14px;
		border-radius: 999px;
		box-shadow: 0 8px 24px rgba(var(--shadow), 0.12);
	}
	.brand span {
		font-size: 20px;
		font-weight: 800;
		letter-spacing: -0.04em;
	}
	.playtest {
		display: flex;
		align-items: center;
		height: 48px;
		padding: 0 16px;
		border-radius: 999px;
		font-size: 13px;
		font-weight: 700;
		color: var(--muted);
		white-space: nowrap;
		box-shadow: 0 8px 24px rgba(var(--shadow), 0.12);
	}
	.playtest .short {
		display: none;
	}
	.theme {
		position: absolute;
		z-index: 31;
		right: calc(24px + env(safe-area-inset-right));
		top: var(--edge-t);
	}
	.zoom {
		position: absolute;
		z-index: 31;
		right: calc(24px + env(safe-area-inset-right));
		top: var(--below-t);
		display: flex;
		flex-direction: column;
		border-radius: 14px;
		overflow: hidden;
		box-shadow: 0 6px 20px rgba(var(--shadow), 0.12);
	}
	.zoom button {
		width: 48px;
		height: 44px;
		display: flex;
		align-items: center;
		justify-content: center;
		border: 0;
		border-bottom: 1px solid var(--border);
		background: transparent;
		font-size: 20px;
		color: var(--text);
	}
	.zoom .loc {
		color: var(--you);
	}
	.zoom .setloc,
	.zoom .loc.last,
	.zoom.zoomonly .zout {
		border-bottom: 0;
	}
	.zoom .setloc {
		color: var(--you);
	}
	.pickbar {
		position: absolute;
		z-index: 29;
		top: calc(150px + env(safe-area-inset-top));
		left: calc(var(--inset-l) + (100% - var(--inset-l) - var(--inset-r)) / 2);
		transform: translateX(-50%);
		width: max-content;
		max-width: calc(100% - var(--inset-l) - var(--inset-r) - 24px);
		padding: 10px 10px 10px 18px;
		display: flex;
		align-items: center;
		gap: 10px;
		border-radius: 20px;
		font-size: 13px;
		font-weight: 600;
		box-shadow: 0 8px 24px rgba(var(--shadow), 0.16);
	}
	.pickbar :global(button) {
		height: 36px;
		padding: 0 14px;
		font-size: 13px;
		white-space: nowrap;
	}
	.here {
		position: absolute;
		z-index: 29;
		top: calc(150px + env(safe-area-inset-top));
		left: calc(var(--inset-l) + (100% - var(--inset-l) - var(--inset-r)) / 2);
		transform: translateX(-50%);
		height: 40px;
		padding: 0 16px;
		display: flex;
		align-items: center;
		gap: 8px;
		border-radius: 999px;
		font-size: 13px;
		font-weight: 700;
		color: var(--text);
	}
	.notice {
		position: absolute;
		z-index: 60;
		left: 50%;
		bottom: calc(24px + env(safe-area-inset-bottom));
		transform: translateX(-50%);
		max-width: calc(100% - 32px);
		padding: 10px 16px;
		border-radius: 12px;
		font-size: 13px;
		font-weight: 600;
	}
	.attr {
		position: absolute;
		z-index: 10;
		right: 12px;
		bottom: 8px;
		font-size: 10px;
		color: var(--faint);
	}
	.attr a {
		text-decoration: underline;
		white-space: nowrap;
	}
	@media (min-width: 769px) and (max-height: 500px) {
		.playtest .full {
			display: none;
		}
		.playtest .short {
			display: inline;
		}
		.pickbar,
		.here {
			top: calc(130px + env(safe-area-inset-top));
		}
	}
	@media (max-width: 768px) {
		.brands,
		.theme {
			display: none;
		}
		.zoom {
			right: calc(12px + env(safe-area-inset-right));
			top: auto;
			bottom: var(--dock-b, 144px);
		}
		.zoom button {
			width: 44px;
		}
		.here {
			left: 50%;
			top: calc(var(--card-b, 130px) + 8px);
		}
		.pickbar {
			left: calc(12px + env(safe-area-inset-left));
			right: calc(68px + env(safe-area-inset-right));
			top: calc(var(--card-b, 130px) + 8px);
			width: auto;
			max-width: none;
			transform: none;
			flex-wrap: wrap;
		}
		.notice {
			left: calc(12px + env(safe-area-inset-left));
			bottom: calc(var(--dock-b, 144px) + 32px);
			max-width: calc(100% - 80px - env(safe-area-inset-left) - env(safe-area-inset-right));
			transform: none;
		}
		.attr {
			right: auto;
			left: calc(12px + env(safe-area-inset-left));
			top: auto;
			bottom: calc(var(--dock-b, 144px) - 6px);
			max-width: calc(100% - 76px);
			line-height: 1.3;
			padding: 2px 6px;
			border-radius: 6px;
			background: color-mix(in srgb, var(--surface) 80%, transparent);
		}
	}
</style>
