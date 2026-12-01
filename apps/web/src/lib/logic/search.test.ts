import { describe, expect, it } from 'vitest';
import { boxTextFor } from './search';

describe('boxTextFor', () => {
	it('leaves the box alone when it already matches, ignoring padding', () => {
		expect(boxTextFor('jazz', 'jazz')).toBeNull();
		expect(boxTextFor('jazz', ' jazz ')).toBeNull();
	});
	it('pulls in an external change such as clear-all or the URL', () => {
		expect(boxTextFor('', 'jazz')).toBe('');
		expect(boxTextFor('film', '')).toBe('film');
	});
});
