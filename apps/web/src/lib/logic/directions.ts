export type MapApp = 'google' | 'apple' | 'osm';

export const MAP_APPS: { key: MapApp; label: string; short: string }[] = [
	{ key: 'google', label: 'Google Maps', short: 'Google' },
	{ key: 'apple', label: 'Apple Maps', short: 'Apple' },
	{ key: 'osm', label: 'OpenStreetMap', short: 'OSM' }
];

/** Destination only; nothing about the user goes into these URLs. */
export function directionsHref(app: MapApp, lat: number, lon: number): string {
	const dest = `${lat.toFixed(5)},${lon.toFixed(5)}`;
	if (app === 'google') return `https://www.google.com/maps/dir/?api=1&destination=${dest}`;
	if (app === 'apple') return `https://maps.apple.com/?daddr=${dest}`;
	return `https://www.openstreetmap.org/directions?route=%3B${lat.toFixed(5)}%2C${lon.toFixed(5)}`;
}

export const isApplePlatform = (platform: string, userAgent = ''): boolean =>
	/Mac|iPhone|iPad|iPod/i.test(platform) || /iPhone|iPad|iPod/i.test(userAgent);

/** The remembered choice first when valid, else platform order (Apple first on Apple devices). */
export function orderedApps(apple: boolean, last: string | null): MapApp[] {
	const base: MapApp[] = apple ? ['apple', 'google', 'osm'] : ['google', 'apple', 'osm'];
	const hit = base.find((a) => a === last);
	return hit ? [hit, ...base.filter((a) => a !== hit)] : base;
}

const KEY = 'locale-directions';

export function loadLastApp(): string | null {
	try {
		return localStorage.getItem(KEY);
	} catch {
		return null;
	}
}

export function saveLastApp(app: MapApp) {
	try {
		localStorage.setItem(KEY, app);
	} catch {
		/* storage blocked; the choice just is not remembered */
	}
}
