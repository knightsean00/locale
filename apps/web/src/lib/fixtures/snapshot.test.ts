import { localDate } from '$lib/logic/filters';
import portfolio from './portfolio.json';
import { describe, expect, it } from 'vitest';
import { mockCategories, mockCities, mockEvents } from './mock';
import { redate, snapshotDataset, weekShift, type SnapEvent, type Snapshot } from './snapshot';

const TZ = 'Europe/London';
const ev = (id: number, over: Partial<SnapEvent> = {}): SnapEvent => ({
	id,
	title: `Event ${id}`,
	description: null,
	status: 'scheduled',
	venue: { id: null, name: `Venue ${id}`, address: null },
	lat: 51.5,
	lon: -0.12,
	time_precision: 'exact',
	price: { state: 'known', min: 10, max: 10, currency: 'GBP' },
	categories: ['music'],
	sources: [],
	url: null,
	occ: [[0, '19:30']],
	...over
});

// Exported on Tuesday 2026-06-09 (local), so offset 0 is a Tuesday.
const EXPORTED = '2026-06-09T09:00:00Z';
const at = (e: SnapEvent, now: string) => {
	const d = new Date(now);
	return redate(e, TZ, EXPORTED, weekShift(EXPORTED, TZ, d), localDate(d, TZ)).occurrences;
};
const weekday = (ymd: string) => new Date(`${ymd}T00:00:00Z`).getUTCDay();

describe('weekShift', () => {
	it('moves by whole weeks only', () => {
		const shift = (now: string) => weekShift(EXPORTED, TZ, new Date(now));
		expect(shift('2026-06-09T12:00:00Z')).toBe(0);
		expect(shift('2026-06-15T12:00:00Z')).toBe(0);
		expect(shift('2026-06-16T12:00:00Z')).toBe(7);
		expect(shift('2026-06-19T12:00:00Z')).toBe(7);
		expect(shift('2026-06-30T12:00:00Z')).toBe(21);
	});

	it('counts local days, not UTC days', () => {
		// 23:30Z on the 15th is already the 16th in London (BST)
		expect(weekShift(EXPORTED, TZ, new Date('2026-06-15T23:30:00Z'))).toBe(7);
	});
});

describe('redate', () => {
	it('keeps a Tuesday event on a Tuesday when viewed 10 days later', () => {
		const [o] = at(ev(1, { occ: [[7, '19:30']] }), '2026-06-19T09:00:00Z');
		expect(o.local_date).toBe('2026-06-23');
		expect(weekday(o.local_date)).toBe(2);
		expect(o.local_time).toBe('19:30');
		expect(o.starts_at).toBe('2026-06-23T19:30:00+01:00');
	});

	it('keeps the export date when viewed within the same week', () => {
		const [o] = at(ev(1, { occ: [[3, '19:30']] }), '2026-06-11T09:00:00Z');
		expect(o.local_date).toBe('2026-06-12');
		expect(weekday(o.local_date)).toBe(5);
	});

	it('follows the clock change when the shifted week is after it', () => {
		// Saturday 13 Jun 19:30 BST (offset 4) becomes Saturday 31 Oct (after BST ended on the 25th): same wall clock, new offset
		const [o] = at(ev(1, { occ: [[4, '19:30']] }), '2026-10-27T09:00:00Z');
		expect(o.local_date).toBe('2026-10-31');
		expect(o.starts_at).toBe('2026-10-31T19:30:00+00:00');
		const [spring] = at(ev(1, { occ: [[4, '12:00']] }), '2027-03-30T09:00:00Z');
		expect(weekday(spring.local_date)).toBe(6);
		expect(spring.starts_at).toBe(`${spring.local_date}T12:00:00+01:00`);
	});

	it('wraps a past occurrence one week and keeps its weekday', () => {
		// viewed Mon 15 Jun (shift 0): a Tuesday 19:30 event on the 9th wraps to Tue 16th
		const [o] = at(ev(1, { occ: [[0, '19:30']] }), '2026-06-15T09:00:00Z');
		expect(o.local_date).toBe('2026-06-16');
		expect(weekday(o.local_date)).toBe(2);
		expect(o.local_time).toBe('19:30');
	});

	it('wraps a series per occurrence, then dedupes and sorts', () => {
		const e = ev(1, { occ: [[0, '19:30'], [1, '19:30'], [7, '19:30'], [8, '10:00']] });
		const out = at(e, '2026-06-15T09:00:00Z').map((o) => o.starts_at);
		// Tue 9 and 16 collapse to the 16th; Wed 10 wraps to the 17th
		expect(out).toEqual(['2026-06-16T19:30:00+01:00', '2026-06-17T10:00:00+01:00', '2026-06-17T19:30:00+01:00']);
	});

	it('keeps a long run that is still on instead of wrapping it', () => {
		const [o] = at(ev(1, { occ: [[-30, '10:00']], dur: 60 * 24 * 60 }), '2026-06-09T09:00:00Z');
		expect(o.local_date).toBe('2026-05-10');
	});

	it('derives the end from the stored duration', () => {
		const [o] = at(ev(1, { occ: [[1, '23:00']], dur: 120 }), '2026-06-09T09:00:00Z');
		expect(o.ends_at).toBe('2026-06-11T01:00:00+01:00');
	});
});

