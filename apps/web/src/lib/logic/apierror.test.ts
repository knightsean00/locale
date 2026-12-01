import { describe, expect, it } from 'vitest';
import { ApiError, loadFailure } from './apierror';
import { mockEvents } from '$lib/fixtures/mock';

describe('loadFailure', () => {
	it('treats bbox_too_large as a prompt to zoom in, not an error', () => {
		expect(loadFailure(new ApiError('bbox is too large, zoom in', 400, 'bbox_too_large'))).toEqual({ status: 'too_large' });
	});
	it('keeps other failures as errors with their message', () => {
		expect(loadFailure(new ApiError('bad bbox', 400, null))).toEqual({ status: 'error', error: 'bad bbox' });
		expect(loadFailure(new ApiError('boom', 500, 'internal'))).toEqual({ status: 'error', error: 'boom' });
		expect(loadFailure(new Error('offline'))).toEqual({ status: 'error', error: 'offline' });
		expect(loadFailure('x')).toEqual({ status: 'error', error: 'Something went wrong' });
	});
});

describe('fixture API', () => {
	const now = new Date('2026-10-07T10:00:00Z');
	it('rejects a country-sized bbox like the real API', () => {
		try {
			mockEvents(new URLSearchParams('bbox=-8,50,2,59'), now);
			expect.unreachable();
		} catch (e) {
			expect(loadFailure(e)).toEqual({ status: 'too_large' });
		}
	});
	it('serves events from any city in the box, each with its own tz and currency', () => {
		const ny = mockEvents(new URLSearchParams('bbox=-74.3,40.5,-73.7,40.9'), now).events;
		expect(ny.length).toBeGreaterThan(0);
		expect(new Set(ny.map((e) => e.next.tz))).toEqual(new Set(['America/New_York']));
		expect(new Set(ny.map((e) => e.price.currency))).toEqual(new Set(['USD']));
		const ldn = mockEvents(new URLSearchParams('bbox=-0.5,51.3,0.3,51.7'), now).events;
		expect(ldn.every((e) => e.next.tz === 'Europe/London')).toBe(true);
	});
});
