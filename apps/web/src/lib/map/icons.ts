/** 24x24 stroke glyphs (inner SVG markup), one per category slug plus the generic icon. */
export const ICON_PATHS: Record<string, string> = {
	music: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
	comedy: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
	theatre: '<path d="M4 4h16v8a8 8 0 0 1-16 0z"/><path d="M9 10h.01M15 10h.01M9 14.5c1 1.2 5 1.2 6 0"/>',
	film: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 5v14M17 5v14M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4"/>',
	exhibition: '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M3 17l5-5 4 4 3-3 6 6"/><circle cx="8.5" cy="8.5" r="1.5"/>',
	literature: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/>',
	talk: '<path d="M21 12a8 8 0 0 1-11.5 7.2L3 21l1.8-5.5A8 8 0 1 1 21 12z"/>',
	workshop: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
	networking: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><circle cx="17.5" cy="9" r="2.5"/><path d="M17 14.5a5 5 0 0 1 4.5 5.5"/>',
	volunteering: '<path d="M2 15h3.5l4 1.5 4.5.5a1.6 1.6 0 0 0 0-3.2H10.5M5.5 15v5.5M9.5 16.5l5.4-1.4a1.7 1.7 0 0 1 1.5.4l3.6 3.1"/><path d="M15.2 10.6s-3.2-1.9-3.2-4.2a1.9 1.9 0 0 1 3.2-1.3 1.9 1.9 0 0 1 3.2 1.3c0 2.3-3.2 4.2-3.2 4.2z"/>',
	community: '<path d="M12 20.5s-8-4.7-8-10.5a4.5 4.5 0 0 1 8-2.8 4.5 4.5 0 0 1 8 2.8c0 5.8-8 10.5-8 10.5z"/>',
	family: '<ellipse cx="12" cy="9" rx="6" ry="7"/><path d="M12 16l-1.5 2h3zM12 18c0 2 2 2 2 4"/>',
	'food-drink': '<path d="M7 3v7a2 2 0 0 0 4 0V3M9 3v18M17 21V3c-2.5 1.5-3.5 4.5-3.5 8H17"/>',
	market: '<path d="M4 9h16l-1.5-5h-13zM5 9v11h14V9M10 20v-6h4v6"/>',
	nightlife: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
	sport: '<path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0zM7 6H4v1a3 3 0 0 0 3 3M17 6h3v1a3 3 0 0 1-3 3"/>',
	other: '<path d="M12 3l2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1L3.2 9.5l6.1-.9z"/>'
};

export const iconSvg = (key: string, color: string, px: number): string =>
	`<svg xmlns="http://www.w3.org/2000/svg" width="${px}" height="${px}" viewBox="0 0 24 24" fill="none" stroke="${color}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[key] ?? ''}</svg>`;

/** Rasterise a glyph to ImageData (browser only). */
export async function renderIcon(key: string, color: string, px: number): Promise<ImageData> {
	const img = new Image(px, px);
	img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(iconSvg(key, color, px))}`;
	await img.decode();
	const canvas = document.createElement('canvas');
	canvas.width = canvas.height = px;
	const ctx = canvas.getContext('2d')!;
	ctx.drawImage(img, 0, 0, px, px);
	return ctx.getImageData(0, 0, px, px);
}