const snap = (events: SnapEvent[]): Snapshot => ({
	exported_at: '2026-06-10T08:00:00Z',
	tz: TZ,
	cities: [{ slug: 'london', name: 'London', tz: TZ, center: { lat: 51.5, lon: -0.12 }, bbox: [-0.5, 51.28, 0.33, 51.69] }],
	categories: [{ slug: 'music', label: 'Music' }],
	events
});

const now = new Date('2026-06-10T14:00:00Z'); // 15:00 BST, Wednesday
const run = (events: SnapEvent[], q = '') => {
	const ds = snapshotDataset(snap(events), []);
	return mockEvents(new URLSearchParams(q), now, ds).events;
};
const ids = (events: SnapEvent[], q = '') => run(events, q).map((e) => e.id);

describe('snapshot filtering', () => {
	const events = [
		ev(1, { occ: [[0, '19:30']], categories: ['music'], price: { state: 'free', min: 0, max: 0, currency: 'GBP' } }),
		ev(2, { occ: [[2, '12:00']], categories: ['comedy'], title: 'Late Laughs' }),
		ev(3, { occ: [[0, '10:00']], title: 'Gone already' }),
		ev(4, { occ: [[0, '14:45']], title: 'Just started' }),
		ev(5, { occ: [[0, '11:00']], dur: 600, title: 'Day long' }),
		ev(6, { occ: [[1, '18:00'], [8, '18:00'], [9, '18:00']], title: 'Series' }),
		ev(7, { occ: [[-30, '10:00']], dur: 60 * 24 * 60, title: 'Exhibition' }),
		ev(8, { occ: [[3, '20:00']], lat: 40.7, lon: -74, title: 'Elsewhere' })
	];

	it('hides what is over and keeps what is still on', () => {
		const out = ids(events);
		expect(out).not.toContain(3);
		expect(out).toEqual(expect.arrayContaining([1, 4, 5, 7]));
	});

	it('flags in_progress client-side', () => {
		const by = Object.fromEntries(run(events).map((e) => [e.id, e.next.in_progress]));
		expect(by[1]).toBe(false);
		expect(by[4]).toBe(true);
		expect(by[5]).toBe(true);
	});

	it('matches an exact date window, including a run that began earlier', () => {
		const out = ids(events, 'from=2026-06-10&to=2026-06-10');
		expect(out).toEqual(expect.arrayContaining([1, 4, 5, 7]));
		expect(out).not.toContain(2);
		expect(out).not.toContain(6);
	});

	it('picks the next occurrence inside the window and counts only those', () => {
		const e = run(events, 'from=2026-06-18&to=2026-06-19').find((x) => x.id === 6)!;
		expect(e.next.local_date).toBe('2026-06-18');
		expect(e.upcoming_count).toBe(2);
		expect(e.is_series).toBe(true);
		const all = run(events).find((x) => x.id === 6)!;
		expect(all.upcoming_times).toHaveLength(3);
	});

	it('filters by category, free, text, time of day and bbox', () => {
		expect(ids(events, 'cats=comedy')).toEqual([2]);
		expect(ids(events, 'exclude_cats=comedy')).not.toContain(2);
		expect(ids(events, 'free=true')).toEqual([1]);
		expect(ids(events, 'q=laughs')).toEqual([2]);
		expect(ids(events, 'tod_from=19:00&tod_to=21:00')).toEqual([1, 8]);
		expect(ids(events, 'bbox=-75,40,-73,41')).toEqual([8]);
	});

	it('rejects an over-large viewport like the API', () => {
		expect(() => run(events, 'bbox=-5,50,5,55')).toThrow(/too large/);
	});

	it('sorts soonest first with long runs last, and by distance', () => {
		const out = ids(events);
		expect(out.indexOf(4)).toBeLessThan(out.indexOf(1));
		expect(out.at(-1)).toBe(7);
		const near = run(events, 'lat=51.5&lon=-0.12&sort=near&bbox=-1,51,1,52');
		expect(near.every((e) => e.distance_m !== null)).toBe(true);
	});

	it('serves cities and categories from the snapshot', () => {
		const ds = snapshotDataset(snap([]), []);
		expect(mockCities(ds).map((c) => c.slug)).toEqual(['london']);
		expect(mockCategories(ds)).toHaveLength(1);
	});
});

describe('portfolio.json near term', () => {
	const snapshot = portfolio as unknown as Snapshot;
	const week = (now: string) => {
		const d = new Date(now);
		const today = localDate(d, TZ);
		const p = new URLSearchParams({ from: today, to: localDate(d, TZ, 6), limit: '500' });
		return mockEvents(p, d, snapshotDataset(snapshot, [])).events.length;
	};

	it('has about as many events in the next 7 days on any day of the cycle', () => {
		const start = new Date(snapshot.exported_at);
		const base = week(start.toISOString());
		expect(base).toBeGreaterThan(100);
		for (let day = 1; day <= 13; day++) {
			const now = new Date(start.getTime() + day * 86400000).toISOString();
			expect(week(now), `day ${day}`).toBeGreaterThan(base * 0.8);
		}
	}, 30000);
});
