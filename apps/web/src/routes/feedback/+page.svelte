<script lang="ts">
	import { env } from '$env/dynamic/public';
	import { page } from '$app/state';
	import { resolve } from '$app/paths';
	import { PORTFOLIO } from '$lib/portfolio';
	import PageShell from '$lib/components/PageShell.svelte';
	import { fetchEvent } from '$lib/api';
	import { eventLink, parseEventParam } from '$lib/logic/feedback';

	const formUrl = env.PUBLIC_FEEDBACK_URL || '';
	const eventId = $derived(parseEventParam(page.url.searchParams.get('event')));
	const link = $derived(eventId === null ? '' : eventLink(page.url.origin, eventId));

	let eventTitle = $state<string | null>(null);
	$effect(() => {
		eventTitle = null;
		if (PORTFOLIO || eventId === null) return;
		const ctl = new AbortController();
		fetchEvent(eventId, ctl.signal)
			.then((e) => (eventTitle = e.title))
			.catch(() => {});
		return () => ctl.abort();
	});
</script>

<PageShell title="Send feedback">
	{#if PORTFOLIO}
		<p>This is an archived portfolio demo. Locale is no longer being playtested and feedback is closed.</p>
		<p class="muted">Read <a href={resolve('/about')}>about Locale</a> or go <a href={resolve('/')}>back to the map</a>.</p>
	{:else if formUrl}
		<p>Locale is being playtested. Tell us about bugs, wrong details on an event or venue, and ideas for making it better.</p>
		{#if eventId !== null}
			<p>You are reporting a problem with <strong>{eventTitle ?? `event ${eventId}`}</strong>. Copy this link into the form so we can find it:</p>
			<p><a href={link}>{link}</a></p>
		{/if}
		<p><a class="btn-primary" href={formUrl} target="_blank" rel="noopener noreferrer">Open the feedback form</a></p>
		<p class="muted">Or go <a href={resolve('/')}>back to the map</a>.</p>
	{:else}
		{#if eventId !== null}
			<p>You are reporting a problem with <strong>{eventTitle ?? `event ${eventId}`}</strong>. Its link is <a href={link}>{link}</a>.</p>
		{/if}
		<p>The feedback form is coming soon. It will be for reporting bugs, wrong details on an event or venue, and ideas for making Locale better.</p>
		<p class="muted">Until then, read <a href={resolve('/about')}>about Locale</a> or go <a href={resolve('/')}>back to the map</a>.</p>
	{/if}
</PageShell>
