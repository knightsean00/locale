import { describe, expect, it } from 'vitest';
import { nearestSnap, nextSnap } from './sheet';

const heights = { peek: 132, half: 400, full: 650 };

describe('sheet snapping', () => {
	it('picks the closest height', () => {
		expect(nearestSnap(150, heights)).toBe('peek');
		expect(nearestSnap(380, heights)).toBe('half');
		expect(nearestSnap(640, heights)).toBe('full');
	});
	it('cycles on tap', () => {
		expect(['peek', 'half', 'full'].map((s) => nextSnap(s as 'peek'))).toEqual(['half', 'full', 'peek']);
	});
});
