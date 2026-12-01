import { describe, expect, it } from 'vitest';
import { defaultFilters } from './filters';
import { decodeState, encodeState, type UrlState } from './urlstate';

const full: UrlState = {
	filters: { ...defaultFilters(), q: 'jazz', distMode: 'cycle', distVal: 15, tFrom: 34, tTo: 44, from: '2026-12-01', to: '2026-12-24', free: true, cats: ['music', 'sport'], exclCats: ['networking'] },
	sort: 'price_desc',
	sel: 42,
	view: { lat: 51.5308, lon: -0.1238, zoom: 13.5 }
};

const now = new Date('2026-10-07T10:00:00Z');
const tz = 'Europe/London';

describe('url state', () => {
	it('round-trips', () => {
		expect(decodeState(encodeState(full))).toEqual(full);
	});
	it('keeps excludes separate from includes', () => {
		const p = encodeState(full);
		expect(p.get('cats')).toBe('music,sport');
		expect(p.get('xcats')).toBe('networking');
		expect(decodeState(new URLSearchParams('cats=music&xcats=music,sport')).filters.exclCats).toEqual(['sport']);
	});
	it('keeps the default state out of the URL', () => {
		const empty: UrlState = { filters: defaultFilters(), sort: 'soon', sel: null, view: null };
		expect(encodeState(empty).toString()).toBe('');
		expect(decodeState(new URLSearchParams())).toEqual(empty);
	});
	it('defaults to the next 7 days when the URL names no dates', () => {
		const s = decodeState(new URLSearchParams(), now, tz);
		expect([s.filters.from, s.filters.to]).toEqual(['2026-10-07', '2026-10-13']);
	});
	it('keeps Any date explicit in the URL', () => {
		const any: UrlState = { filters: { ...defaultFilters(now, tz), from: '', to: '' }, sort: 'soon', sel: null, view: null };
		expect(encodeState(any, now, tz).get('date')).toBe('any');
		expect(decodeState(encodeState(any, now, tz), now, tz)).toEqual(any);
	});
	it('falls back to the default for a reversed range', () => {
		const s = decodeState(new URLSearchParams('from=2026-12-24&to=2026-12-01'), now, tz);
		expect([s.filters.from, s.filters.to]).toEqual(['2026-10-07', '2026-10-13']);
	});
	it('ignores malformed values', () => {
		const s = decodeState(new URLSearchParams('dist=walk:7&time=25:00-26:00&from=noon&to=2026-02-30&sort=bogus&sel=x&ll=99,999,50'));
		expect(s.filters.distMode).toBe('any');
		expect(s.filters.tFrom).toBe(0);
		expect([s.filters.from, s.filters.to]).toEqual([defaultFilters().from, defaultFilters().to]);
		expect(s.sort).toBe('soon');
		expect(s.sel).toBeNull();
		expect(s.view).toBeNull();
	});
});
