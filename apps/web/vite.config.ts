import { sveltekit } from '@sveltejs/kit/vite';
import { loadEnv } from 'vite';
import { defineConfig } from 'vitest/config';

export default defineConfig(({ mode }) => ({
	plugins: [sveltekit()],
	define: { __PORTFOLIO__: JSON.stringify(loadEnv(mode, '.', '').PORTFOLIO === '1') },
	server: {
		fs: { allow: ['.', '../../packages/sources'] },
		proxy: { '/api': 'http://localhost:8787' }
	},
	test: { include: ['src/**/*.test.ts'] }
}));
