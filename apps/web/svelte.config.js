import adapterNode from '@sveltejs/adapter-node';
import adapterStatic from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

const portfolio = process.env.PORTFOLIO === '1';
// Hosting path is a deploy decision: BASE_PATH='' serves from the root (custom domain).
const base = (process.env.BASE_PATH ?? (portfolio ? '/locale' : '')).replace(/\/+$/, '');

/** @type {import('@sveltejs/kit').Config} */
export default {
	preprocess: vitePreprocess(),
	kit: {
		adapter: portfolio ? adapterStatic({ pages: 'build-portfolio', assets: 'build-portfolio', fallback: '404.html', precompress: false, strict: true }) : adapterNode(),
		paths: { base, relative: !portfolio },
		prerender: portfolio ? { entries: ['*', '/about', '/feedback', '/for-organisers'] } : undefined
	}
};
