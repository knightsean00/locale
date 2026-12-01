import { ALL_DISTANCE_PRESETS, DEFAULT_LOCALE, deviceTz, distancePresets, fmtDistance } from './locale';
import { defaultRange, effectiveRange, isDefaultRange } from './daterange';
export { localDate } from './daterange';
import type { BBox, LatLon } from '$lib/types';

export type DistMode = 'any' | 'dist' | 'walk' | 'cycle' | 'drive';
export type Sort = 'soon' | 'near' | 'price_asc' | 'price_desc' | 'az';

export interface Filters {
	q: string;
	distMode: DistMode;
	/** metres for 'dist', minutes for walk/cycle/drive */
	distVal: number;
	/** start-time range in half-hour steps, 0..48 */
	tFrom: number;
	tTo: number;
	/** local dates (YYYY-MM-DD) in the viewer's zone; '' leaves that end open */
	from: string;
	to: string;
	free: boolean;
	cats: string[];
	/** events tagged with any of these are dropped */
	exclCats: string[];
}

/** Dates default to the next 7 days; '' / '' ("Any date") is an explicit choice. */
export const defaultFilters = (now: Date = new Date(), tz: string = deviceTz()): Filters => ({
	q: '',
	distMode: 'any',
	distVal: 0,
	tFrom: 0,
	tTo: 48,
	...defaultRange(now, tz),
	free: false,
	cats: [],
	exclCats: []
});

export type CatState = 'off' | 'include' | 'exclude';

export const catState = (f: Pick<Filters, 'cats' | 'exclCats'>, slug: string): CatState =>
	f.cats.includes(slug) ? 'include' : f.exclCats.includes(slug) ? 'exclude' : 'off';

/** Sets a category to `mode`, or back to off when it is already in that mode. Returns the new lists. */
export function toggleCat(
	f: Pick<Filters, 'cats' | 'exclCats'>,
	slug: string,
	mode: Exclude<CatState, 'off'>
): Pick<Filters, 'cats' | 'exclCats'> {
	const rest = { cats: f.cats.filter((c) => c !== slug), exclCats: f.exclCats.filter((c) => c !== slug) };
	if (catState(f, slug) === mode) return rest;
	(mode === 'include' ? rest.cats : rest.exclCats).push(slug);
	return rest;
}

/** Chip label: "Categories", "Music, Comedy" or "2 shown, 1 hidden". */
export function catSummary(f: Pick<Filters, 'cats' | 'exclCats'>, labels: Record<string, string>): string {
	const name = (s: string) => labels[s] ?? s;
	if (!f.cats.length && !f.exclCats.length) return 'Categories';
	if (f.cats.length && !f.exclCats.length && f.cats.length <= 2) return f.cats.map(name).join(', ');
	if (!f.cats.length && f.exclCats.length === 1) return `${name(f.exclCats[0])} hidden`;
	return [f.cats.length ? `${f.cats.length} shown` : '', f.exclCats.length ? `${f.exclCats.length} hidden` : ''].filter(Boolean).join(', ');
}

export const SORTS: { key: Sort; label: string; short: string }[] = [
	{ key: 'soon', label: 'Soonest', short: 'Soonest' },
	{ key: 'near', label: 'Nearest', short: 'Nearest' },
	{ key: 'price_asc', label: 'Price: low to high', short: 'Price ↑' },
	{ key: 'price_desc', label: 'Price: high to low', short: 'Price ↓' },
	{ key: 'az', label: 'Name: A to Z', short: 'A to Z' }
];

const TIME_MODE_PRESETS = {
	walk: [5, 10, 15, 20],
	cycle: [5, 10, 15, 30],
	drive: [5, 10, 20, 30]
};

/** Options for a distance mode: metres for 'dist' (in the locale's units), minutes otherwise. */
export const distPresets = (mode: Exclude<DistMode, 'any'>, locale: string = DEFAULT_LOCALE): number[] =>
	mode === 'dist' ? distancePresets(locale) : TIME_MODE_PRESETS[mode];

/** Whether `val` is an option for `mode` in any locale, for validating shared URLs. */
export const isPresetValue = (mode: Exclude<DistMode, 'any'>, val: number): boolean =>
	mode === 'dist' ? ALL_DISTANCE_PRESETS.includes(val) : TIME_MODE_PRESETS[mode].includes(val);

export const TIME_PRESETS: { label: string; from: number; to: number }[] = [
	{ label: 'Morning', from: 12, to: 24 },
	{ label: 'Afternoon', from: 24, to: 34 },
	{ label: 'Evening', from: 34, to: 44 },
	{ label: 'Late', from: 42, to: 48 }
];

/** Estimated straight-line speeds, metres per minute. */
export const M_PER_MIN = { walk: 64, cycle: 192, drive: 160 } as const;

export function toMetres(mode: DistMode, val: number): number | null {
	if (mode === 'any' || !(val > 0)) return null;
	if (mode === 'dist') return Math.round(val);
	return Math.round(val * M_PER_MIN[mode]);
}

export function walkMinutes(metres: number): number {
	return Math.max(1, Math.round(metres / M_PER_MIN.walk));
}

export function hhmm(halfHours: number): string {
	if (halfHours >= 48) return '24:00';
	return `${String(Math.floor(halfHours / 2)).padStart(2, '0')}:${halfHours % 2 ? '30' : '00'}`;
}

export const timeActive = (f: Filters) => f.tFrom > 0 || f.tTo < 48;

export function hasActiveFilters(f: Filters, now: Date = new Date(), tz: string = deviceTz()): boolean {
	return (
		f.distMode !== 'any' || timeActive(f) || !isDefaultRange(f, now, tz) || f.free || f.cats.length > 0 || f.exclCats.length > 0 || f.q.trim() !== ''
	);
}

export function distanceLabel(f: Filters, locale: string = DEFAULT_LOCALE): string {
	if (f.distMode === 'any') return 'Any distance';
	if (f.distMode === 'dist') return `Within ${fmtDistance(f.distVal, locale)}`;
	return `Within ${f.distVal} min ${f.distMode}`;
}

export interface QueryCtx {
	/** The device zone: from/to are local dates there, and the API matches them against each occurrence's own local date. */
	tz: string;
	now: Date;
	/** omitted when a distance filter is active */
	bbox: BBox | null;
	ref: LatLon | null;
	limit?: number;
}

export function toEventsParams(f: Filters, sort: Sort, ctx: QueryCtx): URLSearchParams {
	const p = new URLSearchParams();
	const metres = toMetres(f.distMode, f.distVal);
	if (ctx.bbox && metres === null) p.set('bbox', ctx.bbox.map((n) => n.toFixed(5)).join(','));
	if (ctx.ref) {
		p.set('lat', ctx.ref.lat.toFixed(5));
		p.set('lon', ctx.ref.lon.toFixed(5));
		if (metres !== null) p.set('max_distance_m', String(metres));
	}
	if (timeActive(f)) {
		p.set('tod_from', hhmm(f.tFrom));
		p.set('tod_to', hhmm(f.tTo));
	}
	const range = effectiveRange(f, ctx.now, ctx.tz);
	if (range.from) p.set('from', range.from);
	if (range.to) p.set('to', range.to);
	if (f.free) p.set('free', 'true');
	if (f.cats.length) p.set('cats', f.cats.join(','));
	if (f.exclCats.length) p.set('exclude_cats', f.exclCats.join(','));
	if (f.q.trim()) p.set('q', f.q.trim());
	p.set('sort', sort === 'near' && !ctx.ref ? 'soon' : sort);
	p.set('limit', String(ctx.limit ?? 500));
	return p;
}
