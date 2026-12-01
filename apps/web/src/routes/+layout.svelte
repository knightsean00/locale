<script lang="ts">
	import '../app.css';
	import { onMount } from 'svelte';
	import { ThemeStore, provideTheme } from '$lib/state/theme.svelte';

	let { data, children } = $props();
	// svelte-ignore state_referenced_locally
	const theme = new ThemeStore(data.theme);
	provideTheme(theme);
	onMount(() => theme.sync());
</script>

<svelte:head>
	<title>Locale: what's on near you</title>
</svelte:head>

{@render children()}
