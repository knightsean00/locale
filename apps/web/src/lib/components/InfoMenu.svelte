<script lang="ts">
	import { tick } from 'svelte';
	import { resolve } from '$app/paths';
	import { PORTFOLIO } from '$lib/portfolio';
	import Icon from './Icon.svelte';

	const LINKS = [
		{ href: resolve('/about'), label: 'About Locale' },
		...(PORTFOLIO
			? []
			: [
					{ href: resolve('/feedback'), label: 'Send feedback' },
					{ href: resolve('/for-organisers'), label: 'For organisers' }
				])
	];

	let open = $state(false);
	let root: HTMLDivElement;
	let trigger: HTMLButtonElement;

	async function toggle() {
		open = !open;
		if (open) {
			await tick();
			root.querySelector<HTMLAnchorElement>('a')?.focus();
		}
	}

	function close(refocus: boolean) {
		open = false;
		if (refocus) trigger.focus();
	}

	function onKey(e: KeyboardEvent) {
		if (!open) return;
		if (e.key === 'Escape') {
			close(true);
		} else if (e.key === 'Tab' && !root.contains(document.activeElement)) close(false);
		else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			const items = [...root.querySelectorAll<HTMLAnchorElement>('a')];
			const i = items.indexOf(document.activeElement as HTMLAnchorElement);
			if (i < 0) return;
			e.preventDefault();
			items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
		}
	}

	function onFocusOut(e: FocusEvent) {
		if (open && e.relatedTarget && !root.contains(e.relatedTarget as Node)) close(false);
	}
</script>

<svelte:window
	onkeydown={onKey}
	onclick={(e) => open && !root.contains(e.target as Node) && close(false)}
/>

<div class="info" bind:this={root} onfocusout={onFocusOut}>
	<button type="button" class="btn floating" bind:this={trigger} aria-label="About Locale and help" aria-haspopup="true" aria-expanded={open} onclick={toggle}>
		<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/><path d="M12 11v6"/><circle cx="12" cy="7.5" r="0.6" fill="currentColor"/></svg>
	</button>
	{#if open}
		<nav class="pop floating" aria-label="About Locale">
			{#each LINKS as l (l.href)}
				<a href={l.href}>{l.label}<Icon name="chevron-right" size={14} /></a>
			{/each}
		</nav>
	{/if}
</div>

<style>
	.info {
		position: absolute;
		z-index: 31;
		right: calc(26px + env(safe-area-inset-right));
		top: calc(var(--below-t) + 188px);
	}
	.btn {
		width: 44px;
		height: 44px;
		display: flex;
		align-items: center;
		justify-content: center;
		padding: 0;
		border-radius: 999px;
		color: var(--text);
	}
	.pop {
		position: absolute;
		z-index: 41;
		top: 0;
		right: 56px;
		width: 210px;
		padding: 6px;
		border-radius: 16px;
		display: flex;
		flex-direction: column;
		box-shadow: 0 16px 40px rgba(var(--shadow), 0.2);
	}
	.pop a {
		display: flex;
		align-items: center;
		justify-content: space-between;
		min-height: 44px;
		padding: 0 12px;
		border-radius: 10px;
		font-size: 14px;
		font-weight: 600;
	}
	.pop a:hover {
		background: var(--accent-soft);
		color: var(--accent-text);
	}

	@media (max-width: 768px) {
		.info {
			right: calc(12px + env(safe-area-inset-right));
			top: auto;
			bottom: calc(var(--dock-b, 144px) + 184px);
		}
		/* open sideways, below the button: above it the menu would sit under the search card */
		.pop {
			right: 56px;
		}
	}
	@media (min-width: 769px) and (max-height: 500px) {
		.pop {
			top: auto;
			bottom: 0;
		}
	}
</style>
