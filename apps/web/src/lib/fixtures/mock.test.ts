import { describe, expect, it } from 'vitest';
import { mockEvents } from './mock';

const now = new Date('2026-10-07T10:00:00Z');
const cats = (p: string) => mockEvents(new URLSearchParams(p), now).events.map((e) => e.categories);

describe('mockEvents categories', () => {
	it('drops events with any excluded tag', () => {
		const all = cats('');
		const out = cats('exclude_cats=music,sport');
		expect(out.length).toBeLessThan(all.length);
		expect(out.flat()).not.toContain('music');
		expect(out.flat()).not.toContain('sport');
	});
	it('applies includes and excludes together', () => {
		expect(cats('cats=music,comedy&exclude_cats=music').flat().every((c) => c === 'comedy')).toBe(true);
	});
});
