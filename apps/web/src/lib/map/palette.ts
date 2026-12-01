import type { Theme } from '$lib/logic/theme';

export interface MapPalette {
	land: string;
	park: string;
	plaza: string;
	water: string;
	waterLabel: string;
	minor: string;
	/** outline of minor roads and tunnels */
	casing: string;
	/** outline of major roads */
	major: string;
	roadCore: string;
	rail: string;
	label: string;
	place: string;
	surface: string;
	accent: string;
	accentText: string;
	you: string;
}

export const PALETTES: Record<Theme, MapPalette> = {
	light: {
		land: '#E8E3EF', park: '#D6E3D2', plaza: '#DDD7E7', water: '#BDCBE5', waterLabel: '#3F5283',
		minor: '#FFFFFF', casing: '#CFC8DC', major: '#B3A9C9', roadCore: '#FFFFFF', rail: '#B8B0C6', label: '#645D72', place: '#7C7589',
		surface: '#FFFFFF', accent: '#9C86D6', accentText: '#6A52B0', you: '#2F6FEB'
	},
	dark: {
		land: '#18151D', park: '#1B241C', plaza: '#211D27', water: '#2B2447', waterLabel: '#8F80C7',
		minor: '#332E3D', casing: '#25212C', major: '#25212C', roadCore: '#3D3748', rail: '#3A3543', label: '#7D7688', place: '#5F5969',
		surface: '#1B1820', accent: '#9C86D6', accentText: '#B4A3E2', you: '#5B8DEF'
	}
};

export const STYLE_URLS: Record<Theme, string> = {
	light: 'https://tiles.openfreemap.org/styles/positron',
	dark: 'https://tiles.openfreemap.org/styles/dark'
};
