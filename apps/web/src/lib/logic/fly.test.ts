import { describe, expect, it } from 'vitest';
import { shouldFly } from './fly';

describe('shouldFly', () => {
	const kx = { lat: 51.5308, lon: -0.1238 };
	it('flies when nothing is framed yet', () => {
		expect(shouldFly(null, kx)).toBe(true);
	});
	it('stays put for the same or a neighbouring spot', () => {
		expect(shouldFly(kx, { ...kx })).toBe(false);
		expect(shouldFly(kx, { lat: kx.lat + 0.00005, lon: kx.lon })).toBe(false);
	});
	it('flies to a different venue', () => {
		expect(shouldFly(kx, { lat: kx.lat + 0.01, lon: kx.lon })).toBe(true);
	});
});
