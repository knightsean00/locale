import { describe, expect, it } from 'vitest';
import { catState, catSummary, toggleCat, defaultFilters, hasActiveFilters, toEventsParams, toMetres, walkMinutes, hhmm } from './filters';

describe('toMetres', () => {
	it('converts minutes with the documented speeds', () => {
		expect(toMetres('walk', 15)).toBe(960);
		expect(toMetres('cycle', 10)).toBe(1920);
		expect(toMetres('drive', 5)).toBe(800);
		expect(toMetres('dist', 1500)).toBe(1500);
	});
	it('is null when no distance filter applies', () => {
		expect(toMetres('any', 0)).toBeNull();
		expect(toMetres('walk', 0)).toBeNull();
	});
	it('rounds walk time up to at least a minute', () => {
		expect(walkMinutes(10)).toBe(1);
		expect(walkMinutes(640)).toBe(10);
	});
});

describe('category tri-state', () => {
	it('show only and hide are exclusive and togglable off', () => {
		let f = defaultFilters();
		const step = (m: 'include' | 'exclude') => (f = { ...f, ...toggleCat(f, 'music', m) });
		step('include');
		expect([catState(f, 'music'), f.cats, f.exclCats]).toEqual(['include', ['music'], []]);
		step('exclude');
		expect([catState(f, 'music'), f.cats, f.exclCats]).toEqual(['exclude', [], ['music']]);
		step('exclude');
		expect([catState(f, 'music'), f.cats, f.exclCats]).toEqual(['off', [], []]);
	});
	it('summarises for the chip label', () => {
		const L = { music: 'Music', comedy: 'Comedy', sport: 'Sport' };
		expect(catSummary(defaultFilters(), L)).toBe('Categories');
		expect(catSummary({ cats: ['music', 'comedy'], exclCats: [] }, L)).toBe('Music, Comedy');
		expect(catSummary({ cats: [], exclCats: ['sport'] }, L)).toBe('Sport hidden');
		expect(catSummary({ cats: ['music', 'comedy'], exclCats: ['sport'] }, L)).toBe('2 shown, 1 hidden');
	});
	it('leaves other categories alone', () => {
		const f = { ...defaultFilters(), cats: ['music'], exclCats: ['sport'] };
		expect(toggleCat(f, 'comedy', 'include')).toEqual({ cats: ['music', 'comedy'], exclCats: ['sport'] });
	});
	it('counts excludes as an active filter', () => {
		expect(hasActiveFilters({ ...defaultFilters(), exclCats: ['sport'] })).toBe(true);
		expect(hasActiveFilters(defaultFilters())).toBe(false);
		expect(hasActiveFilters({ ...defaultFilters(), from: '', to: '' })).toBe(true);
	});
});

describe('toEventsParams', () => {
	const ctx = { tz: 'Europe/London', now: new Date('2026-10-07T10:00:00Z'), bbox: [-0.2, 51.4, 0, 51.6] as [number, number, number, number], ref: { lat: 51.5, lon: -0.1 } };

	it('sends only what is set, plus the default next-7-days range', () => {
		const p = toEventsParams(defaultFilters(ctx.now, ctx.tz), 'soon', ctx);
		expect(p.get('from')).toBe('2026-10-07');
		expect(p.get('to')).toBe('2026-10-13');
		expect(p.get('bbox')).toBe('-0.20000,51.40000,0.00000,51.60000');
		expect(p.get('sort')).toBe('soon');
		for (const k of ['max_distance_m', 'tod_from', 'free', 'cats', 'exclude_cats', 'q']) expect(p.has(k)).toBe(false);
	});
	it('maps filters to params and drops bbox when a distance applies', () => {
		const f = { ...defaultFilters(), distMode: 'walk' as const, distVal: 10, tFrom: 34, tTo: 44, from: '2026-10-07', to: '2026-10-09', free: true, cats: ['music', 'comedy'], exclCats: ['sport', 'networking'], q: ' jazz ' };
		const p = toEventsParams(f, 'price_asc', ctx);
		expect(p.get('max_distance_m')).toBe('640');
		expect(p.has('bbox')).toBe(false);
		expect(p.get('tod_from')).toBe('17:00');
		expect(p.get('tod_to')).toBe('22:00');
		expect(p.get('from')).toBe('2026-10-07');
		expect(p.get('to')).toBe('2026-10-09');
		expect(p.get('free')).toBe('true');
		expect(p.get('cats')).toBe('music,comedy');
		expect(p.get('exclude_cats')).toBe('sport,networking');
		expect(p.get('q')).toBe('jazz');
		expect(p.get('lat')).toBe('51.50000');
	});
	it('never sends a city', () => {
		expect(toEventsParams(defaultFilters(), 'soon', ctx).has('city')).toBe(false);
	});
	it('sends no dates for Any date', () => {
		const p = toEventsParams({ ...defaultFilters(), from: '', to: '' }, 'soon', ctx);
		expect(p.has('from') || p.has('to')).toBe(false);
	});
	it('sends an open-ended range as one param', () => {
		const p = toEventsParams({ ...defaultFilters(), from: '2026-12-01', to: '' }, 'soon', ctx);
		expect(p.get('from')).toBe('2026-12-01');
		expect(p.has('to')).toBe(false);
	});
	it('falls back from near sort without a reference point', () => {
		expect(toEventsParams(defaultFilters(), 'near', { ...ctx, ref: null }).get('sort')).toBe('soon');
	});
	it('formats half hours', () => {
		expect(hhmm(0)).toBe('00:00');
		expect(hhmm(35)).toBe('17:30');
		expect(hhmm(48)).toBe('24:00');
	});
});
