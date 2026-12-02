<script lang="ts">
	import { untrack } from 'svelte';
	import { resolve } from '$app/paths';
	import Icon from './Icon.svelte';
	import ChipScroller from './ChipScroller.svelte';
	import ThemeToggle from './ThemeToggle.svelte';
	import { fetchPlaces } from '$lib/api';
	import { useApp } from '$lib/state/app.svelte';
	import { distPresets, TIME_PRESETS, catState, catSummary, toggleCat, hasActiveFilters, hhmm, timeActive, type DistMode } from '$lib/logic/filters';
	import { deviceTz, fmtDistance } from '$lib/logic/locale';
	import { boxTextFor } from '$lib/logic/search';
	import { catChipLabel, distChipLabel, timeChipLabel } from '$lib/logic/chips';
	import { RANGE_PRESETS, isDefaultRange, maxDate, minDate, presetRange, rangeLabel, type RangePreset } from '$lib/logic/daterange';
	import type { Place } from '$lib/types';

	let { mobile, placeLabel, height = $bindable(0), onplace, onuseplace, onlocate }: { mobile: boolean; height?: number; placeLabel: string; onplace: (p: Place) => void; onuseplace: (p: Place) => void; onlocate: () => void } = $props();
	const app = useApp();

	let text = $state(app.filters.q);
	let places = $state<Place[]>([]);
	let placesOpen = $state(false);
	type Panel = 'dist' | 'time' | 'days' | 'cats';
	let open = $state<null | Panel>(null);
	let chiprow: HTMLDivElement;
	let qTimer: ReturnType<typeof setTimeout>;
	let pTimer: ReturnType<typeof setTimeout>;
	let pAbort: AbortController | undefined;

	// keep the box in step when filters change elsewhere (clear, URL)
	// text is read untracked: tracking it would reset the box on every keystroke
	$effect(() => {
		const q = app.filters.q;
		const next = untrack(() => boxTextFor(q, text));
		if (next !== null) text = next;
	});

	function onInput() {
		clearTimeout(qTimer);
		qTimer = setTimeout(() => {
			if (app.filters.q !== text.trim()) {
				app.filters.q = text.trim();
				app.cluster = null;
			}
		}, 300);

		clearTimeout(pTimer);
		pAbort?.abort();
		const q = text.trim();
		if (q.length < 3) {
			places = [];
			placesOpen = false;
			return;
		}
		pTimer = setTimeout(async () => {
			const ctl = (pAbort = new AbortController());
			try {
				const res = await fetchPlaces(q, app.centre, ctl.signal);
				if (ctl.signal.aborted) return;
				places = res.slice(0, 5);
				placesOpen = places.length > 0;
			} catch {
				places = [];
			}
		}, 350);
	}

	function pick(p: Place) {
		clearTimeout(qTimer);
		pAbort?.abort();
		text = '';
		app.filters.q = '';
		places = [];
		placesOpen = false;
		onplace(p);
	}

	function useAsLocation(p: Place) {
		pick(p);
		onuseplace(p);
	}

	function commit() {
		clearTimeout(qTimer);
		app.filters.q = text.trim();
		placesOpen = false;
	}

	function setPreset(key: RangePreset) {
		const r = presetRange(key, new Date(), deviceTz());
		app.filters.from = r.from;
		app.filters.to = r.to;
	}
	function onFromDate(e: Event) {
		f.from = (e.target as HTMLInputElement).value;
		if (f.from && f.to && f.to < f.from) f.to = f.from;
	}
	function onToDate(e: Event) {
		f.to = (e.target as HTMLInputElement).value;
		if (f.from && f.to && f.from > f.to) f.from = f.to;
	}
	function setCat(slug: string, mode: 'include' | 'exclude') {
		const next = toggleCat(app.filters, slug, mode);
		app.filters.cats = next.cats;
		app.filters.exclCats = next.exclCats;
	}

	const MODES: { key: DistMode; label: string }[] = [
		{ key: 'any', label: 'Any' },
		{ key: 'dist', label: 'Distance' },
		{ key: 'walk', label: 'Walk' },
		{ key: 'cycle', label: 'Cycle' },
		{ key: 'drive', label: 'Drive' }
	];
	function setMode(m: DistMode) {
		app.filters.distMode = m;
		app.filters.distVal = m === 'any' ? 0 : distPresets(m, app.locale)[1];
	}
	const valLabel = (m: DistMode, v: number) => (m === 'dist' ? fmtDistance(v, app.locale) : `${v} min`);

	const f = $derived(app.filters);
	const catNames = $derived(Object.fromEntries(app.categories.map((c) => [c.slug, c.label])));
	const catLabel = $derived(catSummary(f, catNames));
	const catChip = $derived(catChipLabel(f, catNames));
	const catsActive = $derived(f.cats.length > 0 || f.exclCats.length > 0);
	const tActive = $derived(timeActive(f));
	const timeLabel = $derived(tActive ? `${hhmm(f.tFrom)} to ${hhmm(f.tTo)}` : 'Any time');
	const distChip = $derived(distChipLabel(f, app.locale));
	const timeChip = $derived(timeChipLabel(f));
	const dayChip = $derived(rangeLabel(f, app.now, deviceTz()));
	const dateMin = $derived(minDate(app.now, deviceTz()));
	const dateMax = $derived(maxDate(app.now, deviceTz()));
	const dateActive = $derived(!isDefaultRange(f, app.now, deviceTz()));
	const dateAny = $derived(f.from === '' && f.to === '');
	const fillStyle = $derived(`left:calc(12px + (100% - 24px) * ${f.tFrom / 48});width:calc((100% - 24px) * ${(f.tTo - f.tFrom) / 48})`);

	function onFrom(e: Event) {
		f.tFrom = Math.min(Number((e.target as HTMLInputElement).value), f.tTo - 1);
		(e.target as HTMLInputElement).value = String(f.tFrom);
	}
	function onTo(e: Event) {
		f.tTo = Math.max(Number((e.target as HTMLInputElement).value), f.tFrom + 1);
		(e.target as HTMLInputElement).value = String(f.tTo);
	}

	function onWindowClick(e: MouseEvent) {
		const t = e.target as HTMLElement;
		if (open && !t.closest('.chiprow')) open = null;
		if (placesOpen && !t.closest('.searchwrap')) placesOpen = false;
	}
	function toggle(p: Panel) {
		open = open === p ? null : p;
	}
	function onKey(e: KeyboardEvent) {
		if (e.key !== 'Escape') return;
		const was = open;
		open = null;
		placesOpen = false;
		if (was) chiprow.querySelector<HTMLElement>(`[data-chip="${was}"]`)?.focus();
	}

	// move focus into a panel when it opens, so keyboard and screen reader users land in it
	$effect(() => {
		if (!open) return;
		chiprow.querySelector<HTMLElement>('.panel button, .panel input')?.focus({ preventScroll: true });
	});
