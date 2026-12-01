import { describe, expect, it } from 'vitest';
import { catChipLabel, distChipLabel, timeChipLabel } from './chips';

describe('distChipLabel', () => {
	it('shows the active limit', () => {
		expect(distChipLabel({ distMode: 'any', distVal: 0 })).toBe('Any distance');
		expect(distChipLabel({ distMode: 'dist', distVal: 3000 })).toBe('< 3.0 km');
		expect(distChipLabel({ distMode: 'dist', distVal: 800 })).toBe('< 800 m');
		expect(distChipLabel({ distMode: 'walk', distVal: 10 })).toBe('< 10 min walk');
	});
});

describe('timeChipLabel', () => {
	it('names presets and spells out custom ranges', () => {
		expect(timeChipLabel({ tFrom: 0, tTo: 48 })).toBe('Any time');
		expect(timeChipLabel({ tFrom: 34, tTo: 44 })).toBe('Evening');
		expect(timeChipLabel({ tFrom: 36, tTo: 45 })).toBe('18:00 to 22:30');
	});
});


describe('catChipLabel', () => {
	const L = { music: 'Music', sport: 'Sport' };
	it('names one category and counts several', () => {
		expect(catChipLabel({ cats: [], exclCats: [] }, L)).toBe('Categories');
		expect(catChipLabel({ cats: ['music'], exclCats: [] }, L)).toBe('Music');
		expect(catChipLabel({ cats: [], exclCats: ['sport'] }, L)).toBe('Sport hidden');
		expect(catChipLabel({ cats: ['music', 'x'], exclCats: ['sport'] }, L)).toBe('3 categories');
	});
});
