import data from './data.json';
import { ApiError } from '$lib/logic/apierror';
import { localDate } from '$lib/logic/filters';
import type { Category, City, EventItem, EventsResponse, Place } from '$lib/types';
import { clock, isoAt } from './redate';

interface Fx {
	id: number;
	title: string;
	venue: string;
	day: number;
	/** "HH:MM" local, or "+N" for N minutes from now */
	time: string;
	lat: number;
	lon: number;
	/** IANA zone, default Europe/London */
	tz?: string;
	/** default GBP */
	currency?: string;
	price: number | null;
	cats: string[];
	src: string[];
	desc: string | null;
	series?: string[];
	cancelled?: boolean;
}

/** One dated occurrence, as the API's `next` minus the point and the live flag. */
export type Occurrence = Omit<EventItem['next'], 'lat' | 'lon' | 'in_progress'>;

/** An event before any query: its point and all occurrences, dated against a given "now". */
export type Base = Omit<EventItem, 'next' | 'upcoming_count' | 'upcoming_times' | 'is_series' | 'distance_m'> & {
	lat: number;
	lon: number;
	time_precision?: Occurrence['time_precision'];
	occurrences: Occurrence[];
};

export interface Dataset {
	cities: City[];
	categories: Category[];
	places: Place[];
	events: (now: Date) => Base[];
}

const LONDON_TZ = 'Europe/London';
/** Mirrors the API's cap on a city-less viewport query, in square degrees. */
const MAX_BBOX_DEG2 = 4;
/** Mirrors the API's LOCALE_STARTED_GRACE default: how long a started event without an end stays listed. */
const GRACE_MS = 30 * 60000;
const DAY_MS = 86400000;
const MAX_UPCOMING = 8;

function base(f: Fx, now: Date): Base {
	const tz = f.tz ?? LONDON_TZ;
	const currency = f.currency ?? 'GBP';
	let date = localDate(now, tz, f.day);
	let time = f.time;
	if (time.startsWith('+')) ({ date, time } = clock(now, Number(time.slice(1)), tz));
	const at = (d: string, t: string): Occurrence => ({ starts_at: isoAt(d, t, tz), ends_at: null, local_date: d, local_time: t, tz });
	const occurrences = f.series ? f.series.map((t, i) => at(localDate(now, tz, f.day + (i < 3 ? i : 0)), t)) : [at(date, time)];
	return {
		id: f.id,
		title: f.title,
		description: f.desc,
		status: f.cancelled ? 'cancelled' : 'scheduled',
		lat: f.lat,
		lon: f.lon,
		occurrences,
		venue: { id: 1000 + f.id, name: f.venue, address: null },
		price:
			f.price === null
				? { state: 'unknown', min: null, max: null, currency }
				: f.price === 0
					? { state: 'free', min: 0, max: 0, currency }
					: { state: 'known', min: f.price, max: f.price, currency },
		categories: f.cats,
		sources: f.src.map((name) => ({ name, url: `https://example.com/${name.toLowerCase()}/${f.id}` })),
		url: `https://example.com/${f.src[0].toLowerCase()}/${f.id}`
	};
}

/** The small hand-made set behind PUBLIC_USE_FIXTURES. */
export const handmade: Dataset = {
	cities: data.cities as City[],
	categories: data.categories,
	places: data.places,
	events: (now) => (data.events as Fx[]).map((f) => base(f, now))
};

function metres(a: { lat: number; lon: number }, b: { lat: number; lon: number }): number {
	const r = Math.PI / 180;
	const h =
		Math.sin(((b.lat - a.lat) * r) / 2) ** 2 +
		Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(((b.lon - a.lon) * r) / 2) ** 2;
	return Math.round(12742000 * Math.asin(Math.sqrt(h)));
}

const priceKey = (e: EventItem) => e.price.min;

/** Shown until its stated end, else until the start plus the grace period. */
function visibleUntil(o: Occurrence): number {
	const start = Date.parse(o.starts_at);
	const end = o.ends_at ? Date.parse(o.ends_at) : NaN;
	return end > start ? end : start + GRACE_MS;
}

interface Window {
	from: string | null;
	to: string | null;
	tf: string | null;
	tt: string | null;
}

/** Visible now, overlapping the date window (local dates), and starting inside the time-of-day range. */
function matches(o: Occurrence, w: Window, now: Date): boolean {
	const until = visibleUntil(o);
	if (until <= now.getTime()) return false;
	if (w.to && o.local_date > w.to) return false;
	if (w.from && localDate(new Date(until), o.tz) < w.from) return false;
	if (w.tf && w.tt && (o.local_time < w.tf || o.local_time > w.tt)) return false;
	return true;
}

