import { clearManualLocation, loadManualLocation, saveManualLocation, type LocationSource } from '$lib/logic/location';
import type { LatLon } from '$lib/types';

/** Where the user is: a point they chose (kept in this browser) or the device fix (memory only). */
export class LocationState {
	point = $state<LatLon | null>(null);
	source = $state<LocationSource | null>(null);
	/** metres, only for device fixes that report one */
	accuracy = $state<number | null>(null);

	#storage: Storage | null | undefined;

	constructor(storage?: Storage | null) {
		this.#storage = storage;
	}

	/** Adopts a saved manual location; returns whether there was one. */
	restore(): boolean {
		const p = loadManualLocation(this.#storage);
		if (!p) return false;
		this.point = p;
		this.source = 'manual';
		this.accuracy = null;
		return true;
	}

	setManual(p: LatLon) {
		this.point = p;
		this.source = 'manual';
		this.accuracy = null;
		saveManualLocation(p, this.#storage);
	}

	/** A late device fix never overrides a manual choice. */
	setDevice(p: LatLon, accuracy: number | null): boolean {
		if (this.source === 'manual') return false;
		this.point = p;
		this.source = 'device';
		this.accuracy = accuracy;
		return true;
	}

	/** Drops the manual choice and the current fix; the caller re-runs geolocation to reset. */
	forget() {
		clearManualLocation(this.#storage);
		this.point = null;
		this.source = null;
		this.accuracy = null;
	}
}
