import type { LatLon } from '$lib/types';
import { haversine } from './geo';

const SAME_VENUE_M = 25;

/** Whether selecting `next` should move the map, given the point the view was last framed on. */
export function shouldFly(framed: LatLon | null, next: LatLon): boolean {
	return !framed || haversine(framed, next) > SAME_VENUE_M;
}
