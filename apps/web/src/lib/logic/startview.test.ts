import { describe, expect, it } from 'vitest';
import { defaultView, loadLastView, pickStartView, saveLastView } from './startview';
import type { City } from '$lib/types';

const memory = (init: Record<string, string> = {}): Storage => {
	const m = new Map(Object.entries(init));
	return {
		getItem: (k) => m.get(k) ?? null,
		setItem: (k, v) => void m.set(k, v),
		removeItem: (k) => void m.delete(k),
		clear: () => m.clear(),
		key: () => null,
		get length() {
			return m.size;
		}
	};
};

const url = { lat: 1, lon: 2, zoom: 9 };
const saved = { lat: 40.7, lon: -74, zoom: 11 };
const user = { lat: 51.5, lon: -0.1 };

describe('pickStartView', () => {
	it('prefers a shared link, then the user, then the last position', () => {
		expect(pickStartView({ url, user, saved })).toEqual(url);
		expect(pickStartView({ url: null, user, saved })).toEqual({ ...user, zoom: 14 });
		expect(pickStartView({ url: null, user: null, saved })).toEqual(saved);
	});
	it('is null when nothing is known, leaving the default to the caller', () => {
		expect(pickStartView({ url: null, user: null, saved: null })).toBeNull();
	});
});

describe('last view storage', () => {
	it('round-trips and ignores junk or blocked storage', () => {
		const st = memory();
		saveLastView({ lat: 40.71234, lon: -74.00567, zoom: 11.26 }, st);
		expect(loadLastView(st)).toEqual({ lat: 40.7123, lon: -74.0057, zoom: 11.3 });
		expect(loadLastView(memory({ 'locale-view': '99,0,3' }))).toBeNull();
		expect(loadLastView(memory({ 'locale-view': 'nope' }))).toBeNull();
		expect(loadLastView(null)).toBeNull();
		const blocked = { getItem: () => { throw new Error('denied'); }, setItem: () => { throw new Error('denied'); } } as unknown as Storage;
		expect(loadLastView(blocked)).toBeNull();
		expect(() => saveLastView(saved, blocked)).not.toThrow();
	});
});

describe('defaultView', () => {
	const city = (slug: string, lat: number): City => ({ slug, name: slug, tz: 'UTC', center: { lat, lon: 0 }, bbox: [0, 0, 1, 1] });
	const cities = [city('nyc', 40), city('london', 51)];
	it('uses the configured view first', () => {
		expect(defaultView('48.85,2.35,11', cities, 'london')).toEqual({ lat: 48.85, lon: 2.35, zoom: 11 });
	});
	it('then the preferred city, then the first city', () => {
		expect(defaultView(undefined, cities, 'london')).toMatchObject({ lat: 51, zoom: 12 });
		expect(defaultView('garbage', cities, undefined)).toMatchObject({ lat: 40 });
	});
	it('falls back to a world view with no cities', () => {
		expect(defaultView(undefined, [], undefined).zoom).toBeLessThan(4);
	});
});
