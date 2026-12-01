import { describe, expect, it } from 'vitest';
import { isBlankTap } from './blanktap';

describe('isBlankTap', () => {
	const base = { picking: false, onCanvas: true, onFeature: false };

	it('accepts a click on empty canvas', () => {
		expect(isBlankTap(base)).toBe(true);
	});
	it('ignores clicks on a pin or cluster', () => {
		expect(isBlankTap({ ...base, onFeature: true })).toBe(false);
	});
	it('ignores clicks on markers and overlays', () => {
		expect(isBlankTap({ ...base, onCanvas: false })).toBe(false);
	});
	it('leaves the click to location picking', () => {
		expect(isBlankTap({ ...base, picking: true })).toBe(false);
	});
});
