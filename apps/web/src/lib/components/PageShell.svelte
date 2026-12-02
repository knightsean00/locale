<script lang="ts">
	import type { Snippet } from 'svelte';
	import { resolve } from '$app/paths';
	import Icon from './Icon.svelte';
	import ThemeToggle from './ThemeToggle.svelte';

	let { title, docTitle = `${title} | Locale`, children }: { title: string; docTitle?: string; children: Snippet } = $props();
</script>

<svelte:head>
	<title>{docTitle}</title>
</svelte:head>

<div class="scroll">
	<header class="bar">
		<a class="back" href={resolve('/')}><Icon name="chevron-left" size={18} />Back to map</a>
		<a class="brand" href={resolve('/')} aria-label="Locale home">
			<svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 22s7-6.2 7-12a7 7 0 1 0-14 0c0 5.8 7 12 7 12z" fill="#9C86D6" /><circle cx="12" cy="10" r="2.6" fill="var(--bg)" /></svg>
			<span>locale</span>
		</a>
		<ThemeToggle size={44} />
	</header>
	<main>
		<h1>{title}</h1>
		{@render children()}
	</main>
</div>

<style>
	.scroll {
		position: fixed;
		inset: 0;
		overflow-y: auto;
		overflow-x: hidden;
		padding: env(safe-area-inset-top) 16px calc(40px + env(safe-area-inset-bottom));
	}
	.bar {
		max-width: 680px;
		margin: 0 auto;
		height: 68px;
		display: flex;
		align-items: center;
		gap: 12px;
	}
	.back {
		display: inline-flex;
		align-items: center;
		gap: 2px;
		min-height: 44px;
		margin-left: -6px;
		padding: 0 8px 0 4px;
		border-radius: 999px;
		font-size: 14px;
		font-weight: 700;
		color: var(--accent-text);
	}
	.brand {
		display: flex;
		align-items: center;
		gap: 6px;
		margin-right: auto;
		min-height: 44px;
		padding-left: 8px;
	}
	.brand span {
		font-size: 18px;
		font-weight: 800;
		letter-spacing: -0.04em;
	}
	main {
		max-width: 680px;
		margin: 0 auto;
		padding-top: 12px;
		font-size: 16px;
		line-height: 1.65;
		overflow-wrap: anywhere;
	}
	h1 {
		margin: 0 0 20px;
		font-size: 32px;
		line-height: 1.15;
		font-weight: 800;
		letter-spacing: -0.03em;
	}
	main :global(h2) {
		margin: 36px 0 8px;
		font-size: 20px;
		font-weight: 800;
		letter-spacing: -0.02em;
	}
	main :global(p),
	main :global(ul) {
		margin: 0 0 14px;
	}
	main :global(ul) {
		padding-left: 20px;
	}
	main :global(li) {
		margin-bottom: 8px;
	}
	main :global(a:not(.btn-ghost, .btn-primary)) {
		color: var(--accent-text);
		text-decoration: underline;
		text-underline-offset: 2px;
	}
	main :global(.muted) {
		color: var(--muted);
	}
</style>
