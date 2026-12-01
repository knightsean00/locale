<script lang="ts">
	import Icon from './Icon.svelte';
	import { isPoorAccuracy, type LocationSource } from '$lib/logic/location';
	import { fmtAccuracy } from '$lib/logic/locale';

	let {
		source,
		accuracy,
		locale,
		onset,
		onreset,
		onforget
	}: {
		source: LocationSource | null;
		accuracy: number | null;
		locale: string;
		onset: () => void;
		onreset: () => void;
		onforget: () => void;
	} = $props();

	const status = $derived(
		source === 'manual'
			? 'Using the spot you set on the map.'
			: source === 'device'
				? accuracy
					? `Using your device location, accurate to about ${fmtAccuracy(accuracy, locale)}.`
					: 'Using your device location.'
				: 'No location yet. Distances are measured from the map centre.'
	);
	const poor = $derived(source === 'device' && isPoorAccuracy(accuracy));

	let root: HTMLDivElement;
	$effect(() => {
		root.querySelector<HTMLButtonElement>('button')?.focus();
	});
</script>

<div class="menu floating" role="group" aria-label="My location" bind:this={root}>
	<div class="status">{status}</div>
	{#if poor}
		<div class="warn" role="status">That is not very precise, so distances may be off. Set your location by hand for better results.</div>
	{/if}
	<button type="button" onclick={onset}><Icon name="target" size={15} />Set my location</button>
	<button type="button" onclick={onreset}><Icon name="locate" size={15} />Reset to device location</button>
	<button type="button" disabled={source === null} onclick={onforget}><Icon name="close" size={15} />Forget my location</button>
	<div class="fine">A location you set stays in this browser only.</div>
</div>

<style>
	.menu {
		position: absolute;
		z-index: 40;
		right: calc(84px + env(safe-area-inset-right));
		top: var(--below-t);
		width: 270px;
		max-width: calc(100vw - 108px - env(safe-area-inset-left) - env(safe-area-inset-right));
		max-height: calc(100% - var(--below-t) - 8px);
		overflow-y: auto;
		padding: 10px;
		border-radius: 16px;
		display: flex;
		flex-direction: column;
		gap: 4px;
		box-shadow: 0 16px 40px rgba(var(--shadow), 0.2);
	}
	.status {
		padding: 4px 8px 6px;
		font-size: 12px;
		line-height: 1.45;
		color: var(--muted);
	}
	.warn {
		margin: 0 4px 6px;
		padding: 8px 10px;
		border-radius: 10px;
		background: var(--accent-soft);
		color: var(--accent-text);
		font-size: 12px;
		font-weight: 600;
		line-height: 1.45;
	}
	button {
		display: flex;
		align-items: center;
		gap: 10px;
		height: 38px;
		padding: 0 10px;
		border: 0;
		border-radius: 10px;
		background: transparent;
		color: var(--text);
		text-align: left;
		font-size: 13px;
		font-weight: 600;
	}
	button:hover:not(:disabled) {
		background: var(--field);
	}
	button:disabled {
		opacity: 0.45;
	}
	.fine {
		padding: 6px 8px 2px;
		font-size: 11px;
		color: var(--faint);
	}
	@media (max-width: 768px) {
		.menu {
			right: calc(64px + env(safe-area-inset-right));
			top: auto;
			bottom: var(--dock-b, 144px);
			max-height: calc(100% - var(--dock-b, 144px) - var(--card-b, 130px) - 12px);
			overflow-y: auto;
		}
	}
</style>
