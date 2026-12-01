import { describe, expect, it } from 'vitest';
import { circleRing, haversine, spreadMetres } from './geo';

describe('geo', () => {
	const kx = { lat: 51.5308, lon: -0.1238 };
	it('measures distance', () => {
		expect(haversine(kx, { lat: 51.5308, lon: -0.1238 })).toBe(0);
		expect(haversine(kx, { lat: 51.5398, lon: -0.1238 })).toBeGreaterThan(990);
		expect(haversine(kx, { lat: 51.5398, lon: -0.1238 })).toBeLessThan(1010);
	});
	it('tells same-place from spread-out points', () => {
		expect(spreadMetres([kx, { ...kx }, { lat: kx.lat + 0.00005, lon: kx.lon }])).toBeLessThan(30);
		expect(spreadMetres([kx, { lat: kx.lat + 0.01, lon: kx.lon }])).toBeGreaterThan(1000);
	});
	it('draws a closed ring at the right radius', () => {
		const ring = circleRing(kx, 800);
		expect(ring[0]).toEqual(ring[ring.length - 1]);
		const d = haversine(kx, { lat: ring[10][1], lon: ring[10][0] });
		expect(Math.abs(d - 800)).toBeLessThan(5);
	});
});
