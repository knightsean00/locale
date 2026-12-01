import type { Handle } from '@sveltejs/kit';
import { THEME_COOKIE, parseTheme } from '$lib/logic/theme';

export const handle: Handle = async ({ event, resolve }) => {
	const theme = parseTheme(event.cookies.get(THEME_COOKIE));
	event.locals.theme = theme;
	return resolve(event, {
		transformPageChunk: ({ html }) => html.replace('%locale.theme%', theme ? `data-theme="${theme}"` : '')
	});
};
