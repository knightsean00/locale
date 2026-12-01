export interface CardPlaceInput {
	/** pin position in map container pixels */
	pin: { x: number; y: number };
	box: { w: number; h: number };
	/** current rendered card height, used only to choose above or below */
	cardH: number;
	/** space the card must stay clear of: list panel (left), search card (top) */
	insets: { left: number; top: number; right: number; bottom: number };
	maxWidth: number;
	gap: number;
	/** never shrink the card below this height when forced to scroll */
	minHeight?: number;
}

export interface CardPlacement {
	left: number;
	width: number;
	side: 'above' | 'below';
	/** distance from the container top (below) or bottom (above) */
	anchor: number;
	maxHeight: number;
}

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

/** Keeps the card fully inside the free part of the map, flipping above or below the pin. */
export function placeCard(i: CardPlaceInput): CardPlacement {
	const { pin, box, insets, gap } = i;
	const minH = i.minHeight ?? 220;
	const width = Math.max(Math.min(i.maxWidth, box.w - insets.left - insets.right), Math.min(240, box.w));
	const left = clamp(pin.x - width / 2, insets.left, box.w - insets.right - width);

	const above = pin.y - gap - insets.top;
	const below = box.h - insets.bottom - (pin.y + gap);
	const side = i.cardH <= above ? 'above' : i.cardH <= below ? 'below' : above >= below ? 'above' : 'below';

	if (side === 'above') {
		const anchor = clamp(box.h - pin.y + gap, insets.bottom, box.h - insets.top - minH);
		return { left, width, side, anchor, maxHeight: box.h - insets.top - anchor };
	}
	const anchor = clamp(pin.y + gap, insets.top, box.h - insets.bottom - minH);
	return { left, width, side, anchor, maxHeight: box.h - insets.bottom - anchor };
}

export function placementStyle(p: CardPlacement): string {
	const edge = p.side === 'above' ? 'bottom' : 'top';
	return `left:${Math.round(p.left)}px;width:${Math.round(p.width)}px;${edge}:${Math.round(p.anchor)}px;max-height:${Math.floor(p.maxHeight)}px`;
}
