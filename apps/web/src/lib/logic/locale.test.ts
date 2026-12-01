import { describe, expect, it } from 'vitest';
import { ALL_DISTANCE_PRESETS, browserLocale, distancePresets, fmtAccuracy, fmtDistance, unitsFor } from './locale';
import { distChipLabel } from './chips';
import { decodeState } from './urlstate';

describe('unitsFor', () => {
	it('is imperial for US, LR and MM regions only', () => {
		expect(unitsFor('en-US')).toBe('imperial');
		expect(unitsFor('en-LR')).toBe('imperial');
		expect(unitsFor('my-MM')).toBe('imperial');
		expect(unitsFor('en-GB')).toBe('metric');
		expect(unitsFor('de-DE')).toBe('metric');
	});
	it('infers the region of a bare language and survives junk', () => {
		expect(unitsFor('fr')).toBe('metric');
		expect(unitsFor('en')).toBe('imperial');
		expect(unitsFor('not a locale')).toBe('metric');
	});
});

describe('fmtDistance', () => {
	it('uses m and km for GB', () => {
		expect(fmtDistance(800, 'en-GB')).toBe('800 m');
		expect(fmtDistance(3000, 'en-GB')).toBe('3.0 km');
	});
	it('uses ft and mi for US', () => {
		expect(fmtDistance(60, 'en-US')).toBe('197 ft');
		expect(fmtDistance(402, 'en-US')).toBe('0.25 mi');
		expect(fmtDistance(1609, 'en-US')).toBe('1 mi');
		expect(fmtDistance(3219, 'en-US')).toBe('2 mi');
		expect(fmtDistance(5000, 'en-US')).toBe('3.1 mi');
	});
	it('keeps the GPS accuracy wording per unit system', () => {
		expect(fmtAccuracy(250, 'en-GB')).toBe('250 m');
		expect(fmtAccuracy(2400, 'en-GB')).toBe('2.4 km');
		expect(fmtAccuracy(12000, 'en-GB')).toBe('12 km');
		expect(fmtAccuracy(250, 'en-US')).toBe('820 ft');
		expect(fmtAccuracy(2400, 'en-US')).toBe('1.5 mi');
	});
});

describe('distance options', () => {
	it('are round numbers in the locale units, still metres underneath', () => {
		expect(distancePresets('en-GB')).toEqual([400, 800, 1500, 3000]);
		expect(distancePresets('en-US')).toEqual([402, 805, 1609, 3219]);
		expect(distancePresets('en-US').map((m) => fmtDistance(m, 'en-US'))).toEqual(['0.25 mi', '0.5 mi', '1 mi', '2 mi']);
	});
	it('label the filter chip in the locale units', () => {
		expect(distChipLabel({ distMode: 'dist', distVal: 800 }, 'en-GB')).toBe('< 800 m');
		expect(distChipLabel({ distMode: 'dist', distVal: 805 }, 'en-US')).toBe('< 0.5 mi');
	});
	it('accept either locale value in a shared URL', () => {
		for (const v of ALL_DISTANCE_PRESETS) expect(decodeState(new URLSearchParams(`dist=dist:${v}`)).filters.distVal).toBe(v);
		expect(decodeState(new URLSearchParams('dist=dist:123')).filters.distMode).toBe('any');
	});
});

describe('browserLocale', () => {
	it('uses navigator.language, else en-GB', () => {
		expect(browserLocale({ language: 'en-US' })).toBe('en-US');
		expect(browserLocale({ language: '' })).toBe('en-GB');
		expect(browserLocale({ language: 'bad_tag!' })).toBe('en-GB');
		expect(browserLocale(null)).toBe('en-GB');
	});
});
