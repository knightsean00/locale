<script lang="ts">
	import { resolve } from '$app/paths';
	import { PORTFOLIO } from '$lib/portfolio';
	import PageShell from '$lib/components/PageShell.svelte';
</script>

<PageShell title="For organisers">
	{#if PORTFOLIO}
		<p>This is an archived portfolio demo. The organiser form was never built and nothing here can be added or changed.</p>
		<p class="muted">Read <a href={resolve('/about')}>about Locale</a> or go <a href={resolve('/')}>back to the map</a>.</p>
	{:else}
		<p>The organiser form is coming soon. It will let you add your events, fix a listing, or ask us to remove your events.</p>
		<p class="muted">Until then, read <a href={resolve('/about')}>about Locale</a> or go <a href={resolve('/')}>back to the map</a>.</p>
	{/if}
</PageShell>
