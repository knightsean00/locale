import type { LatLon } from '$lib/types';

const KEY = 'locale-location';

/** Beyond this the browser fix is probably IP-based and worth a nudge to set it by hand. */
export const POOR_ACCURACY_M = 1000;

export const isPoorAccuracy = (m: number | null): m is number => m !== null && m > POOR_ACCURACY_M;

export type LocationSource = 'device' | 'manual';

export const locationLabel = (s: LocationSource): string => (s === 'manual' ? 'My location (set manually)' : 'Near me');

const valid = (p: unknown): p is LatLon =>
	!!p &&
	typeof (p as LatLon).lat === 'number' &&
	typeof (p as LatLon).lon === 'number' &&
	Math.abs((p as LatLon).lat) <= 90 &&
	Math.abs((p as LatLon).lon) <= 180;

const browserStorage = (): Storage | null => {
	try {
		return typeof localStorage === 'undefined' ? null : localStorage;
	} catch {
		return null;
	}
};

export function loadManualLocation(storage: Storage | null = browserStorage()): LatLon | null {
	try {
		const raw = storage?.getItem(KEY);
		if (!raw) return null;
		const p = JSON.parse(raw);
		return valid(p) ? { lat: p.lat, lon: p.lon } : null;
	} catch {
		return null;
	}
}

export function saveManualLocation(p: LatLon, storage: Storage | null = browserStorage()) {
	try {
		storage?.setItem(KEY, JSON.stringify({ lat: p.lat, lon: p.lon }));
	} catch {
		/* storage blocked; the choice lasts for this visit only */
	}
}

export function clearManualLocation(storage: Storage | null = browserStorage()) {
	try {
		storage?.removeItem(KEY);
	} catch {
		/* nothing to clear */
	}
}
