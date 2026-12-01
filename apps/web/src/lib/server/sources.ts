import { buildSourceList } from '$lib/logic/sources';

// Bundled at build time from the repo's source configs, so the credits cannot drift from what is enabled.
const files = import.meta.glob('../../../../../packages/sources/**/*.yaml', {
	query: '?raw',
	import: 'default',
	eager: true
}) as Record<string, string>;

export const sourceList = buildSourceList(files);
