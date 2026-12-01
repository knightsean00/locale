import { describe, expect, it } from 'vitest';
import { directionsHref, isApplePlatform, orderedApps } from './directions';

describe('directionsHref', () => {
	it('builds destination-only URLs', () => {
		expect(directionsHref('google', 51.5308, -0.1238)).toBe('https://www.google.com/maps/dir/?api=1&destination=51.53080,-0.12380');
		expect(directionsHref('apple', 51.5308, -0.1238)).toBe('https://maps.apple.com/?daddr=51.53080,-0.12380');
		expect(directionsHref('osm', 51.5308, -0.1238)).toBe('https://www.openstreetmap.org/directions?route=%3B51.53080%2C-0.12380');
	});
});

describe('orderedApps', () => {
	it('orders by platform', () => {
		expect(orderedApps(true, null)).toEqual(['apple', 'google', 'osm']);
		expect(orderedApps(false, null)).toEqual(['google', 'apple', 'osm']);
	});
	it('puts the remembered choice first and ignores junk', () => {
		expect(orderedApps(false, 'osm')).toEqual(['osm', 'google', 'apple']);
		expect(orderedApps(false, 'waze')).toEqual(['google', 'apple', 'osm']);
	});
});

describe('isApplePlatform', () => {
	it('detects macOS and iOS', () => {
		expect(isApplePlatform('MacIntel')).toBe(true);
		expect(isApplePlatform('iPhone')).toBe(true);
		expect(isApplePlatform('Linux x86_64', 'Mozilla/5.0 (X11; Linux)')).toBe(false);
	});
});
