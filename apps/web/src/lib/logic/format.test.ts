import { describe, expect, it } from 'vitest';
import { descriptionOrFallback, noDescriptionText, priceLabel, seriesLabel, whenLabel, whenParts, soonLabel, sourceInfo, onNowLabel, startBadge } from './format';

describe('seriesLabel', () => {
	it('summarises a daily series with several times', () => {
		const times = [
			'2026-10-06T07:00:00+01:00', '2026-10-06T08:00:00+01:00', '2026-10-06T14:00:00+01:00', '2026-10-06T16:00:00+01:00',
			'2026-10-07T07:00:00+01:00', '2026-10-07T08:00:00+01:00'
		];
		expect(seriesLabel(times)).toBe('Daily · 07:00, 08:00, 14:00 and more');
	});
	it('detects weekly series', () => {
		expect(seriesLabel(['2026-10-06T19:00:00+01:00', '2026-10-13T19:00:00+01:00'])).toBe('Weekly on Tuesdays · 19:00');
	});
	it('handles irregular dates and single entries', () => {
		expect(seriesLabel(['2026-10-06T19:00:00+01:00', '2026-10-09T19:00:00+01:00'])).toBe('Several dates · 19:00');
		expect(seriesLabel(['2026-10-06T19:00:00+01:00'])).toBe('');
	});
});

const at = (local_date: string, local_time = '19:30', time_precision?: 'exact' | 'hour' | 'day', tz = 'Europe/London') => ({
	next: { local_date, local_time, time_precision, tz }
});

/** Noon UTC on a date: the same calendar day in London and New York. */
const on = (ymd: string) => new Date(`${ymd}T12:00:00Z`);

describe('whenLabel', () => {
	const today = '2026-10-07';
	it('uses words for today and tomorrow', () => {
		expect(whenLabel(at('2026-10-07'), on(today))).toBe('Today 19:30');
		expect(whenLabel(at('2026-10-08'), on(today))).toBe('Tomorrow 19:30');
	});
	it('uses the weekday within the next 6 days', () => {
		expect(whenLabel(at('2026-10-10'), on(today))).toBe('Sat 19:30');
		expect(whenLabel(at('2026-10-13'), on(today))).toBe('Tue 19:30');
	});
	it('spells out the date from 7 days on', () => {
		expect(whenLabel(at('2026-10-14'), on(today))).toBe('Wed 14 Oct, 19:30');
		expect(whenLabel(at('2026-10-22'), on(today))).toBe('Thu 22 Oct, 19:30');
	});
	it('adds the year only when it is not the current year', () => {
		expect(whenLabel(at('2027-01-03'), on(today))).toBe('Sun 3 Jan 2027, 19:30');
		expect(whenLabel(at('2026-12-31'), on(today))).toBe('Thu 31 Dec, 19:30');
	});
	it('leaves the time out for day-precision events', () => {
		expect(whenLabel(at('2026-10-07', '00:00', 'day'), on(today))).toBe('Today');
		expect(whenLabel(at('2026-10-14', '00:00', 'day'), on(today))).toBe('Wed 14 Oct');
		expect(whenParts(at('2026-10-10', '00:00', 'day').next, on(today))).toEqual({ day: 'Sat', date: null, time: null });
		expect(whenLabel(at('2026-10-10', '19:30', 'hour'), on(today))).toBe('Sat 19:30');
	});
	it('counts calendar days across the BST to GMT change and midnight', () => {
		// clocks go back on 2026-10-25; local dates are already city-local, so no hour shift moves a day
		expect(whenLabel(at('2026-10-24', '23:30'), on('2026-10-17'))).toBe('Sat 24 Oct, 23:30');
		expect(whenLabel(at('2026-10-24', '23:30'), on('2026-10-18'))).toBe('Sat 23:30');
		expect(whenLabel(at('2026-10-26', '00:15'), on('2026-10-25'))).toBe('Tomorrow 00:15');
		expect(whenLabel(at('2026-10-25', '23:45'), on('2026-10-25'))).toBe('Today 23:45');
		expect(whenLabel(at('2026-03-29', '00:30'), on('2026-03-28'))).toBe('Tomorrow 00:30');
	});
});

describe('per-event time zone', () => {
	// 02:00 on Thu 8 Oct in London is still 21:00 on Wed 7 Oct in New York
	const device = new Date('2026-10-08T01:00:00Z');
	it('computes today in the event zone, not the viewer zone', () => {
		const nyc = at('2026-10-07', '20:00', 'exact', 'America/New_York');
		const london = at('2026-10-07', '20:00', 'exact', 'Europe/London');
		expect(whenLabel(nyc, device)).toBe('Today 20:00');
		expect(whenLabel(london, device)).toBe('Wed 7 Oct, 20:00');
	});
	it('reads tomorrow in the event zone too', () => {
		expect(whenParts(at('2026-10-08', '09:00', 'exact', 'America/New_York').next, device).day).toBe('Tomorrow');
		expect(whenParts(at('2026-10-08', '09:00', 'exact', 'Europe/London').next, device).day).toBe('Today');
	});
});

