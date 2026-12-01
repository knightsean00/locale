import { describe, expect, it } from 'vitest';
import { CATEGORY_SLUGS, GENERIC_ICON, ICON_KEYS, clusterCounters, clusterIconExpression, iconKey, mostCommon } from './categoryIcons';
import { ICON_PATHS } from '../map/icons';

describe('iconKey', () => {
	it('uses the first known category', () => {
		expect(iconKey(['mystery', 'film', 'music'])).toBe('film');
	});
	it('prefers volunteering over community whatever the order', () => {
		expect(iconKey(['community', 'volunteering'])).toBe('volunteering');
		expect(CATEGORY_SLUGS.indexOf('volunteering')).toBeLessThan(CATEGORY_SLUGS.indexOf('community'));
	});
	it('falls back to the generic icon', () => {
		expect(iconKey([])).toBe(GENERIC_ICON);
		expect(iconKey(undefined)).toBe(GENERIC_ICON);
		expect(iconKey(['unknown'])).toBe(GENERIC_ICON);
	});
});

describe('mostCommon', () => {
	it('picks the largest count', () => {
		expect(mostCommon({ music: 2, film: 5, sport: 1 })).toBe('film');
	});
	it('breaks ties by icon order', () => {
		expect(mostCommon({ film: 3, music: 3 })).toBe('music');
	});
	it('is generic when empty', () => {
		expect(mostCommon({})).toBe(GENERIC_ICON);
	});
});

describe('icon coverage', () => {
	it('has a glyph for every key', () => {
		for (const k of ICON_KEYS) expect(ICON_PATHS[k], k).toBeTruthy();
		expect(CATEGORY_SLUGS.length + 1).toBe(ICON_KEYS.length);
	});
	it('has one counter per key and a branch per key', () => {
		expect(Object.keys(clusterCounters())).toHaveLength(ICON_KEYS.length);
		const expr = clusterIconExpression();
		expect(expr[0]).toBe('case');
		expect(expr).toHaveLength(1 + ICON_KEYS.length * 2 + 1);
	});
});
