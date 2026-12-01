<script lang="ts">
	import { onMount } from 'svelte';
	import Icon from './Icon.svelte';
	import { MAP_APPS, directionsHref, isApplePlatform, loadLastApp, orderedApps, saveLastApp, type MapApp } from '$lib/logic/directions';

	let { lat, lon, tabindex }: { lat: number; lon: number; tabindex?: number } = $props();

	let apple = $state(false);
	let last = $state<string | null>(null);
	let open = $state(false);
	let root: HTMLElement;

	onMount(() => {
		apple = isApplePlatform(navigator.platform ?? '', navigator.userAgent);
		last = loadLastApp();
	});

	const order = $derived(orderedApps(apple, last));
	const app = (k: MapApp) => MAP_APPS.find((a) => a.key === k)!;

	function choose(k: MapApp) {
		last = k;
		saveLastApp(k);
		open = false;
	}

	function onWindowClick(e: MouseEvent) {
		if (open && !root.contains(e.target as Node)) open = false;
	}
</script>

<svelte:window onclick={onWindowClick} onkeydown={(e) => e.key === 'Escape' && (open = false)} />

<div class="split" bind:this={root}>
	<a class="btn-ghost main" href={directionsHref(order[0], lat, lon)} target="_blank" rel="noopener noreferrer" {tabindex} aria-label={`Directions in ${app(order[0]).label}`} onclick={() => choose(order[0])}>
		Directions <span class="via">{app(order[0]).short}</span>
	</a>
	<button type="button" class="btn-ghost more" aria-label="Choose a maps app" aria-haspopup="menu" aria-expanded={open} {tabindex} onclick={() => (open = !open)}>
		<Icon name="chevron-down" size={14} />
	</button>
	{#if open}
		<div class="menu floating" role="menu" aria-label="Directions">
			{#each order as k (k)}
				<a role="menuitem" href={directionsHref(k, lat, lon)} target="_blank" rel="noopener noreferrer" onclick={() => choose(k)}>{app(k).label}</a>
			{/each}
		</div>
	{/if}
</div>

<style>
	.split {
		position: relative;
		display: flex;
		flex-shrink: 0;
	}
	.main {
		height: 40px;
		gap: 6px;
		padding: 0 12px 0 14px;
		border-radius: 999px 0 0 999px;
		border-right: 0;
		font-size: 13px;
		white-space: nowrap;
	}
	.via {
		font-size: 11px;
		font-weight: 600;
		color: var(--muted);
	}
	.split .more {
		width: 34px;
		height: 40px;
		padding: 0;
		border-radius: 0 999px 999px 0;
		cursor: pointer;
	}
	.menu {
		position: absolute;
		right: 0;
		bottom: calc(100% + 6px);
		z-index: 6;
		min-width: 190px;
		padding: 6px;
		border-radius: 14px;
		display: flex;
		flex-direction: column;
		gap: 2px;
		box-shadow: 0 16px 40px rgba(var(--shadow), 0.2);
	}
	.menu a {
		display: flex;
		align-items: center;
		height: 38px;
		padding: 0 12px;
		border-radius: 10px;
		font-size: 13px;
		font-weight: 500;
	}
	.menu a:hover {
		background: var(--field);
	}
</style>
