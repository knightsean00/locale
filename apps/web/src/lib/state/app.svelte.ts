import { getContext, setContext } from 'svelte';
import { fetchCategories, fetchEvents } from '$lib/api';
import { loadFailure } from '$lib/logic/apierror';
import { defaultFilters, toEventsParams, type Filters, type Sort } from '$lib/logic/filters';
import { LocationState } from './location.svelte';
import { DEFAULT_LOCALE, deviceTz } from '$lib/logic/locale';
import type { BBox, Category, EventItem, LatLon } from '$lib/types';

/** 'too_large': the viewport covers more than the API will search; zoom in. */
export type Status = 'idle' | 'loading' | 'ready' | 'too_large' | 'error';

const bboxCentre = (b: BBox): LatLon => ({ lat: (b[1] + b[3]) / 2, lon: (b[0] + b[2]) / 2 });

export class App {
	categories = $state<Category[]>([]);
	/** BCP 47 tag for dates, distances and prices; the browser's language once mounted. */
	locale = $state(DEFAULT_LOCALE);
	/** Live map centre, used to bias place search. */
	centre = $state<LatLon | null>(null);

	events = $state<EventItem[]>([]);
	status = $state<Status>('idle');
	error = $state('');

	filters = $state<Filters>(defaultFilters());
	sort = $state<Sort>('soon');
	sel = $state<number | null>(null);
	cluster = $state<number[] | null>(null);

	loc = new LocationState();
	searchBbox = $state<BBox | null>(null);
	/** The map moved by hand since the last search. */
	moved = $state(false);
	now = $state(new Date());

	#abort: AbortController | null = null;

	user = $derived(this.loc.point);
	shown = $derived(this.cluster ? this.events.filter((e) => this.cluster!.includes(e.id)) : this.events);
	selected = $derived(this.events.find((e) => e.id === this.sel) ?? null);
	selIndex = $derived(this.shown.findIndex((e) => e.id === this.sel));
	ref = $derived<LatLon | null>(this.user ?? (this.searchBbox ? bboxCentre(this.searchBbox) : null));
	params = $derived(
		this.searchBbox
			? toEventsParams(this.filters, this.sort, {
					tz: deviceTz(),
					now: new Date(),
					bbox: this.searchBbox,
					ref: this.ref
				}).toString()
			: null
	);

	async setup() {
		this.categories = await fetchCategories().catch(() => [] as Category[]);
	}

	async load(params: string) {
		this.#abort?.abort();
		const ctl = (this.#abort = new AbortController());
		this.status = 'loading';
		try {
			const res = await fetchEvents(new URLSearchParams(params), ctl.signal);
			if (ctl.signal.aborted) return;
			this.events = res.events;
			this.status = 'ready';
			this.#prune();
		} catch (e) {
			if (ctl.signal.aborted) return;
			const fail = loadFailure(e);
			this.status = fail.status;
			if (fail.status === 'too_large') {
				this.events = [];
				this.#prune();
			} else this.error = fail.error;
		}
	}

	#prune() {
		const ids = new Set(this.events.map((e) => e.id));
		if (this.cluster) {
			const keep = this.cluster.filter((id) => ids.has(id));
			this.cluster = keep.length > 1 ? keep : null;
		}
		if (this.sel !== null && !ids.has(this.sel)) this.sel = null;
	}

	pickEvent(id: number) {
		if (this.cluster && !this.cluster.includes(id)) this.cluster = null;
		this.sel = id;
	}

	pickPin(id: number) {
		this.cluster = null;
		this.sel = id;
	}

	pickCluster(ids: number[]) {
		const set = new Set(ids);
		this.cluster = ids;
		this.sel = this.events.find((e) => set.has(e.id))?.id ?? null;
	}

	step(delta: number) {
		const n = this.shown.length;
		if (n < 2) return;
		const i = (Math.max(this.selIndex, 0) + delta + n) % n;
		this.sel = this.shown[i].id;
	}

	closeSelection() {
		this.sel = null;
		this.cluster = null;
	}

	clearFilters() {
		this.filters = defaultFilters();
		this.cluster = null;
	}
}

const KEY = Symbol('app');
export const provideApp = (a: App) => setContext(KEY, a);
export const useApp = () => getContext<App>(KEY);
