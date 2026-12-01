import { describe, expect, it } from 'vitest';
import { effectiveRange, localDate, presetRange, rangeLabel } from './daterange';

// Wed 7 Oct 2026, 23:30 UTC is already Thu 8 Oct in Tokyo
const now = new Date('2026-10-07T23:30:00Z');

describe('presetRange', () => {
	it('formats dates in the given zone, not UTC', () => {
		expect(localDate(now, 'Europe/London')).toBe('2026-10-08');
		expect(localDate(now, 'America/New_York')).toBe('2026-10-07');
		expect(presetRange('today', now, 'Asia/Tokyo')).toEqual({ from: '2026-10-08', to: '2026-10-08' });
		expect(presetRange('today', now, 'America/New_York')).toEqual({ from: '2026-10-07', to: '2026-10-07' });
	});
	it('covers one day for today and tomorrow', () => {
		expect(presetRange('tomorrow', now, 'Europe/London')).toEqual({ from: '2026-10-09', to: '2026-10-09' });
	});
	it('weekend runs Saturday to Sunday, or just today on a Sunday', () => {
		expect(presetRange('weekend', now, 'Europe/London')).toEqual({ from: '2026-10-10', to: '2026-10-11' });
		expect(presetRange('weekend', new Date('2026-10-11T10:00:00Z'), 'Europe/London')).toEqual({ from: '2026-10-11', to: '2026-10-11' });
		expect(presetRange('weekend', new Date('2026-10-10T10:00:00Z'), 'Europe/London')).toEqual({ from: '2026-10-10', to: '2026-10-11' });
	});
	it('spans whole days for the rolling presets', () => {
		expect(presetRange('week', now, 'Europe/London')).toEqual({ from: '2026-10-08', to: '2026-10-14' });
		expect(presetRange('month', now, 'Europe/London')).toEqual({ from: '2026-10-08', to: '2026-11-06' });
	});
});

describe('rangeLabel', () => {
	const tz = 'Europe/London';
	it('names open, preset and custom ranges', () => {
		expect(rangeLabel({ from: '', to: '' }, now, tz)).toBe('Any date');
		expect(rangeLabel(presetRange('weekend', now, tz), now, tz)).toBe('This weekend');
		expect(rangeLabel({ from: '2026-12-12', to: '2026-12-20' }, now, tz)).toBe('12 Dec to 20 Dec');
		expect(rangeLabel({ from: '2026-12-12', to: '2026-12-12' }, now, tz)).toBe('12 Dec');
		expect(rangeLabel({ from: '2026-12-12', to: '' }, now, tz)).toBe('From 12 Dec');
		expect(rangeLabel({ from: '', to: '2026-12-20' }, now, tz)).toBe('Until 20 Dec');
	});
	it('adds the year when a date is in another year', () => {
		expect(rangeLabel({ from: '2026-12-20', to: '2027-01-03' }, now, tz)).toBe('20 Dec 2026 to 3 Jan 2027');
	});
});

describe('effectiveRange', () => {
	it('clamps a stale or far-off range into [today, a year ahead]', () => {
		expect(effectiveRange({ from: '2026-01-01', to: '2026-10-09' }, now, 'Europe/London')).toEqual({ from: '2026-10-08', to: '2026-10-09' });
		expect(effectiveRange({ from: '', to: '2030-01-01' }, now, 'Europe/London')).toEqual({ from: '', to: '2027-10-08' });
	});
});