describe('locale', () => {
	it('spells dates in the viewer language', () => {
		const e = at('2026-10-14', '19:30');
		expect(whenLabel(e, on('2026-10-07'), 'en-GB')).toBe('Wed 14 Oct, 19:30');
		expect(whenLabel(e, on('2026-10-07'), 'en-US')).toBe('Wed Oct 14, 19:30');
	});
	it('formats price in the event currency for the viewer locale', () => {
		const p = (currency: string) => ({ state: 'known' as const, min: 7, max: 12, currency });
		expect(priceLabel(p('GBP'), 'en-GB')).toBe('£7.00 to £12.00');
		expect(priceLabel(p('USD'), 'en-US')).toBe('$7.00 to $12.00');
		expect(priceLabel(p('USD'), 'en-GB')).toBe('US$7.00 to US$12.00');
		expect(priceLabel(p('GBP'), 'en-US')).toBe('£7.00 to £12.00');
	});
	it('falls back for a currency code Intl rejects', () => {
		expect(priceLabel({ state: 'known', min: 5, max: 5, currency: 'XX' }, 'en-GB')).toBe('XX 5.00');
	});
});

describe('description fallback', () => {
	it('uses the source name when there is no description', () => {
		expect(descriptionOrFallback(null, 'Dice')).toEqual({ text: null, fallback: "Dice doesn't share a description. The full listing has the details." });
		expect(descriptionOrFallback('   ', null).fallback).toBe(noDescriptionText(null));
	});
	it('passes real descriptions through', () => {
		expect(descriptionOrFallback(' Hello ', 'Dice')).toEqual({ text: 'Hello', fallback: null });
	});
});

describe('labels', () => {
	it('flags events starting within 90 minutes', () => {
		const now = new Date('2026-10-06T18:00:00Z');
		expect(soonLabel('2026-10-06T18:40:00Z', now)).toBe('Starts in 40 min');
		expect(soonLabel('2026-10-06T19:15:00Z', now)).toBe('Starts in 1 h 15 min');
		expect(soonLabel('2026-10-06T20:00:00Z', now)).toBeNull();
		expect(soonLabel('2026-10-06T17:00:00Z', now)).toBeNull();
	});
	it('formats prices', () => {
		expect(priceLabel({ state: 'free', min: 0, max: 0, currency: 'GBP' })).toBe('Free');
		expect(priceLabel({ state: 'unknown', min: null, max: null, currency: 'GBP' })).toBe('Price not listed');
		expect(priceLabel({ state: 'known', min: 7, max: 12, currency: 'GBP' })).toBe('£7.00 to £12.00');
	});
	it('builds source info', () => {
		const s = sourceInfo({ url: null, sources: [{ name: 'Dice', url: 'https://d/1' }, { name: 'Ticketmaster', url: 'https://t/1' }] });
		expect(s).toMatchObject({ cta: 'View on Dice', href: 'https://d/1', listedOn: 'Listed on Dice and Ticketmaster' });
		expect(sourceInfo({ url: null, sources: [] }).cta).toBe('View listing');
	});
});

describe('onNowLabel', () => {
	const run = { in_progress: true, local_date: '2026-10-01', ends_at: '2027-01-19T18:00:00+00:00' };
	it('is null unless the event is in progress', () => {
		expect(onNowLabel({ ...run, in_progress: false })).toBeNull();
		expect(onNowLabel({ local_date: '2026-10-01', ends_at: null })).toBeNull();
	});
	it('says only "On now" without an end or with a same-day end', () => {
		expect(onNowLabel({ ...run, ends_at: null })).toBe('On now');
		expect(onNowLabel({ ...run, local_date: '2026-10-07', ends_at: '2026-10-07T23:00:00+01:00' })).toBe('On now');
	});
	it('names the end date when it is on a later day', () => {
		expect(onNowLabel({ ...run, ends_at: '2026-11-19T18:00:00+00:00' })).toBe('On now until 19 Nov');
		expect(onNowLabel(run)).toBe('On now until 19 Jan 2027');
	});
	it('startBadge prefers on-now over the starts-in badge', () => {
		const next = { ...run, starts_at: '2026-10-01T10:00:00+01:00', lat: 0, lon: 0, local_time: '10:00', tz: 'Europe/London' };
		expect(startBadge({ ...next, ends_at: null }, new Date('2026-10-01T09:30:00Z'))).toBe('On now');
		expect(startBadge({ ...next, in_progress: false, ends_at: null }, new Date('2026-10-01T08:30:00Z'))).toBe('Starts in 30 min');
	});
});
