import { getContext, setContext } from 'svelte';
import { PORTFOLIO } from '$lib/portfolio';
import { THEME_STORAGE_KEY, themeCookie, type Theme } from '$lib/logic/theme';

export class ThemeStore {
	value = $state<Theme>('light');

	constructor(initial: Theme | null) {
		if (initial) this.value = initial;
	}

	/** Adopt whatever the pre-paint script resolved (cookie or OS preference). */
	sync() {
		const t = document.documentElement.dataset.theme;
		if (t === 'light' || t === 'dark') this.value = t;
	}

	toggle() {
		this.value = this.value === 'dark' ? 'light' : 'dark';
		document.documentElement.dataset.theme = this.value;
		if (!PORTFOLIO) {
			document.cookie = themeCookie(this.value);
			return;
		}
		try {
			localStorage.setItem(THEME_STORAGE_KEY, this.value);
		} catch {
			/* storage blocked: the choice lasts until reload */
		}
	}
}

const KEY = Symbol('theme');
export const provideTheme = (t: ThemeStore) => setContext(KEY, t);
export const useTheme = () => getContext<ThemeStore>(KEY);
