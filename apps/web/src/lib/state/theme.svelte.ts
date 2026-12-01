import { getContext, setContext } from 'svelte';
import { themeCookie, type Theme } from '$lib/logic/theme';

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
		document.cookie = themeCookie(this.value);
	}
}

const KEY = Symbol('theme');
export const provideTheme = (t: ThemeStore) => setContext(KEY, t);
export const useTheme = () => getContext<ThemeStore>(KEY);
