<script lang="ts">
	import Icon from './Icon.svelte';
	import { useTheme } from '$lib/state/theme.svelte';

	let { size = 48 }: { size?: number } = $props();
	const theme = useTheme();
	const label = $derived(theme.value === 'dark' ? 'Switch to light mode' : 'Switch to dark mode');
</script>

<button type="button" class="toggle floating" style="--s: {size}px" aria-label={label} title={label} onclick={() => theme.toggle()}>
	<Icon name={theme.value === 'dark' ? 'sun' : 'moon'} size={size > 44 ? 20 : 18} />
</button>

<style>
	.toggle {
		width: var(--s);
		height: var(--s);
		flex-shrink: 0;
		display: flex;
		align-items: center;
		justify-content: center;
		border-radius: 999px;
		color: var(--text);
	}
</style>
