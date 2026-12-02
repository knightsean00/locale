<script lang="ts">
	import Icon from './Icon.svelte';
	import DirectionsButton from './DirectionsButton.svelte';
	import { feedbackHref } from '$lib/logic/feedback';
	import { PORTFOLIO } from '$lib/portfolio';
	import { fetchEvent } from '$lib/api';
	import { useApp } from '$lib/state/app.svelte';
	import type { EventItem } from '$lib/types';
	import { walkMinutes } from '$lib/logic/filters';
	import { fmtDistance } from '$lib/logic/locale';
	import { descriptionOrFallback, priceLabel, seriesLabel, startBadge, sourceInfo, whenLabel } from '$lib/logic/format';

	let {
		event,
		now,
		position = 0,
		total = 1,
		onclose,
		onstep
	}: {
		event: EventItem;
		now: Date;
		position?: number;
		total?: number;
		onclose: () => void;
		onstep: (delta: number) => void;
	} = $props();
	const app = useApp();

	let more = $state(false);
	let overflows = $state(false);
	let full = $state<string | null>(null);
	let loadingFull = $state(false);
	let para = $state<HTMLParagraphElement>();

	const src = $derived(sourceInfo(event));
	const desc = $derived(descriptionOrFallback(full ?? event.description, src.name));
	const soon = $derived(event.status !== 'scheduled' ? null : startBadge(event.next, now, app.locale));
	const series = $derived(event.is_series ? seriesLabel(event.upcoming_times, app.locale) : '');
	const free = $derived(event.price.state === 'free');
	const cancelled = $derived(event.status === 'cancelled');

	// the list endpoint truncates descriptions; the detail endpoint has the full text
	const truncated = $derived(full === null && !!event.description && /[\u2026]$|\.\.\.$/.test(event.description.trim()));

	$effect(() => {
		event.id;
		more = false;
		full = null;
	});

	async function toggleMore() {
		if (!more && truncated && !loadingFull) {
			loadingFull = true;
			const id = event.id;
			try {
				const d = await fetchEvent(id);
				if (id === event.id && d.description) full = d.description;
			} catch {
				/* keep the truncated text */
			} finally {
				loadingFull = false;
			}
		}
		more = !more;
	}
	$effect(() => {
		event.description;
		if (para && !more) overflows = para.scrollHeight > para.clientHeight + 1;
	});
</script>

