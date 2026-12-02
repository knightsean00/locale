<script lang="ts">
	import DirectionsButton from './DirectionsButton.svelte';
	import { tick } from 'svelte';
	import { useApp } from '$lib/state/app.svelte';
	import type { EventItem } from '$lib/types';
	import { walkMinutes } from '$lib/logic/filters';
	import { fmtDistance } from '$lib/logic/locale';
	import { feedbackHref } from '$lib/logic/feedback';
	import { PORTFOLIO } from '$lib/portfolio';
	import { whenParts, priceLabel, seriesLabel, startBadge, sourceInfo } from '$lib/logic/format';

	let {
		items,
		selId,
		title,
		now,
		height = $bindable(0),
		onselect,
		onclose
	}: {
		items: EventItem[];
		selId: number | null;
		title: string;
		now: Date;
		height?: number;
		onselect: (id: number) => void;
		onclose: () => void;
	} = $props();
	const app = useApp();

	let rail = $state<HTMLDivElement>();
	const idx = $derived(Math.max(0, items.findIndex((e) => e.id === selId)));

	const step = () => {
		const first = rail?.firstElementChild as HTMLElement | null;
		return first ? first.offsetWidth + 10 : 1;
	};

	function goTo(i: number, smooth = true) {
		rail?.scrollTo({ left: i * step(), behavior: smooth ? 'smooth' : 'instant' });
	}

	function onScroll() {
		if (!rail) return;
		const i = Math.max(0, Math.min(items.length - 1, Math.round(rail.scrollLeft / step())));
		if (items[i] && items[i].id !== selId) onselect(items[i].id);
	}

	// follow selection changes that did not come from swiping
	$effect(() => {
		const i = idx;
		items.length;
		tick().then(() => {
			if (rail && Math.abs(rail.scrollLeft - i * step()) > step() / 2) goTo(i, false);
		});
	});
</script>

