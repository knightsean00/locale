import { describe, expect, it } from 'vitest';
import { buildSourceList, cleanAttribution } from './sources';

const file = (name: string, enabled: boolean, attr: string) =>
	`display_name: ${name}\nenabled: ${enabled}\nattribution_required: ${attr}\n`;

describe('cleanAttribution', () => {
	it('drops code references and folds whitespace', () => {
		expect(cleanAttribution('Event details by Dice.\n  Links back (EventCandidate.ticket_url).')).toBe('Event details by Dice. Links back.');
		expect(cleanAttribution('Data (see EventCandidate.ticket_url) here')).toBe('Data here');
	});
	it('returns null for missing or empty text', () => {
		expect(cleanAttribution(null)).toBeNull();
		expect(cleanAttribution('   ')).toBeNull();
	});
});

describe('buildSourceList', () => {
	const list = buildSourceList({
		'/p/sources/zeta.yaml': file('Zeta', true, '>\n  Zeta text.'),
		'/p/sources/alpha.yaml': file('Alpha', true, 'null'),
		'/p/sources/off.yaml': file('Off', false, 'x'),
		'/p/sources/discovered/site-a.yaml': file('Site A', true, 'Links to A.'),
		'/p/sources/discovered/site-b.yaml': file('Site B', true, 'Links to B.'),
		'/p/sources/discovered/site-c.yaml': file('Site C', false, 'Links to C.')
	});

	it('lists enabled sources by name', () => {
		expect(list.credits).toEqual([
			{ name: 'Alpha', text: null },
			{ name: 'Zeta', text: 'Zeta text.' }
		]);
	});
	it('counts enabled discovered sites without listing them', () => {
		expect(list.independent).toBe(2);
	});
});
