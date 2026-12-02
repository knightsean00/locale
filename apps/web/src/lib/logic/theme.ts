export type Theme = 'light' | 'dark';
export const THEME_COOKIE = 'locale-theme';
/** The static demo has no server to read a cookie, so the choice lives in localStorage. */
export const THEME_STORAGE_KEY = 'locale-theme';

export function parseTheme(v: string | null | undefined): Theme | null {
	return v === 'light' || v === 'dark' ? v : null;
}

export function themeCookie(theme: Theme): string {
	return `${THEME_COOKIE}=${theme}; Path=/; Max-Age=31536000; SameSite=Lax`;
}
