import { env } from '$env/dynamic/public';
import { ApiError } from './logic/apierror';
import { handmade, mockCategories, mockCities, mockEvents, mockPlaces, type Dataset } from './fixtures/mock';
import { PORTFOLIO } from './portfolio';
import type { Snapshot } from './fixtures/snapshot';
import type { Category, City, EventItem, EventsResponse, LatLon, Place } from './types';

const useFixtures = () => PORTFOLIO || env.PUBLIC_USE_FIXTURES === '1';
const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

let portfolioData: Promise<Dataset> | undefined;

/** The bundled snapshot in the static demo, else the small hand-made set. Loaded lazily to stay out of the normal bundle. */
function dataset(): Promise<Dataset> {
	if (!PORTFOLIO) return Promise.resolve(handmade);
	portfolioData ??= Promise.all([import('./fixtures/portfolio.json'), import('./fixtures/places.london'), import('./fixtures/snapshot')]).then(
		([snap, { londonPlaces }, { snapshotDataset }]) => snapshotDataset(snap.default as Snapshot, londonPlaces)
	);
	return portfolioData;
}

async function get<T>(path: string, params?: URLSearchParams, signal?: AbortSignal): Promise<T> {
	// Every caller serves fixtures in the demo; this keeps a stray call from reaching a server that is not there.
	if (PORTFOLIO) throw new ApiError('No API in the static demo', 503, null);
	const res = await fetch(`/api/v1${path}${params ? `?${params}` : ''}`, { signal });
	if (!res.ok) {
		let msg = `Request failed (${res.status})`;
		let code: string | null = null;
		try {
			const body = await res.json();
			if (typeof body.error === 'string') msg = body.error;
			if (typeof body.code === 'string') code = body.code;
		} catch {
			/* keep default */
		}
		throw new ApiError(msg, res.status, code);
	}
	return res.json() as Promise<T>;
}

export async function fetchCities(signal?: AbortSignal): Promise<City[]> {
	if (useFixtures()) return mockCities(await dataset());
	return (await get<{ cities: City[] }>('/cities', undefined, signal)).cities;
}

export async function fetchCategories(): Promise<Category[]> {
	if (useFixtures()) return mockCategories(await dataset());
	return (await get<{ categories: Category[] }>('/categories')).categories;
}

export async function fetchEvents(params: URLSearchParams, signal?: AbortSignal): Promise<EventsResponse> {
	if (useFixtures()) {
		await delay(150);
		return mockEvents(params, new Date(), await dataset());
	}
	return get<EventsResponse>('/events', params, signal);
}

export async function fetchEvent(id: number, signal?: AbortSignal): Promise<EventItem> {
	if (useFixtures()) {
		const hit = mockEvents(new URLSearchParams('limit=500'), new Date(), await dataset()).events.find((e) => e.id === id);
		if (!hit) throw new Error('Event not found');
		return hit;
	}
	return get<EventItem>(`/events/${id}`, undefined, signal);
}

/** `near` is the viewport centre; it biases results toward what the user is looking at. */
export async function fetchPlaces(q: string, near: LatLon | null, signal?: AbortSignal): Promise<Place[]> {
	if (useFixtures()) return mockPlaces(q, await dataset());
	const p = new URLSearchParams({ q });
	if (near) {
		p.set('lat', near.lat.toFixed(5));
		p.set('lon', near.lon.toFixed(5));
	}
	return (await get<{ places: Place[] }>('/geocode', p, signal)).places;
}
