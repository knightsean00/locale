export type Snap = 'peek' | 'half' | 'full';

export const SNAP_ORDER: Snap[] = ['peek', 'half', 'full'];

/** Snap whose height is closest to h. */
export function nearestSnap(h: number, heights: Record<Snap, number>): Snap {
	return SNAP_ORDER.reduce((best, s) => (Math.abs(heights[s] - h) < Math.abs(heights[best] - h) ? s : best));
}

/** Tap fallback: peek -> half -> full -> peek. */
export const nextSnap = (s: Snap): Snap => SNAP_ORDER[(SNAP_ORDER.indexOf(s) + 1) % SNAP_ORDER.length];
