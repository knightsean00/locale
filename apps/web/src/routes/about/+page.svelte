<script lang="ts">
	import { resolve } from '$app/paths';
	import { PORTFOLIO } from '$lib/portfolio';
	import PageShell from '$lib/components/PageShell.svelte';

	let { data } = $props();
	const { credits, independent } = $derived(data.sources);
</script>

<PageShell title="About Locale" docTitle="About Locale: a non-profit event map">
	{#if PORTFOLIO}
		<p class="demo"><strong>Portfolio demo.</strong> Locale was a non-profit, ad-free event map built as a proof of concept and playtested in London, New York, Chicago and Seattle. This demo shows a snapshot of real London events, re-dated so they always look current. The text below describes the original service. Source code: <a href="https://github.com/knightsean00/locale" target="_blank" rel="noopener noreferrer">github.com/knightsean00/locale</a>.</p>
	{/if}

	<h2>What Locale is</h2>
	<p>Locale is a non-profit, ad-free map of what's on in your city, starting with London. It gathers events from open data, public listings and organisers' own websites, and puts them on one map with a list and filters.</p>
	<p>Every event links back to the organiser or ticket page it came from. We do not sell tickets.</p>

	<h2>How it works</h2>
	<ul>
		<li>Sources are checked regularly, so listings stay current.</li>
		<li>When the same event appears in more than one source, it is shown once.</li>
		<li>We respect robots.txt and each site's terms.</li>
		<li>Small venues and businesses that only publish on their own websites are found and included too.</li>
	</ul>

	<h2>Privacy</h2>
	<ul>
		<li>There are no accounts, no ads and no tracking.</li>
		<li>Your location is used to sort events by distance and to filter them. It is sent only as part of the request for events and is not logged or stored on our servers. If you set a spot by hand, it is kept in your browser only, and you can forget it from the location menu.</li>
		<li>Place search sends what you type to Photon, a geocoder run by Komoot, through our server. We do not log what you search for, and your own location is not part of that request.</li>
		<li>Your browser loads map tiles directly from OpenFreeMap, so they see your IP address and the area you view, as with any web map.</li>
		<li>The only cookie remembers whether you chose light or dark mode. Your last-used maps app for directions is kept in your browser, not on our servers.</li>
	</ul>

	<h2>Sources and credits</h2>
	<p>Events come from these sources, and every listing links back to its own page.</p>
	<ul>
		{#each credits as c (c.name)}
			<li><strong>{c.name}.</strong>{#if c.text} {c.text}{/if}</li>
		{/each}
		{#if independent > 0}
			<li><strong>{independent} independent venues and organisers</strong>, each linked from their events.</li>
		{/if}
	</ul>
	<p>Map and place data:</p>
	<ul>
		<li>Map data &copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap contributors</a>, available under the <a href="https://opendatacommons.org/licenses/odbl/" target="_blank" rel="noopener noreferrer">Open Database Licence</a>.</li>
		<li>Map tiles by <a href="https://openfreemap.org" target="_blank" rel="noopener noreferrer">OpenFreeMap</a>, using <a href="https://www.openmaptiles.org/" target="_blank" rel="noopener noreferrer">&copy; OpenMapTiles</a>.</li>
		<li>Place search by <a href="https://photon.komoot.io" target="_blank" rel="noopener noreferrer">Photon</a> by Komoot, using OpenStreetMap data.</li>
		<li>Some venue locations were found with <a href="https://nominatim.org" target="_blank" rel="noopener noreferrer">Nominatim</a>, using OpenStreetMap data.</li>
		<li>Sport and activity sessions use <a href="https://openactive.io" target="_blank" rel="noopener noreferrer">OpenActive</a> open data, licensed under <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>, from the publisher named above.</li>
	</ul>

	{#if !PORTFOLIO}
		<h2>Contact</h2>
		<p>You can <a href={resolve('/feedback')}>send feedback</a> from the map. A <a href={resolve('/for-organisers')}>form for organisers</a> is coming soon.</p>
	{/if}
</PageShell>

<style>
	.demo {
		padding: 12px 14px;
		border-radius: 12px;
		background: var(--accent-soft);
		color: var(--accent-text);
	}
</style>