</script>

<svelte:window onclick={onWindowClick} onkeydown={onKey} />

<header class="card floating" bind:clientHeight={height}>
	<div class="line">
		<a class="brand" href={resolve('/')} aria-label="Locale home">
			<svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 22s7-6.2 7-12a7 7 0 1 0-14 0c0 5.8 7 12 7 12z" fill="#9C86D6" /><circle cx="12" cy="10" r="2.6" fill="var(--surface)" /></svg>
			<span>locale</span>
		</a>
		<div class="searchwrap">
			<label class="search">
				<Icon name="search" size={18} />
				<span class="sr-only">Search events or places</span>
				<input
					type="search" placeholder={mobile ? 'Search' : 'Search events, venues or places'} autocomplete="off" spellcheck="false"
					role="combobox" aria-expanded={placesOpen} aria-controls="place-list" aria-autocomplete="list"
					bind:value={text} oninput={onInput}
					onkeydown={(e) => e.key === 'Enter' && commit()}
				/>
				{#if placeLabel}
					<button type="button" class="pill" onclick={onlocate} aria-label="Go to my location"><Icon name="locate" size={14} />{placeLabel}</button>
				{/if}
			</label>
			{#if placesOpen}
				<ul class="places floating" id="place-list" role="listbox" aria-label="Place suggestions">
					{#each places as p (p.label + p.lat)}
						<li role="option" aria-selected="false">
							<button type="button" class="go" onclick={() => pick(p)}><Icon name="target" size={14} /><span>{p.label}</span></button>
							<button type="button" class="use" onclick={() => useAsLocation(p)}>Use as my location</button>
						</li>
					{/each}
				</ul>
			{/if}
		</div>
		<span class="mobile-only"><ThemeToggle size={44} /></span>
	</div>

	<div class="chiprow" bind:this={chiprow}>
		{#if mobile}
			<ChipScroller>
				{@render dropChips()}
				{@render freeChip()}
			</ChipScroller>
		{:else}
			<div class="fixed">{@render dropChips()}</div>
			<ChipScroller>
				<span class="sep" aria-hidden="true"></span>
				{@render freeChip()}
			</ChipScroller>
		{/if}
		<div class="clearwrap">
			<button type="button" class="clear" class:active={hasActiveFilters(f, app.now, deviceTz())} aria-label="Clear all filters" onclick={() => { app.clearFilters(); text = ''; open = null; }}>
				<Icon name="close" size={13} /><span class="cleartxt">Clear</span>
			</button>
		</div>

		{#if open === 'dist'}
			<div class="panel floating">
				<div class="ph">How far will you go?</div>
				<div class="seg" role="group" aria-label="Distance mode">
					{#each MODES as m}
						<button type="button" class:on={f.distMode === m.key} aria-pressed={f.distMode === m.key} onclick={() => setMode(m.key)}>{m.label}</button>
					{/each}
				</div>
				{#if f.distMode !== 'any'}
					<div class="vals">
						{#each distPresets(f.distMode, app.locale) as v}
							<button type="button" class="opt" class:on={f.distVal === v} aria-pressed={f.distVal === v} onclick={() => (f.distVal = v)}>{valLabel(f.distMode, v)}</button>
						{/each}
					</div>
				{/if}
				<div class="note">Travel times are estimates from straight-line distance (walk 64 m/min, cycle 192 m/min, drive 160 m/min). Measured from your location, or the map centre if location is off.</div>
			</div>
		{/if}

		{#if open === 'cats'}
			<div class="panel floating" role="group" aria-label="Categories">
				<div class="ph row"><span>Categories</span>{#if catsActive}<span class="range">{catLabel}</span>{/if}</div>
				{#if app.categories.length === 0}
					<div class="note">No categories available.</div>
				{:else}
					<ul class="cats">
						{#each app.categories as c (c.slug)}
							{@const st = catState(f, c.slug)}
							<li class="catrow" class:inc={st === 'include'} class:exc={st === 'exclude'}>
								<span class="cname">{c.label}</span>
								<button type="button" class="cbtn" class:on={st === 'include'} aria-pressed={st === 'include'} aria-label={`Show only ${c.label}`} onclick={() => setCat(c.slug, 'include')}>
									{#if st === 'include'}<Icon name="check" size={12} />{/if}Show only
								</button>
								<button type="button" class="cbtn hide" class:on={st === 'exclude'} aria-pressed={st === 'exclude'} aria-label={`Hide ${c.label}`} onclick={() => setCat(c.slug, 'exclude')}>
									{#if st === 'exclude'}<Icon name="minus" size={12} />{/if}Hide
								</button>
							</li>
						{/each}
					</ul>
					<button type="button" class="reset" disabled={!catsActive} onclick={() => { app.filters.cats = []; app.filters.exclCats = []; }}>Reset categories</button>
				{/if}
			</div>
		{/if}

		{#if open === 'days'}
			<div class="panel floating" role="group" aria-label="Date">
				<div class="ph row"><span>Which dates?</span><span class="range">{dayChip}</span></div>
				<div class="days">
					{#each RANGE_PRESETS as d (d.key)}
						{@const r = presetRange(d.key, app.now, deviceTz())}
						<button type="button" class="opt" class:on={f.from === r.from && f.to === r.to} aria-pressed={f.from === r.from && f.to === r.to} onclick={() => setPreset(d.key)}>{d.label}</button>
					{/each}
				</div>
				<div class="dates">
					<label><span>From</span><input type="date" value={f.from} min={dateMin} max={dateMax} onchange={onFromDate} /></label>
					<label><span>To</span><input type="date" value={f.to} min={f.from || dateMin} max={dateMax} onchange={onToDate} /></label>
				</div>
				<button type="button" class="reset" disabled={dateAny} onclick={() => { f.from = ''; f.to = ''; }}>Any date</button>
			</div>
		{/if}

		{#if open === 'time'}
			<div class="panel floating">
				<div class="ph row"><span>Starts between</span><span class="range">{timeLabel}</span></div>
				<div class="dual">
					<div class="track"></div>
					<div class="fill" style={fillStyle}></div>
					<input type="range" min="0" max="48" step="1" value={f.tFrom} oninput={onFrom} aria-label="Earliest start time" aria-valuetext={hhmm(f.tFrom)} />
					<input type="range" min="0" max="48" step="1" value={f.tTo} oninput={onTo} aria-label="Latest start time" aria-valuetext={hhmm(f.tTo)} />
				</div>
				<div class="ticks" aria-hidden="true"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>24:00</span></div>
				<div class="vals">
					{#each TIME_PRESETS as p}
						<button type="button" class="opt" class:on={f.tFrom === p.from && f.tTo === p.to} aria-pressed={f.tFrom === p.from && f.tTo === p.to} onclick={() => { f.tFrom = p.from; f.tTo = p.to; }}>{p.label}</button>
					{/each}
				</div>
			</div>
		{/if}
	</div>
</header>

{#snippet dropChips()}
	<button type="button" class="chip" class:on={f.distMode !== 'any' || open === 'dist'} data-chip="dist" aria-haspopup="true" aria-expanded={open === 'dist'} onclick={() => toggle('dist')}>
		<Icon name="target" size={14} /><span class="lbl">{distChip}</span><Icon name="chevron-down" size={12} />
	</button>
	<button type="button" class="chip" class:on={tActive || open === 'time'} data-chip="time" aria-haspopup="true" aria-expanded={open === 'time'} onclick={() => toggle('time')}>
		<Icon name="clock" size={14} /><span class="lbl">{timeChip}</span><Icon name="chevron-down" size={12} />
	</button>
	<button type="button" class="chip" class:on={dateActive || open === 'days'} data-chip="days" aria-haspopup="true" aria-expanded={open === 'days'} onclick={() => toggle('days')}>
		<span class="lbl">{dayChip}</span><Icon name="chevron-down" size={12} />
	</button>
	<button type="button" class="chip" class:on={catsActive || open === 'cats'} data-chip="cats" aria-haspopup="true" aria-expanded={open === 'cats'} onclick={() => toggle('cats')}>
		<span class="lbl">{catChip}</span><Icon name="chevron-down" size={12} />
	</button>
{/snippet}

{#snippet freeChip()}
	<button type="button" class="chip" class:on={f.free} aria-pressed={f.free} onclick={() => (f.free = !f.free)}>Free</button>
{/snippet}

<style>
	.card {
		position: absolute;
		z-index: 32;
		top: calc(16px + env(safe-area-inset-top));
		left: var(--inset-l);
		right: var(--inset-r);
		max-width: 760px;
		margin: 0 auto;
		padding: 10px;
		border-radius: 26px;
		box-shadow: 0 12px 36px rgba(var(--shadow), 0.14);
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	.line {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.brand,
	.mobile-only {
		display: none;
	}
	.searchwrap {
		position: relative;
		flex: 1 1 auto;
		min-width: 0;
	}
	.search {
		display: flex;
		align-items: center;
		gap: 10px;
		height: 48px;
		padding: 0 8px 0 16px;
		border-radius: 999px;
		background: var(--field);
		border: 1px solid var(--border);
		color: var(--muted);
	}
	.search:focus-within {
		outline: 2px solid var(--accent-text);
		outline-offset: 2px;
	}
	input[type='search'] {
		flex: 1 1 auto;
		min-width: 0;
		border: 0;
		outline: none;
		background: transparent;
		font-size: 15px;
		color: var(--text);
	}
	input::placeholder {
		color: var(--muted);
		opacity: 1;
	}
	.pill {
		display: flex;
		align-items: center;
		gap: 6px;
		height: 34px;
		padding: 0 12px;
		border: 0;
		border-radius: 999px;
		background: var(--accent-soft);
		color: var(--accent-text);
		font-size: 13px;
		font-weight: 700;
		white-space: nowrap;
		max-width: 40%;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.places {
		position: absolute;
		z-index: 50;
		left: 0;
		right: 0;
		top: 54px;
		margin: 0;
		padding: 6px;
		list-style: none;
		border-radius: 16px;
		box-shadow: 0 18px 50px rgba(var(--shadow), 0.2);
	}
	.places li {
		display: flex;
		align-items: center;
		gap: 4px;
	}
	.places .use {
		flex: 0 0 auto;
		width: auto;
		min-height: 32px;
		padding: 0 10px;
		border: 1px solid var(--ctl-border);
		border-radius: 999px;
		font-size: 12px;
		font-weight: 700;
		color: var(--accent-text);
		white-space: nowrap;
	}
	.places .go {
		flex: 1 1 auto;
		min-width: 0;
	}
	.places .go span {
		min-width: 0;
		overflow-wrap: anywhere;
	}
	.places button {
		width: 100%;
		display: flex;
		align-items: center;
		gap: 10px;
		min-height: 40px;
		padding: 6px 12px;
		border: 0;
		border-radius: 10px;
		background: transparent;
		text-align: left;
		font-size: 14px;
	}
	.places button:hover {
		background: var(--field);
	}
	.chiprow {
		position: relative;
		display: flex;
		align-items: center;
		gap: 8px;
	}
	.fixed {
		display: flex;
		gap: 8px;
		flex-shrink: 0;
	}
	.lbl {
		max-width: 160px;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.days {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(104px, 1fr));
		gap: 8px;
	}
	.dates {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
		gap: 8px;
	}
	.dates label {
		display: flex;
		flex-direction: column;
		gap: 4px;
		min-width: 0;
		font-size: 12px;
		font-weight: 700;
		color: var(--muted);
	}
	.dates input {
		width: 100%;
		min-width: 0;
		height: 40px;
		padding: 0 6px 0 8px;
		box-sizing: border-box;
		border: 1px solid var(--ctl-border);
		border-radius: 10px;
		background: var(--chip-bg);
		color: var(--text);
		/* 16px keeps iOS Safari from zooming on focus */
		font: inherit;
		font-size: 16px;
	}
	.cats {
		margin: 0;
		padding: 0;
		list-style: none;
		display: flex;
		flex-direction: column;
		gap: 4px;
		max-height: 360px;
		overflow-y: auto;
	}
	.catrow {
		display: flex;
		align-items: center;
		gap: 6px;
		padding: 4px 4px 4px 10px;
		border-radius: 10px;
	}
	.catrow.inc {
		background: var(--accent-soft);
	}
	.catrow.exc {
		background: var(--field);
	}
	.cname {
		flex: 1 1 auto;
		min-width: 0;
		font-size: 13px;
		font-weight: 600;
	}
	.catrow.exc .cname {
		text-decoration: line-through;
		color: var(--muted);
	}
	.cbtn {
		height: 30px;
		padding: 0 10px;
		display: flex;
		align-items: center;
		gap: 4px;
		border: 1px solid var(--ctl-border);
		border-radius: 999px;
		background: var(--chip-bg);
		color: var(--text);
		font-size: 12px;
		font-weight: 700;
		white-space: nowrap;
	}
	.cbtn.on {
		border-color: var(--accent);
		background: var(--accent-text);
		color: var(--on-accent);
	}
	.cbtn.hide.on {
		border-color: var(--ctl-border);
		background: var(--muted);
	}
	.reset {
		align-self: flex-start;
		height: 32px;
		padding: 0 12px;
		border: 1px solid var(--ctl-border);
		border-radius: 999px;
		background: transparent;
		color: var(--text);
		font-size: 12px;
		font-weight: 700;
	}
	.reset:disabled {
		opacity: 0.5;
	}
	.chip {
		flex-shrink: 0;
		height: 36px;
		padding: 0 14px;
		display: flex;
		align-items: center;
		gap: 6px;
		border: 1px solid var(--ctl-border);
		border-radius: 999px;
		background: var(--chip-bg);
		color: var(--text);
		font-size: 13px;
		font-weight: 600;
		white-space: nowrap;
	}
	.chip.on {
		border-color: var(--accent);
		background: var(--accent-soft);
		color: var(--accent-text);
	}
	.sep {
		width: 1px;
		flex-shrink: 0;
		margin: 6px 2px;
		background: var(--ctl-border);
	}
	.clearwrap {
		flex-shrink: 0;
		display: flex;
		align-items: center;
	}
	.clear {
		height: 36px;
		padding: 0 12px;
		display: flex;
		align-items: center;
		gap: 6px;
		border: 0;
		border-radius: 999px;
		background: transparent;
		color: var(--faint);
		font-size: 13px;
		font-weight: 700;
	}
	.clear.active {
		color: var(--accent-text);
	}
	.panel {
		position: absolute;
		z-index: 40;
		top: 46px;
		left: 0;
		width: 380px;
		max-width: 100%;
		padding: 16px;
		border-radius: 18px;
		display: flex;
		flex-direction: column;
		gap: 14px;
		box-shadow: 0 18px 50px rgba(var(--shadow), 0.2);
	}
	.ph {
		font-size: 13px;
		font-weight: 700;
	}
	.ph.row {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: 12px;
	}
	.range {
		font-size: 15px;
		font-weight: 800;
		color: var(--accent-text);
	}
	.seg {
		display: flex;
		gap: 4px;
		padding: 4px;
		border-radius: 12px;
		background: var(--field);
	}
	.seg button {
		flex: 1 1 0;
		height: 32px;
		border: 0;
		border-radius: 9px;
		background: transparent;
		color: var(--muted);
		font-size: 12px;
		font-weight: 700;
	}
	.seg button.on {
		background: var(--surface);
		color: var(--accent-text);
		box-shadow: 0 1px 4px rgba(0, 0, 0, 0.14);
	}
	.vals {
		display: grid;
		grid-template-columns: repeat(4, minmax(0, 1fr));
		gap: 8px;
	}
	.opt {
		height: 36px;
		border: 1px solid var(--ctl-border);
		border-radius: 10px;
		background: var(--chip-bg);
		font-size: 13px;
		font-weight: 700;
	}
	.opt.on {
		border-color: var(--accent);
		background: var(--accent-soft);
		color: var(--accent-text);
	}
	.note {
		font-size: 12px;
		line-height: 1.45;
		color: var(--muted);
	}
	.dual {
		position: relative;
		height: 28px;
	}
	.track,
	.fill {
		position: absolute;
		top: 12px;
		height: 4px;
		border-radius: 999px;
	}
	.track {
		left: 12px;
		right: 12px;
		background: var(--ctl-border);
	}
	.fill {
		background: var(--accent);
	}
	.dual input[type='range'] {
		position: absolute;
		left: 0;
		top: 0;
		width: 100%;
		height: 28px;
		margin: 0;
		background: transparent;
		pointer-events: none;
		appearance: none;
		-webkit-appearance: none;
	}
	.dual input[type='range']::-webkit-slider-runnable-track {
		background: transparent;
		height: 28px;
	}
	.dual input[type='range']::-moz-range-track {
		background: transparent;
	}
	.dual input[type='range']::-webkit-slider-thumb {
		pointer-events: auto;
		-webkit-appearance: none;
		width: 24px;
		height: 24px;
		margin-top: 2px;
		border-radius: 50%;
		background: #fff;
		border: 2px solid var(--accent);
		box-shadow: 0 2px 8px rgba(40, 20, 80, 0.3);
		cursor: grab;
	}
	.dual input[type='range']::-moz-range-thumb {
		pointer-events: auto;
		width: 20px;
		height: 20px;
		border-radius: 50%;
		background: #fff;
		border: 2px solid var(--accent);
		box-shadow: 0 2px 8px rgba(40, 20, 80, 0.3);
		cursor: grab;
	}
	.dual input[type='range']:focus-visible::-webkit-slider-thumb {
		outline: 2px solid var(--accent-text);
		outline-offset: 2px;
	}
	.dual input[type='range']:focus-visible::-moz-range-thumb {
		outline: 2px solid var(--accent-text);
		outline-offset: 2px;
	}
	.ticks {
		display: flex;
		justify-content: space-between;
		padding: 0 4px;
		font-size: 11px;
		color: var(--faint);
	}

	@media (min-width: 769px) and (max-height: 500px) {
		.card {
			top: var(--edge-t);
		}
		.panel {
			max-height: calc(100dvh - 140px - env(safe-area-inset-top));
			overflow-y: auto;
		}
		.places {
			max-height: calc(100dvh - 100px - env(safe-area-inset-top));
			overflow-y: auto;
		}
		.cats {
			max-height: none;
			overflow: visible;
		}
	}

	@media (max-width: 768px) {
		.card {
			left: calc(12px + env(safe-area-inset-left));
			right: calc(12px + env(safe-area-inset-right));
			top: calc(12px + env(safe-area-inset-top));
			max-width: none;
			margin: 0;
			border-radius: 24px;
			box-shadow: 0 10px 30px rgba(var(--shadow), 0.14);
		}
		.brand {
			display: flex;
			align-items: center;
			gap: 6px;
			padding-left: 4px;
			flex-shrink: 0;
		}
		.brand span {
			font-size: 18px;
			font-weight: 800;
			letter-spacing: -0.04em;
		}
		.mobile-only {
			display: block;
		}
		.search {
			height: 44px;
			padding: 0 6px 0 12px;
		}
		.pill {
			display: none;
		}
		.panel {
			top: 52px;
			width: 100%;
		}
		.chip {
			height: 44px;
		}
		.chip .lbl {
			max-width: 132px;
		}
		.clear {
			width: 44px;
			height: 44px;
			padding: 0;
			justify-content: center;
		}
		.clear:not(.active) {
			display: none;
		}
		.cleartxt {
			position: absolute;
			width: 1px;
			height: 1px;
			overflow: hidden;
			clip: rect(0 0 0 0);
		}
		.panel {
			padding: 12px;
			max-height: calc(100dvh - 190px - env(safe-area-inset-top));
			overflow-y: auto;
		}
		.opt,
		.reset,
		.seg button {
			min-height: 44px;
		}
		.cbtn {
			height: 44px;
			padding: 0 12px;
		}
		.cats {
			max-height: none;
			overflow: visible;
		}
		.places button,
		.places .use {
			min-height: 44px;
		}
		/* span the whole card: the search box alone is too narrow for a label and its button */
		.searchwrap {
			position: static;
		}
		.places {
			top: 60px;
			max-height: calc(100dvh - 140px - env(safe-area-inset-top));
			overflow-y: auto;
		}
	}
</style>
