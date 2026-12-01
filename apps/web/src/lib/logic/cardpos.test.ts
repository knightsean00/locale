import { describe, expect, it } from 'vitest';
import { placeCard, placementStyle } from './cardpos';

const base = { box: { w: 1440, h: 900 }, insets: { left: 440, top: 140, right: 84, bottom: 16 }, maxWidth: 460, gap: 28, cardH: 480 };

describe('placeCard', () => {
	it('centres over the pin and sits above it when there is room', () => {
		const p = placeCard({ ...base, pin: { x: 900, y: 700 } });
		expect(p).toMatchObject({ side: 'above', left: 670, width: 460 });
		expect(p.anchor).toBe(900 - 700 + 28);
	});

	it('flips below when the card does not fit above', () => {
		const p = placeCard({ ...base, pin: { x: 900, y: 250 } });
		expect(p.side).toBe('below');
		expect(p.anchor).toBe(278);
	});

	it('clamps horizontally clear of the list panel and the right controls', () => {
		expect(placeCard({ ...base, pin: { x: 300, y: 700 } }).left).toBe(440);
		const r = placeCard({ ...base, pin: { x: 1430, y: 700 } });
		expect(r.left + r.width).toBe(1440 - 84);
	});

	it('narrows to the free width on small viewports', () => {
		const p = placeCard({ ...base, box: { w: 800, h: 900 }, pin: { x: 600, y: 700 } });
		expect(p.width).toBe(800 - 440 - 84);
		expect(p.left).toBe(440);
	});

	it('limits height to the space on the chosen side when too short for the card', () => {
		const p = placeCard({ ...base, box: { w: 1440, h: 600 }, cardH: 480, pin: { x: 900, y: 400 } });
		expect(p.side).toBe('above');
		expect(p.maxHeight).toBe(400 - 28 - 140);
	});

	it('keeps the card inside the box when the pin is off screen', () => {
		const p = placeCard({ ...base, pin: { x: 900, y: 2000 } });
		expect(p.side).toBe('above');
		expect(p.anchor).toBe(16);
		expect(p.maxHeight).toBe(900 - 140 - 16);
		const q = placeCard({ ...base, pin: { x: 900, y: -500 } });
		expect(q.side).toBe('below');
		expect(q.anchor + q.maxHeight).toBe(900 - 16);
	});
});

describe('placementStyle', () => {
	it('anchors to the bottom when above and to the top when below', () => {
		expect(placementStyle({ left: 10.4, width: 460, side: 'above', anchor: 50, maxHeight: 300.7 })).toBe('left:10px;width:460px;bottom:50px;max-height:300px');
		expect(placementStyle({ left: 10, width: 460, side: 'below', anchor: 50, maxHeight: 300 })).toContain('top:50px');
	});
});