function item(b: Base, occ: Occurrence[], now: Date, ref: { lat: number; lon: number } | null): EventItem {
	const [first] = occ;
	const { occurrences: _all, lat, lon, time_precision, ...rest } = b;
	return {
		...rest,
		next: {
			starts_at: first.starts_at,
			ends_at: first.ends_at,
			local_date: first.local_date,
			local_time: first.local_time,
			tz: first.tz,
			...(time_precision ? { time_precision } : {}),
			in_progress: Date.parse(first.starts_at) <= now.getTime(),
			lat,
			lon
		},
		upcoming_count: occ.length,
		upcoming_times: occ.slice(0, MAX_UPCOMING).map((o) => o.starts_at),
		is_series: occ.length > 1,
		distance_m: ref ? metres(ref, { lat, lon }) : null
	};
}

/** In progress and spanning over a day: the API lists these after everything else under `soon`. */
const longRun = (e: EventItem): boolean =>
	!!e.next.in_progress && !!e.next.ends_at && Date.parse(e.next.ends_at) - Date.parse(e.next.starts_at) > DAY_MS;

/** An in-memory stand-in for GET /api/v1/events (city-less viewport queries only). */
export function mockEvents(p: URLSearchParams, now = new Date(), ds: Dataset = handmade): EventsResponse {
	const ref = p.get('lat') && p.get('lon') ? { lat: Number(p.get('lat')), lon: Number(p.get('lon')) } : null;
	const bbox = p.get('bbox')?.split(',').map(Number);
	const maxD = p.get('max_distance_m') ? Number(p.get('max_distance_m')) : null;
	const w: Window = { from: p.get('from'), to: p.get('to'), tf: p.get('tod_from'), tt: p.get('tod_to') };
	const cats = p.get('cats')?.split(',');
	const exclude = p.get('exclude_cats')?.split(',');
	if (bbox && (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > MAX_BBOX_DEG2) {
		throw new ApiError('bbox is too large, zoom in', 400, 'bbox_too_large');
	}
	const q = p.get('q')?.toLowerCase();

	let list: EventItem[] = [];
	for (const b of ds.events(now)) {
		if (bbox && (b.lon < bbox[0] || b.lat < bbox[1] || b.lon > bbox[2] || b.lat > bbox[3])) continue;
		if (maxD !== null && ref && metres(ref, b) > maxD) continue;
		if (p.get('free') === 'true' && b.price.state !== 'free') continue;
		if (cats && !b.categories.some((c) => cats.includes(c))) continue;
		if (exclude && b.categories.some((c) => exclude.includes(c))) continue;
		if (q && !`${b.title} ${b.venue?.name ?? ''}`.toLowerCase().includes(q)) continue;
		const occ = b.occurrences.filter((o) => matches(o, w, now));
		if (occ.length) list.push(item(b, occ, now, ref));
	}

	const sort = p.get('sort') ?? 'soon';
	const unknownLast = (a: EventItem, b: EventItem, dir: 1 | -1) =>
		(priceKey(a) === null ? 1 : 0) - (priceKey(b) === null ? 1 : 0) || dir * ((priceKey(a) ?? 0) - (priceKey(b) ?? 0));
	const soon = (a: EventItem, b: EventItem) =>
		Number(longRun(a)) - Number(longRun(b)) ||
		(longRun(a) ? Date.parse(a.next.ends_at ?? '') - Date.parse(b.next.ends_at ?? '') : Date.parse(a.next.starts_at) - Date.parse(b.next.starts_at));
	list.sort((a, b) => {
		if (sort === 'near') return (a.distance_m ?? 0) - (b.distance_m ?? 0);
		if (sort === 'price_asc') return unknownLast(a, b, 1);
		if (sort === 'price_desc') return unknownLast(a, b, -1);
		if (sort === 'az') return a.title.localeCompare(b.title);
		return soon(a, b);
	});
	list = list.slice(0, Math.min(Number(p.get('limit')) || 200, 500));
	return { events: list, next_cursor: null, count: list.length };
}

export const mockCities = (ds: Dataset = handmade): City[] => ds.cities;
export const mockCategories = (ds: Dataset = handmade): Category[] => ds.categories;
export const mockPlaces = (q: string, ds: Dataset = handmade): Place[] =>
	ds.places.filter((pl) => pl.label.toLowerCase().includes(q.toLowerCase()));
