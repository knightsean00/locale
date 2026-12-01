export interface DockInput {
	/** map container height */
	mapH: number;
	/** height of the bottom sheet or event carousel, 0 when none */
	dockH: number;
	/** bottom edge of the search card */
	cardBottom: number;
}

export const DOCK_GAP = 12;

/** What the right-hand stack can show, richest first: the zoom group plus the info button / the zoom group / zoom and locate / zoom only. */
export const CONTROL_LEVELS = [
	{ level: 'full', h: 228 },
	{ level: 'group', h: 176 },
	{ level: 'locate', h: 132 },
	{ level: 'zoom', h: 88 }
] as const;

export type ControlsLevel = (typeof CONTROL_LEVELS)[number]['level'] | 'none';

/** Right-hand map controls sit just above the bottom surface; they shrink, then hide, before they would reach the search card. */
export function controlsDock(i: DockInput): { bottom: number; level: ControlsLevel; visible: boolean } {
	const bottom = i.dockH + DOCK_GAP;
	const room = i.mapH - bottom - (i.cardBottom + DOCK_GAP);
	const level = CONTROL_LEVELS.find((l) => room >= l.h)?.level ?? 'none';
	return { bottom, level, visible: level !== 'none' };
}
