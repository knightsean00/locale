export interface MapTap {
	/** the next click chooses the user's location */
	picking: boolean;
	/** the click landed on the map canvas, not a marker or overlay */
	onCanvas: boolean;
	/** a pin or cluster is drawn under the click */
	onFeature: boolean;
}

/** A click on empty map, which deselects the current event. */
export const isBlankTap = (t: MapTap): boolean => !t.picking && t.onCanvas && !t.onFeature;