<article class="card floating" aria-label={event.title}>
	<div class="head">
		<div class="titles">
			<div class="meta">
				<span class="when">{whenLabel(event, now, app.locale)}</span>
				{#if cancelled}<span class="badge cancelled">Cancelled</span>{:else if event.status === 'postponed'}<span class="badge postponed">Postponed</span>{/if}
				{#if soon}<span class="badge soon">{soon}</span>{/if}
			</div>
			<h2 class:struck={cancelled}>{event.title}</h2>
			{#if event.venue}<div class="venue">{event.venue.name}</div>{/if}
		</div>
		<button type="button" class="close" aria-label="Close" onclick={onclose}><Icon name="close" size={14} /></button>
	</div>

	{#if series}<div class="series">{series}</div>{/if}

	<div class="stats">
		<div><span class="k">Price</span><span class="v" class:free>{event.price.state === 'unknown' ? 'Not listed' : priceLabel(event.price, app.locale)}</span></div>
		<div><span class="k">Walk</span><span class="v">{event.distance_m === null ? 'n/a' : `${walkMinutes(event.distance_m)} min`}</span></div>
		<div><span class="k">Distance</span><span class="v">{event.distance_m === null ? 'n/a' : fmtDistance(event.distance_m, app.locale)}</span></div>
	</div>

	{#if desc.text}
		<div class="desc">
			<p bind:this={para} class:clamp={!more}>{desc.text}</p>
			{#if overflows || more || truncated}
				<button type="button" class="more" aria-expanded={more} onclick={toggleMore} disabled={loadingFull}>{loadingFull ? 'Loading' : more ? 'Show less' : 'Read more'}</button>
			{/if}
		</div>
	{:else}
		<p class="nodesc">{desc.fallback}</p>
	{/if}

	<div class="actions">
		{#if src.href}
			<a class="btn-primary grow" href={src.href} target="_blank" rel="noopener noreferrer">{src.cta} <Icon name="external" size={14} /></a>
		{/if}
		<DirectionsButton lat={event.next.lat} lon={event.next.lon} />
	</div>
	{#if src.listedOn}<div class="listed">{src.listedOn}</div>{/if}

	{#if !PORTFOLIO}
		<a class="report" href={feedbackHref(event.id)}>Report a problem with this event</a>
	{/if}

	{#if total > 1}
		<div class="nav">
			<button type="button" class="round-btn" aria-label="Previous event" onclick={() => onstep(-1)}><Icon name="chevron-left" /></button>
			<div class="dots" aria-hidden="true">
				{#if total <= 9}{#each { length: total } as _, i}<span class:on={i === position}></span>{/each}{/if}
				<span class="pos">{position + 1} of {total}</span>
			</div>
			<button type="button" class="round-btn" aria-label="Next event" onclick={() => onstep(1)}><Icon name="chevron-right" /></button>
		</div>
	{/if}
</article>

<style>
	.card {
		display: flex;
		flex-direction: column;
		gap: 10px;
		max-height: 100%;
		padding: 18px 20px;
		border-radius: 24px;
		box-shadow: 0 24px 60px rgba(var(--shadow), 0.24);
	}
	.head {
		display: flex;
		align-items: flex-start;
		gap: 12px;
	}
	.titles {
		flex: 1 1 auto;
		min-width: 0;
	}
	.meta {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 8px;
	}
	.when {
		font-size: 12px;
		font-weight: 700;
		color: var(--accent-text);
	}
	h2 {
		margin: 5px 0 0;
		font-size: 22px;
		font-weight: 800;
		line-height: 1.2;
		letter-spacing: -0.02em;
		overflow-wrap: anywhere;
	}
	h2.struck {
		text-decoration: line-through;
		text-decoration-color: var(--bad-text);
	}
	.venue {
		margin-top: 4px;
		font-size: 13px;
		color: var(--muted);
	}
	.close {
		width: 32px;
		height: 32px;
		flex-shrink: 0;
		display: flex;
		align-items: center;
		justify-content: center;
		border: 0;
		border-radius: 999px;
		background: var(--field);
		color: var(--muted);
	}
	.series {
		font-size: 12px;
		font-weight: 600;
		color: var(--accent-text);
	}
	.stats {
		display: grid;
		grid-template-columns: repeat(3, minmax(0, 1fr));
		gap: 8px;
	}
	.stats > div {
		padding: 10px;
		border-radius: 12px;
		background: var(--field);
	}
	.k {
		display: block;
		font-size: 11px;
		color: var(--muted);
	}
	.v {
		display: block;
		margin-top: 2px;
		font-size: 14px;
		font-weight: 700;
	}
	.v.free {
		color: var(--ok-text);
	}
	.desc {
		display: flex;
		flex-direction: column;
		gap: 4px;
		min-height: 0;
		overflow-y: auto;
	}
	.desc p {
		margin: 0;
		font-size: 14px;
		line-height: 1.6;
		overflow-wrap: anywhere;
	}
	.desc p.clamp {
		display: -webkit-box;
		-webkit-line-clamp: 4;
		line-clamp: 4;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
	.more {
		align-self: flex-start;
		padding: 4px 0;
		border: 0;
		background: transparent;
		color: var(--accent-text);
		font-size: 13px;
		font-weight: 700;
	}
	.nodesc {
		margin: 0;
		font-size: 13px;
		line-height: 1.5;
		color: var(--muted);
	}
	.actions {
		display: flex;
		flex-wrap: nowrap;
		gap: 8px;
	}
	.grow {
		flex: 1 1 0;
		min-width: 0;
		height: 40px;
		padding: 0 14px;
		font-size: 13px;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.head,
	.series,
	.stats,
	.actions,
	.listed,
	.nav,
	.nodesc {
		flex-shrink: 0;
	}
	.report {
		align-self: flex-start;
		flex-shrink: 0;
		font-size: 11px;
		color: var(--faint);
		text-decoration: underline;
	}
	.report:hover {
		color: var(--muted);
	}
	.listed {
		font-size: 11px;
		color: var(--faint);
	}
	.nav {
		display: flex;
		align-items: center;
		justify-content: space-between;
		padding-top: 10px;
		border-top: 1px solid var(--border);
	}
	.nav .round-btn {
		width: 36px;
		height: 36px;
	}
	.dots {
		display: flex;
		align-items: center;
		gap: 6px;
	}
	.dots span:not(.pos) {
		width: 6px;
		height: 6px;
		border-radius: 999px;
		background: var(--ctl-border);
	}
	.dots span.on {
		width: 18px;
		background: var(--accent);
	}
	.pos {
		margin-left: 6px;
		font-size: 12px;
		font-weight: 600;
		color: var(--muted);
	}
	@media (max-height: 500px) {
		.card {
			gap: 8px;
			padding: 14px 16px;
			overflow-y: auto;
		}
		h2 {
			font-size: 18px;
		}
		/* keep the main actions reachable while the rest of the card scrolls */
		.actions {
			position: sticky;
			bottom: -14px;
			z-index: 1;
			padding: 6px 0 8px;
			background: var(--surface);
			flex-wrap: wrap;
		}
		.grow {
			flex: 1 1 auto;
		}
	}
</style>
