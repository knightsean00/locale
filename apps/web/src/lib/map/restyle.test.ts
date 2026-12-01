import { describe, expect, it } from 'vitest';
import type { StyleSpecification } from 'maplibre-gl';
import { restyle } from './restyle';
import { PALETTES } from './palette';

const style = {
	version: 8,
	sources: {},
	layers: [
		{ id: 'background', type: 'background', paint: { 'background-color': '#fff' } },
		{ id: 'water', type: 'fill', source: 's', paint: { 'fill-color': '#00f' } },
		{ id: 'park', type: 'fill', source: 's', paint: { 'fill-color': '#0f0' } },
		{ id: 'highway_major_casing', type: 'line', source: 's', paint: { 'line-color': '#000', 'line-width': 3 } },
		{ id: 'highway_minor', type: 'line', source: 's', paint: { 'line-color': '#ddd' } },
		{ id: 'highway_major_inner', type: 'line', source: 's', paint: { 'line-color': '#fff' } },
		{ id: 'tunnel_motorway_casing', type: 'line', source: 's', paint: { 'line-color': '#ccc' } },
		{ id: 'label_country_1', type: 'symbol', source: 's', layout: { 'text-field': 'x' } }
	]
} as unknown as StyleSpecification;

/** WCAG relative luminance contrast ratio */
const contrast = (a: string, b: string) => {
	const lum = (h: string) => {
		const [r, g, bl] = [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
		return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
	};
	const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
};

describe('restyle', () => {
	const out = restyle(style, PALETTES.light);
	const by = (id: string) => out.layers.find((l) => l.id === id) as any;

	it('applies palette colours and keeps other paint', () => {
		expect(by('water').paint['fill-color']).toBe(PALETTES.light.water);
		expect(by('park').paint['fill-color']).toBe(PALETTES.light.park);
		expect(by('highway_major_casing').paint['line-width']).toBe(3);
	});
	it('draws roads in their own colours, not the land colour', () => {
		expect(by('highway_minor').paint['line-color']).toBe(PALETTES.light.minor);
		expect(by('highway_major_inner').paint['line-color']).toBe(PALETTES.light.roadCore);
		expect(by('highway_major_casing').paint['line-color']).toBe(PALETTES.light.major);
		expect(by('tunnel_motorway_casing').paint['line-color']).toBe(PALETTES.light.major);
	});
	it('hides noisy labels and does not mutate the input', () => {
		expect(by('label_country_1').layout.visibility).toBe('none');
		expect((style.layers[1] as any).paint['fill-color']).toBe('#00f');
	});
});

describe('palette contrast', () => {
	it.each(['light', 'dark'] as const)('%s roads stand out from land and major outlines from minor ones', (t) => {
		const p = PALETTES[t];
		expect(p.minor).not.toBe(p.land);
		expect(contrast(p.roadCore, p.land)).toBeGreaterThan(1.1);
		expect(contrast(p.major, p.land)).toBeGreaterThan(1.1);
	});
	it('light labels are readable on land', () => {
		expect(contrast(PALETTES.light.label, PALETTES.light.land)).toBeGreaterThan(4.5);
	});
});
