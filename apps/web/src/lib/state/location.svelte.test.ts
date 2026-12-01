import { describe, expect, it } from 'vitest';
import { LocationState } from './location.svelte';
import { isPoorAccuracy, loadManualLocation, locationLabel } from '$lib/logic/location';
import { fmtAccuracy } from '$lib/logic/locale';

const memory = (init: Record<string, string> = {}): Storage => {
	const m = new Map(Object.entries(init));
	return {
		getItem: (k) => m.get(k) ?? null,
		setItem: (k, v) => void m.set(k, v),
		removeItem: (k) => void m.delete(k),
		clear: () => m.clear(),
		key: () => null,
		get length() {
			return m.size;
		}
	};
};

describe('LocationState', () => {
	it('persists a manual location and restores it in a new session', () => {
		const store = memory();
		const a = new LocationState(store);
		a.setManual({ lat: 51.5, lon: -0.12 });
		const b = new LocationState(store);
		expect(b.restore()).toBe(true);
		expect(b.point).toEqual({ lat: 51.5, lon: -0.12 });
		expect(b.source).toBe('manual');
	});

	it('ignores a device fix once a manual location is set', () => {
		const s = new LocationState(memory());
		s.setManual({ lat: 1, lon: 2 });
		expect(s.setDevice({ lat: 9, lon: 9 }, 50)).toBe(false);
		expect(s.point).toEqual({ lat: 1, lon: 2 });
	});

	it('forget clears storage and state so the device fix can apply again', () => {
		const store = memory();
		const s = new LocationState(store);
		s.setManual({ lat: 1, lon: 2 });
		s.forget();
		expect(s.point).toBeNull();
		expect(loadManualLocation(store)).toBeNull();
		expect(new LocationState(store).restore()).toBe(false);
		expect(s.setDevice({ lat: 9, lon: 9 }, 3000)).toBe(true);
		expect(s).toMatchObject({ source: 'device', accuracy: 3000 });
	});

	it('does not throw without storage', () => {
		const s = new LocationState(null);
		s.setManual({ lat: 1, lon: 2 });
		expect(s.restore()).toBe(false);
	});
});

describe('location helpers', () => {
	it('rejects corrupt or out of range stored values', () => {
		expect(loadManualLocation(memory({ 'locale-location': '{"lat":"x"}' }))).toBeNull();
		expect(loadManualLocation(memory({ 'locale-location': '{"lat":91,"lon":0}' }))).toBeNull();
		expect(loadManualLocation(memory({ 'locale-location': 'nope' }))).toBeNull();
	});

	it('labels and accuracy text', () => {
		expect(locationLabel('manual')).toBe('My location (set manually)');
		expect(locationLabel('device')).toBe('Near me');
		expect(isPoorAccuracy(1500)).toBe(true);
		expect(isPoorAccuracy(800)).toBe(false);
		expect(isPoorAccuracy(null)).toBe(false);
		expect(fmtAccuracy(250)).toBe('250 m');
		expect(fmtAccuracy(2400)).toBe('2.4 km');
		expect(fmtAccuracy(12000)).toBe('12 km');
	});
});
