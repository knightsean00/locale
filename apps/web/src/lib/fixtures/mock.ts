import data from './data.json';
import { ApiError } from '$lib/logic/apierror';
import { localDate } from '$lib/logic/filters';
import type { Category, City, EventItem, EventsResponse, Place } from '$lib/types';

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

const cities = data.cities as City[];
const LONDON_TZ = 'Europe/London';
/** Mirrors the API's cap on a city-less viewport query, in square degrees. */
const MAX_BBOX_DEG2 = 4;

function offsetOf(at: Date, tz: string): string {
	const part = new Intl.DateTimeFormat('en-GB', { timeZone: tz, timeZoneName: 'longOffset' })
		.formatToParts(at)
		.find((p) => p.type === 'timeZoneName')?.value;
	const m = /GMT([+-]\d\d:\d\d)/.exec(part ?? '');
	return m ? m[1] : '+00:00';
}

const iso = (date: string, time: string, tz: string) => `${date}T${time}:00${offsetOf(new Date(`${date}T${time}:00Z`), tz)}`;

function clock(now: Date, plusMin: number, tz: string): { date: string; time: string } {
	const t = new Date(now.getTime() + plusMin * 60000);
	const f = new Intl.DateTimeFormat('en-GB', { timeZone: tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
	return { date: localDate(t, tz), time: f.format(t) };
}

function build(f: Fx, now: Date): EventItem {
	const tz = f.tz ?? LONDON_TZ;
	const currency = f.currency ?? 'GBP';
	let date = localDate(now, tz, f.day);
	let time = f.time;
	if (time.startsWith('+')) ({ date, time } = clock(now, Number(time.slice(1)), tz));
	const times = f.series ? f.series.map((t, i) => iso(localDate(now, tz, f.day + (i < 3 ? i : 0)), t, tz)) : [iso(date, time, tz)];
	return {
		id: f.id,
		title: f.title,
		description: f.desc,
		status: f.cancelled ? 'cancelled' : 'scheduled',
		next: { starts_at: iso(date, time, tz), ends_at: null, local_date: date, local_time: time, tz, lat: f.lat, lon: f.lon },
		upcoming_count: times.length,
		upcoming_times: times,
		is_series: times.length > 1,
		venue: { id: 1000 + f.id, name: f.venue, address: null },
		distance_m: null,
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

function metres(a: { lat: number; lon: number }, b: { lat: number; lon: number }): number {
	const r = Math.PI / 180;
	const h =
		Math.sin(((b.lat - a.lat) * r) / 2) ** 2 +
		Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(((b.lon - a.lon) * r) / 2) ** 2;
	return Math.round(12742000 * Math.asin(Math.sqrt(h)));
}

const priceKey = (e: EventItem) => e.price.min;

/** A tiny in-memory stand-in for GET /api/v1/events (city-less viewport queries only). */
export function mockEvents(p: URLSearchParams, now = new Date()): EventsResponse {
	const ref = p.get('lat') && p.get('lon') ? { lat: Number(p.get('lat')), lon: Number(p.get('lon')) } : null;
	const bbox = p.get('bbox')?.split(',').map(Number);
	const maxD = p.get('max_distance_m') ? Number(p.get('max_distance_m')) : null;
	const [from, to] = [p.get('from'), p.get('to')];
	const cats = p.get('cats')?.split(',');
	const exclude = p.get('exclude_cats')?.split(',');
	if (bbox && (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) > MAX_BBOX_DEG2) {
		throw new ApiError('bbox is too large, zoom in', 400, 'bbox_too_large');
	}
	const q = p.get('q')?.toLowerCase();
	const [tf, tt] = [p.get('tod_from'), p.get('tod_to')];

	let list = (data.events as Fx[]).map((f) => build(f, now));
	if (ref) list.forEach((e) => (e.distance_m = metres(ref, e.next)));
	list = list.filter((e) => {
		if (bbox && (e.next.lon < bbox[0] || e.next.lat < bbox[1] || e.next.lon > bbox[2] || e.next.lat > bbox[3])) return false;
		if (maxD !== null && ref && (e.distance_m ?? Infinity) > maxD) return false;
		if (from && e.next.local_date < from) return false;
		if (to && e.next.local_date > to) return false;
		if (tf && tt && (e.next.local_time < tf || e.next.local_time > tt)) return false;
		if (p.get('free') === 'true' && e.price.state !== 'free') return false;
		if (cats && !e.categories.some((c) => cats.includes(c))) return false;
		if (exclude && e.categories.some((c) => exclude.includes(c))) return false;
		if (q && !`${e.title} ${e.venue?.name ?? ''}`.toLowerCase().includes(q)) return false;
		return true;
	});

	const sort = p.get('sort') ?? 'soon';
	const unknownLast = (a: EventItem, b: EventItem, dir: 1 | -1) =>
		(priceKey(a) === null ? 1 : 0) - (priceKey(b) === null ? 1 : 0) || dir * ((priceKey(a) ?? 0) - (priceKey(b) ?? 0));
	list.sort((a, b) => {
		if (sort === 'near') return (a.distance_m ?? 0) - (b.distance_m ?? 0);
		if (sort === 'price_asc') return unknownLast(a, b, 1);
		if (sort === 'price_desc') return unknownLast(a, b, -1);
		if (sort === 'az') return a.title.localeCompare(b.title);
		return a.next.starts_at.localeCompare(b.next.starts_at);
	});
	return { events: list, next_cursor: null, count: list.length };
}

export const mockCities = (): City[] => cities;
export const mockCategories = (): Category[] => data.categories;
export const mockPlaces = (q: string): Place[] =>
	data.places.filter((pl) => pl.label.toLowerCase().includes(q.toLowerCase()));