<section class="sheet floating" bind:clientHeight={height} aria-label="Selected events">
	<div class="grab" aria-hidden="true"></div>
	<div class="top">
		<div class="heads">
			<div class="title">{title}</div>
			<div class="sub">{items.length > 1 ? `${items.length} events · swipe to browse` : '1 event'}</div>
		</div>
		<button type="button" class="listbtn" onclick={onclose}>List</button>
	</div>
	<div class="rail hide-scroll" bind:this={rail} onscroll={onScroll}>
		{#each items as e, i (e.id)}
			{@const on = i === idx}
			{@const src = sourceInfo(e)}
			{@const soon = e.status !== 'scheduled' ? null : startBadge(e.next, now, app.locale)}
			{@const when = whenParts(e.next, now, app.locale)}
			{@const series = e.is_series ? seriesLabel(e.upcoming_times, app.locale) : ''}
			<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
			<article class="slide" class:on aria-label={e.title} aria-current={on ? 'true' : undefined} onclick={() => !on && goTo(i)}>
				<div class="row">
					<div class="tile">
						<span class="d">{when.day}</span>
						{#if when.date}<span class="dt">{when.date}</span>{/if}
						{#if when.time}<span class="t">{when.time}</span>{/if}
					</div>
					<div class="txt">
						<div class="name" class:struck={e.status === 'cancelled'}>{e.title}</div>
						<div class="meta">
							{e.venue?.name ?? ''}{e.venue ? ' · ' : ''}<span class:free={e.price.state === 'free'}>{priceLabel(e.price, app.locale)}</span>{e.distance_m !== null ? ` · ${walkMinutes(e.distance_m)} min walk (${fmtDistance(e.distance_m, app.locale)})` : ''}
						</div>
						{#if series}<div class="series">{series}</div>{/if}
						{#if e.status === 'cancelled'}<span class="badge cancelled">Cancelled</span>{:else if e.status === 'postponed'}<span class="badge postponed">Postponed</span>{:else if soon}<span class="badge soon">{soon}</span>{/if}
					</div>
				</div>
				<div class="acts">
					{#if src.href}
						<a class="btn-primary grow" href={src.href} target="_blank" rel="noopener noreferrer" tabindex={on ? 0 : -1}>{src.cta}</a>
					{/if}
					<DirectionsButton lat={e.next.lat} lon={e.next.lon} tabindex={on ? 0 : -1} />
				</div>
				{#if !PORTFOLIO}
					<a class="report" href={feedbackHref(e.id)} tabindex={on ? 0 : -1}>Report a problem with this event</a>
				{/if}
			</article>
		{/each}
	</div>
	{#if items.length > 1 && items.length <= 12}
		<div class="dots" aria-hidden="true">
			{#each items as _, i}<span class:on={i === idx}></span>{/each}
		</div>
	{/if}
</section>

<style>
	.sheet {
		position: absolute;
		z-index: 20;
		left: 0;
		right: 0;
		bottom: 0;
		display: flex;
		flex-direction: column;
		gap: 12px;
		padding: 10px 0 calc(22px + env(safe-area-inset-bottom));
		border-radius: 24px 24px 0 0;
		border-bottom: 0;
		box-shadow: 0 -12px 40px rgba(var(--shadow), 0.16);
	}
	.grab {
		align-self: center;
		width: 40px;
		height: 5px;
		border-radius: 999px;
		background: var(--ctl-border);
	}
	.top {
		display: flex;
		align-items: center;
		gap: 10px;
		padding: 0 max(20px, env(safe-area-inset-right)) 0 max(20px, env(safe-area-inset-left));
	}
	.heads {
		flex: 1 1 auto;
		min-width: 0;
	}
	.title {
		font-size: 17px;
		font-weight: 800;
		letter-spacing: -0.02em;
		white-space: nowrap;
		overflow: hidden;
		text-overflow: ellipsis;
	}
	.sub {
		font-size: 12px;
		color: var(--muted);
	}
	.listbtn {
		height: 36px;
		padding: 0 14px;
		border: 1px solid var(--ctl-border);
		border-radius: 999px;
		background: var(--chip-bg);
		font-size: 13px;
		font-weight: 700;
	}
	.rail {
		display: flex;
		gap: 10px;
		overflow-x: auto;
		scroll-snap-type: x mandatory;
		padding: 4px calc((100% - min(310px, 82vw)) / 2);
	}
	.slide {
		flex: 0 0 min(310px, 82vw);
		min-width: 0;
		scroll-snap-align: center;
		padding: 16px;
		border-radius: 20px;
		display: flex;
		flex-direction: column;
		gap: 12px;
		background: var(--surface);
		border: 1px solid var(--border);
		transition: opacity 0.25s, transform 0.25s, filter 0.25s;
		opacity: 0.4;
		transform: scale(0.92);
		filter: grayscale(0.7);
	}
	.slide.on {
		opacity: 1;
		transform: none;
		filter: none;
		border-color: var(--accent);
		box-shadow: 0 10px 28px rgba(var(--shadow), 0.16);
	}
	.row {
		display: flex;
		gap: 12px;
		align-items: center;
	}
	.tile {
		min-width: 54px;
		height: 54px;
		padding: 0 6px;
		flex-shrink: 0;
		border-radius: 12px;
		background: var(--accent-text);
		color: var(--on-accent);
		display: flex;
		flex-direction: column;
		align-items: center;
		justify-content: center;
	}
	.d {
		font-size: 10px;
		font-weight: 700;
		letter-spacing: 0.02em;
		white-space: nowrap;
	}
	.dt {
		font-size: 9px;
		font-weight: 700;
		letter-spacing: -0.01em;
		white-space: nowrap;
		line-height: 1.1;
	}
	.t {
		font-size: 16px;
		font-weight: 800;
	}
	.txt {
		min-width: 0;
		display: flex;
		flex-direction: column;
		gap: 2px;
		align-items: flex-start;
	}
	.name {
		font-size: 16px;
		font-weight: 800;
		letter-spacing: -0.02em;
		overflow-wrap: anywhere;
	}
	.name.struck {
		text-decoration: line-through;
		text-decoration-color: var(--bad-text);
	}
	.meta {
		font-size: 12px;
		color: var(--muted);
	}
	.meta .free {
		color: var(--ok-text);
		font-weight: 700;
	}
	.series {
		font-size: 12px;
		font-weight: 600;
		color: var(--accent-text);
	}
	.acts {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
	}
	.acts :global(.split) {
		flex-grow: 1;
	}
	.acts :global(.main) {
		flex: 1 1 auto;
		justify-content: center;
	}
	.acts :global(.btn-primary),
	.acts :global(.btn-ghost) {
		padding: 0 12px;
		font-size: 13px;
		white-space: nowrap;
	}
	.report {
		align-self: flex-start;
		font-size: 11px;
		color: var(--faint);
		text-decoration: underline;
	}
	.grow {
		flex: 1 1 auto;
		min-width: 0;
	}
	.dots {
		display: flex;
		justify-content: center;
		gap: 6px;
	}
	.dots span {
		width: 6px;
		height: 6px;
		border-radius: 999px;
		background: var(--ctl-border);
	}
	.dots span.on {
		width: 18px;
		background: var(--accent);
	}
	@media (prefers-reduced-motion: reduce) {
		.slide {
			transition: none;
		}
	}
</style>
