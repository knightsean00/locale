<script lang="ts">
	import Icon from './Icon.svelte';
	import { useApp } from '$lib/state/app.svelte';
	import { SORTS, walkMinutes, type Sort } from '$lib/logic/filters';
	import { feedbackHref } from '$lib/logic/feedback';
	import { PORTFOLIO } from '$lib/portfolio';
	import { nearestSnap, nextSnap, type Snap } from '$lib/logic/sheet';
	import { whenParts, priceLabel, seriesLabel, startBadge } from '$lib/logic/format';
	import { readSafeInsets } from '$lib/logic/safearea';

	let { mobile, hidden = false, height = $bindable(0), onselect, onretry }: { mobile: boolean; hidden?: boolean; height?: number; onselect: (id: number) => void; onretry: () => void } = $props();
	const app = useApp();

	let sortOpen = $state(false);
	const sortDef = $derived(SORTS.find((s) => s.key === app.sort) ?? SORTS[0]);

	const venueNames = $derived([...new Set(app.shown.map((e) => e.venue?.name).filter(Boolean))]);
	const title = $derived(app.cluster ? (venueNames.length === 1 ? venueNames[0]! : `${app.shown.length} events nearby`) : 'Near you this week');
	const sub = $derived(
		app.status === 'error' ? 'Could not load events'
		: app.status === 'too_large' ? 'Zoom in to see events'
		: app.status !== 'ready' && app.events.length === 0 ? 'Loading events'
		: app.cluster ? `${app.shown.length} events · step through them on the map`
		: `${app.shown.length} ${app.shown.length === 1 ? 'event' : 'events'} in this area`
	);

	function toggleSort() {
		// the menu opens downwards and would run off the screen under the peek-height sheet
		if (mobile && snap === 'peek') snap = 'half';
		sortOpen = !sortOpen;
	}

	function pickSort(s: Sort) {
		app.sort = s;
		sortOpen = false;
	}

	let listEl: HTMLDivElement;
	$effect(() => {
		const id = app.sel;
		if (id === null || !listEl) return;
		listEl.querySelector<HTMLElement>(`[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' });
	});

	// bottom sheet (mobile)
	let vh = $state(800);
	let safeTop = $state(0);
	// the search card sits below the top inset; keep the full snap clear of it
	$effect(() => {
		vh;
		safeTop = readSafeInsets().top;
	});
	let snap = $state<Snap>('half');
	/** drop the sheet to its peek height, e.g. when the map is tapped */
	export function collapse() {
		snap = 'peek';
	}
	let dragH = $state<number | null>(null);
	let drag: { y: number; h: number; moved: boolean } | null = null;
	const PEEK = 132;
	const snapH = $derived({ peek: PEEK, half: Math.round(vh * 0.5), full: vh - 150 - safeTop });
	const sheetH = $derived(dragH ?? snapH[snap]);

	const TAP_PX = 4;
	// controls inside the header keep their own click behaviour
	const isControl = (t: EventTarget | null) => !!(t as HTMLElement).closest('button:not(.grab), a, input');

	function onDown(e: PointerEvent) {
		if (e.pointerType === 'mouse' && e.button !== 0) return;
		if (isControl(e.target)) return;
		drag = { y: e.clientY, h: sheetH, moved: false };
	}
	function onMove(e: PointerEvent) {
		if (!drag) return;
		const dy = drag.y - e.clientY;
		if (Math.abs(dy) > TAP_PX) drag.moved = true;
		if (drag.moved) dragH = Math.min(Math.max(drag.h + dy, PEEK), snapH.full);
	}
	function onUp() {
		if (!drag) return;
		snap = drag.moved && dragH !== null ? nearestSnap(dragH, snapH) : nextSnap(snap);
		dragH = null;
		drag = null;
	}
	// keyboard activation of the handle (pointer taps are handled by onUp)
	function onGrabClick(e: MouseEvent) {
		if (e.detail === 0) snap = nextSnap(snap);
	}

	function onWindowClick(e: MouseEvent) {
		if (sortOpen && !(e.target as HTMLElement).closest('.sort')) sortOpen = false;
	}
</script>

<svelte:window bind:innerHeight={vh} onpointermove={onMove} onpointerup={onUp} onpointercancel={onUp} onclick={onWindowClick} onkeydown={(e) => e.key === 'Escape' && (sortOpen = false)} />

<section class="panel floating" bind:clientHeight={height} class:sheet={mobile} class:hidden aria-label="Events" style={mobile ? `height:${sheetH}px` : ''}>
	<!-- svelte-ignore a11y_no_static_element_interactions: pointer drag; the handle button is the keyboard equivalent -->
	<div
		class="head" class:draggable={mobile}
		onpointerdown={mobile ? onDown : undefined}
	>
	{#if mobile}
		<button type="button" class="grab" aria-label="Resize event list" onclick={onGrabClick}><span></span></button>
	{/if}
	<div class="top">
		{#if app.cluster}
			<button type="button" class="round-btn back" aria-label="Back to all events" onclick={() => (app.cluster = null)}><Icon name="chevron-left" /></button>
		{/if}
		<div class="heads">
			<div class="title">{title}</div>
			<div class="sub" role="status">{sub}</div>
		</div>
		{#if mobile && !PORTFOLIO}
			<a class="sortbtn fbk" href={feedbackHref()}>Feedback</a>
		{/if}
		<div class="sort">
			<button type="button" class="sortbtn" aria-haspopup="listbox" aria-expanded={sortOpen} onclick={toggleSort}>
				<Icon name="sort" size={14} />{sortDef.short}
			</button>
			{#if sortOpen}
				<div class="menu floating" role="listbox" aria-label="Sort events">
					{#each SORTS as o}
						<button type="button" role="option" aria-selected={app.sort === o.key} class:on={app.sort === o.key} onclick={() => pickSort(o.key)}>{o.label}</button>
					{/each}
				</div>
			{/if}
		</div>
	</div>
	</div>

	<div class="list" bind:this={listEl} class:locked={mobile && snap === 'peek'}>
		{#if app.status === 'error'}
			<div class="state">
				<div class="h">Could not load events</div>
				<div class="p">{app.error}</div>
				<button type="button" class="btn-primary" onclick={onretry}>Try again</button>
			</div>
		{:else if app.status === 'too_large'}
			<div class="state">
				<div class="h">Zoom in to see events</div>
				<div class="p">There is too much map in view to list what is on. Zoom in or search for a place to see events.</div>
			</div>
		{:else if app.events.length === 0 && app.status !== 'ready'}
			{#each [0, 1, 2, 3] as i (i)}
				<div class="skel" aria-hidden="true"><span class="tile"></span><span class="lines"><i></i><i></i><i></i></span></div>
			{/each}
		{:else if app.shown.length === 0}
			<div class="state">
				<div class="h">Nothing matches these filters</div>
				<div class="p">Try a wider distance, a longer time range or a different day, or search another area.</div>
				<button type="button" class="btn-primary" onclick={() => app.clearFilters()}>Clear filters</button>
			</div>
		{:else}
			{#each app.shown as e (e.id)}
				{@const on = e.id === app.sel}
				{@const soon = e.status !== 'scheduled' ? null : startBadge(e.next, app.now, app.locale)}
				{@const when = whenParts(e.next, app.now, app.locale)}
				{@const series = e.is_series ? seriesLabel(e.upcoming_times, app.locale) : ''}
				<button type="button" class="item" class:on data-id={e.id} aria-current={on ? 'true' : undefined} onclick={() => onselect(e.id)}>
					<span class="tile" class:on>
						<span class="d">{when.day}</span>
						{#if when.date}<span class="dt">{when.date}</span>{/if}
						{#if when.time}<span class="t">{when.time}</span>{/if}
					</span>
					<span class="body">
						<span class="name" class:struck={e.status === 'cancelled'}>{e.title}</span>
						{#if e.venue}<span class="venue">{e.venue.name}</span>{/if}
						{#if series}<span class="series">{series}</span>{/if}
						<span class="row">
							{#if e.status === 'cancelled'}<span class="badge cancelled">Cancelled</span>{:else if e.status === 'postponed'}<span class="badge postponed">Postponed</span>{/if}
							{#if soon}<span class="badge soon">{soon}</span>{/if}
							{#if e.distance_m !== null}
								<span class="walk"><Icon name="walk" size={13} />{walkMinutes(e.distance_m)} min walk</span>
							{/if}
							{#if e.price.state === 'free'}
								<span class="badge free">Free</span>
							{:else}
								<span class="price" class:unk={e.price.state === 'unknown'}>{priceLabel(e.price, app.locale)}</span>
							{/if}
							<span class="src">{e.sources.map((s) => s.name).join(' · ')}</span>
						</span>
					</span>
				</button>
			{/each}
		{/if}
	</div>
</section>

<style>
	.panel {
		position: absolute;
		z-index: 20;
		left: calc(16px + env(safe-area-inset-left));
		top: var(--below-t);
		bottom: calc(16px + env(safe-area-inset-bottom));
		width: var(--panel-w);
		max-width: calc(100% - 32px);
		display: flex;
		flex-direction: column;
		border-radius: 22px;
		box-shadow: 0 16px 44px rgba(var(--shadow), 0.16);
		overflow: visible;
	}
	.panel.hidden {
		display: none;
	}
	.panel.sheet {
		left: 0;
		right: 0;
		bottom: 0;
		top: auto;
		width: auto;
		max-width: none;
		border-radius: 24px 24px 0 0;
		border-bottom: 0;
		transition: height 0.2s ease;
		padding: 0 env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
	}
	.head {
		flex-shrink: 0;
		display: flex;
		flex-direction: column;
	}
	.head.draggable {
		touch-action: none;
		user-select: none;
		cursor: grab;
	}
	.grab {
		align-self: stretch;
		height: 26px;
		display: flex;
		align-items: center;
		justify-content: center;
		border: 0;
		background: transparent;
		cursor: inherit;
	}
	.grab span {
		width: 40px;
		height: 5px;
		border-radius: 999px;
		background: var(--ctl-border);
	}
	.top {
		display: flex;
		align-items: center;
		gap: 10px;
		padding: 14px 14px 12px 16px;
		border-bottom: 1px solid var(--border);
	}
	.sheet .top {
		padding-top: 2px;
	}
	.back {
		width: 34px;
		height: 34px;
		flex-shrink: 0;
	}
	.heads {
		flex: 1 1 auto;
		min-width: 0;
	}
	.title {
		font-size: 16px;
		font-weight: 800;
		letter-spacing: -0.02em;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.sub {
		margin-top: 2px;
		font-size: 12px;
		color: var(--muted);
	}
	.sort {
		position: relative;
		flex-shrink: 0;
	}
	.sortbtn {
		display: flex;
		align-items: center;
		gap: 6px;
		height: 34px;
		padding: 0 10px 0 12px;
		border: 1px solid var(--ctl-border);
		border-radius: 10px;
		background: var(--chip-bg);
		font-size: 12px;
		font-weight: 700;
		white-space: nowrap;
	}
	.fbk {
		color: var(--muted);
		text-decoration: none;
		padding: 0 12px;
		flex-shrink: 0;
	}
	.menu {
		position: absolute;
		right: 0;
		top: 40px;
		z-index: 5;
		width: 210px;
		padding: 6px;
		border-radius: 14px;
		display: flex;
		flex-direction: column;
		gap: 2px;
		box-shadow: 0 16px 40px rgba(var(--shadow), 0.2);
	}
	.menu button {
		height: 38px;
		padding: 0 12px;
		border: 0;
		border-radius: 10px;
		background: transparent;
		text-align: left;
		font-size: 13px;
		font-weight: 500;
	}
	.menu button.on {
		background: var(--accent-soft);
		color: var(--accent-text);
		font-weight: 700;
	}
	.list {
		flex: 1 1 auto;
		min-height: 0;
		overflow-y: auto;
		padding: 8px;
		display: flex;
		flex-direction: column;
		gap: 4px;
		overscroll-behavior: contain;
		border-radius: 0 0 22px 22px;
	}
	.list.locked {
		overflow: hidden;
	}
	.list::-webkit-scrollbar {
		width: 8px;
	}
	.list::-webkit-scrollbar-thumb {
		background: rgba(128, 120, 140, 0.35);
		border-radius: 8px;
	}
	.item {
		width: 100%;
		display: flex;
		gap: 12px;
		align-items: flex-start;
		padding: 12px;
		border: 1px solid transparent;
		border-radius: 14px;
		background: transparent;
		text-align: left;
	}
	.item:hover {
		background: var(--field);
	}
	.item.on {
		border-color: var(--accent);
		background: var(--sel-card);
	}
	.tile {
		width: 58px;
		height: 58px;
		flex-shrink: 0;
		border-radius: 12px;
		display: flex;
		flex-direction: column;
		align-items: center;
		justify-content: center;
		gap: 1px;
		background: var(--field);
	}
	.tile.on {
		background: var(--accent-text);
		color: var(--on-accent);
	}
	.tile .d {
		font-size: 10px;
		font-weight: 700;
		letter-spacing: 0.02em;
		white-space: nowrap;
	}
	.tile .dt {
		font-size: 9px;
		font-weight: 700;
		letter-spacing: -0.01em;
		white-space: nowrap;
		line-height: 1.1;
	}
	.tile .t {
		font-size: 17px;
		font-weight: 800;
		letter-spacing: -0.03em;
	}
	.body {
		flex: 1 1 auto;
		min-width: 0;
		display: flex;
		flex-direction: column;
		gap: 3px;
	}
	.name {
		font-size: 15px;
		font-weight: 700;
		line-height: 1.25;
		letter-spacing: -0.01em;
		overflow-wrap: anywhere;
	}
	.name.struck {
		text-decoration: line-through;
		text-decoration-color: var(--bad-text);
	}
	.venue {
		font-size: 13px;
		color: var(--muted);
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.series {
		font-size: 12px;
		font-weight: 600;
		color: var(--accent-text);
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 6px 10px;
		margin-top: 3px;
		font-size: 12px;
		color: var(--muted);
	}
	.walk {
		display: flex;
		align-items: center;
		gap: 4px;
	}
	.price {
		font-weight: 700;
		color: var(--text);
	}
	.price.unk {
		color: var(--muted);
	}
	.src {
		color: var(--faint);
	}
	.state {
		display: flex;
		flex-direction: column;
		align-items: center;
		gap: 10px;
		padding: 48px 24px;
		text-align: center;
	}
	.state .h {
		font-size: 15px;
		font-weight: 700;
	}
	.state .p {
		max-width: 260px;
		font-size: 13px;
		color: var(--muted);
	}
	.skel {
		display: flex;
		gap: 12px;
		padding: 12px;
	}
	.skel .tile {
		background: var(--field);
	}
	.skel .lines {
		flex: 1;
		display: flex;
		flex-direction: column;
		gap: 8px;
		padding-top: 4px;
	}
	.skel i {
		height: 12px;
		border-radius: 6px;
		background: var(--field);
	}
	.skel i:nth-child(2) {
		width: 60%;
	}
	.skel i:nth-child(3) {
		width: 40%;
	}
	@media (prefers-reduced-motion: no-preference) {
		.skel {
			animation: shimmer 1.4s ease-in-out infinite;
		}
		@keyframes shimmer {
			50% {
				opacity: 0.5;
			}
		}
	}
</style>
