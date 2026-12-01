import type { StyleSpecification } from 'maplibre-gl';
import type { MapPalette } from './palette';

type Layer = StyleSpecification['layers'][number] & { paint?: Record<string, unknown>; layout?: Record<string, unknown> };

const HIDE = /^(highway-shield|road_shield|airport|label_country|label_state|label_village|boundary|aeroway|landcover_ice|landcover_glacier)/;

function paintFor(id: string, type: string, p: MapPalette): Record<string, unknown> | null {
	if (type === 'background') return { 'background-color': p.land };
	if (type === 'fill') {
		if (/^water$/.test(id)) return { 'fill-color': p.water };
		if (/^(park|landcover_wood)/.test(id)) return { 'fill-color': p.park, 'fill-opacity': 1 };
		if (/^building/.test(id)) return { 'fill-color': p.plaza, 'fill-outline-color': p.plaza };
		return { 'fill-color': p.plaza };
	}
	if (type === 'line') {
		if (/^waterway/.test(id)) return { 'line-color': p.water };
		if (/^railway/.test(id)) return { 'line-color': p.rail };
		if (/^highway_(major|motorway)\w*_subtle/.test(id)) return { 'line-color': p.casing };
		if (/casing/.test(id)) return { 'line-color': /^(tunnel_)?highway_(major|motorway)|^tunnel_motorway/.test(id) ? p.major : p.casing };
		if (/^tunnel/.test(id)) return { 'line-color': p.casing };
		if (/^(highway_major|highway_motorway)/.test(id)) return { 'line-color': p.roadCore };
		return { 'line-color': p.minor };
	}
	if (type === 'symbol') {
		const colour = /^(water|waterway)/.test(id) ? p.waterLabel : /^label_/.test(id) ? p.place : p.label;
		return { 'text-color': colour, 'text-halo-color': p.land };
	}
	return null;
}

/** Recolour an OpenFreeMap style to the app palette and drop noisy layers. Pure; returns a copy. */
export function restyle(style: StyleSpecification, pal: MapPalette): StyleSpecification {
	const out = structuredClone(style);
	out.layers = out.layers.map((l: Layer) => {
		if (HIDE.test(l.id)) return { ...l, layout: { ...l.layout, visibility: 'none' } } as Layer;
		const paint = paintFor(l.id, l.type, pal);
		if (!paint) return l;
		const merged: Record<string, unknown> = { ...l.paint, ...paint };
		delete merged['fill-pattern'];
		return { ...l, paint: merged } as Layer;
	});
	return out;
}
