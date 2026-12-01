import type { BBox, LatLon } from '$lib/types';

const R = Math.PI / 180;
const EARTH_M = 6371008.8;

export function haversine(a: LatLon, b: LatLon): number {
	const h = Math.sin(((b.lat - a.lat) * R) / 2) ** 2 + Math.cos(a.lat * R) * Math.cos(b.lat * R) * Math.sin(((b.lon - a.lon) * R) / 2) ** 2;
	return 2 * EARTH_M * Math.asin(Math.sqrt(h));
}

/** Largest distance from the first point to any other, in metres. */
export function spreadMetres(points: LatLon[]): number {
	return points.reduce((m, p) => Math.max(m, haversine(points[0], p)), 0);
}

/** Closed ring of [lon, lat] approximating a circle. */
export function circleRing(c: LatLon, metres: number, steps = 64): [number, number][] {
	const dLat = metres / EARTH_M / R;
	const dLon = dLat / Math.cos(c.lat * R);
	const ring: [number, number][] = [];
	for (let i = 0; i <= steps; i++) {
		const t = (i / steps) * 2 * Math.PI;
		ring.push([c.lon + dLon * Math.cos(t), c.lat + dLat * Math.sin(t)]);
	}
	return ring;
}

export function ringBounds(ring: [number, number][]): BBox {
	const lons = ring.map((p) => p[0]);
	const lats = ring.map((p) => p[1]);
	return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)];
}
