<script lang="ts">
	type Name =
		| 'search' | 'locate' | 'sun' | 'moon' | 'close' | 'chevron-down' | 'chevron-left' | 'chevron-right'
		| 'target' | 'clock' | 'sort' | 'refresh' | 'walk' | 'external' | 'minus' | 'check';
	let { name, size = 16 }: { name: Name; size?: number } = $props();

	const paths: Record<Name, string> = {
		search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
		locate: '<path d="M3 11 21 3l-8 18-2-8-8-2z"/>',
		sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
		moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
		close: '<path d="M18 6 6 18M6 6l12 12"/>',
		'chevron-down': '<path d="m6 9 6 6 6-6"/>',
		'chevron-left': '<path d="m15 18-6-6 6-6"/>',
		'chevron-right': '<path d="m9 18 6-6-6-6"/>',
		target: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/>',
		clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
		sort: '<path d="M7 4v16M3 16l4 4 4-4M17 20V4M13 8l4-4 4 4"/>',
		refresh: '<path d="M21 12a9 9 0 1 1-3-6.7M21 4v5h-5"/>',
		walk: '<circle cx="13" cy="4" r="2"/><path d="m9 20 2-6 3 3v4M7 12l3-3 3 1 2 3"/>',
		external: '<path d="M7 17 17 7M8 7h9v9"/>',
		minus: '<path d="M5 12h14"/>',
		check: '<path d="m5 12 5 5 9-10"/>'
	};
</script>

<svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
	{@html paths[name]}
</svg>
