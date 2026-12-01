import { parseView, type View } from './urlstate';
import type { City, LatLon } from '$lib/types';

const KEY = 'locale-view';
const USER_ZOOM = 14;
const CITY_ZOOM = 12;
const WORLD: View = { lat: 20, lon: 0, zoom: 2 };

const browserStorage = (): Storage | null => {
	try {
		return typeof localStorage === 'undefined' ? null : localStorage;
	} catch {
		return null;
	}
};

export function loadLastView(storage: Storage | null = browserStorage()): View | null {
	try {
		return parseView(storage?.getItem(KEY));
	} catch {
		return null;
	}
}

export function saveLastView(v: View, storage: Storage | null = browserStorage()) {
	try {
		storage?.setItem(KEY, `${v.lat.toFixed(4)},${v.lon.toFixed(4)},${v.zoom.toFixed(1)}`);
	} catch {
		/* storage blocked; the view is not remembered */
	}
}

export interface StartSources {
	/** A shared link's view */
	url: View | null;
	/** The user's location, if known */
	user: LatLon | null;
	/** The last map position seen in this browser */
	saved: View | null;
}

/** The first known source in order: shared link, user's location, last position. Null means use the default. */
export function pickStartView({ url, user, saved }: StartSources): View | null {
	if (url) return url;
	if (user) return { ...user, zoom: USER_ZOOM };
	return saved;
}

/** The configured default view ("lat,lon,zoom"), else the preferred city's centre, else the first city, else the world. */
export function defaultView(configured: string | undefined, cities: City[], prefer: string | undefined): View {
	const set = parseView(configured);
	if (set) return set;
	const city = cities.find((c) => c.slug === prefer) ?? cities[0];
	return city ? { ...city.center, zoom: CITY_ZOOM } : WORLD;
}
