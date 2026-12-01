<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import Icon from './Icon.svelte';

	let { children }: { children: Snippet } = $props();

	let el: HTMLDivElement;
	let canLeft = $state(false);
	let canRight = $state(false);

	const DRAG_PX = 5;
	let drag = $state<{ x: number; left: number; active: boolean } | null>(null);
	let swallowClick = false;

	function measure() {
		canLeft = el.scrollLeft > 1;
		canRight = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
	}

	function page(dir: -1 | 1) {
		el.scrollBy({ left: dir * el.clientWidth * 0.8, behavior: 'smooth' });
	}

	// vertical wheel scrolls the row sideways, but only while there is room to move
	function onWheel(e: WheelEvent) {
		if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
		const max = el.scrollWidth - el.clientWidth;
		if ((e.deltaY < 0 && el.scrollLeft <= 0) || (e.deltaY > 0 && el.scrollLeft >= max)) return;
		e.preventDefault();
		el.scrollLeft += e.deltaY;
	}

	function onDown(e: PointerEvent) {
		if (e.pointerType !== 'mouse' || e.button !== 0) return;
		drag = { x: e.clientX, left: el.scrollLeft, active: false };
	}
	function onMove(e: PointerEvent) {
		if (!drag) return;
		const dx = e.clientX - drag.x;
		if (!drag.active && Math.abs(dx) > DRAG_PX) {
			drag.active = true;
			el.setPointerCapture(e.pointerId);
		}
		if (drag.active) el.scrollLeft = drag.left - dx;
	}
	function onUp() {
		swallowClick = !!drag?.active;
		drag = null;
	}
	function onClickCapture(e: MouseEvent) {
		if (!swallowClick) return;
		swallowClick = false;
		e.preventDefault();
		e.stopPropagation();
	}

	onMount(() => {
		measure();
		const ro = new ResizeObserver(measure);
		ro.observe(el);
		const mo = new MutationObserver(measure);
		mo.observe(el, { childList: true });
		el.addEventListener('wheel', onWheel, { passive: false });
		return () => {
			ro.disconnect();
			mo.disconnect();
			el.removeEventListener('wheel', onWheel);
		};
	});
</script>

<div class="scroller">
	<div
		class="chips hide-scroll" class:dragging={drag?.active} bind:this={el} role="group" aria-label="Filters"
		onscroll={measure} onpointerdown={onDown} onpointermove={onMove} onpointerup={onUp} onpointercancel={onUp} onclickcapture={onClickCapture}
	>
		{@render children()}
	</div>
	{#if canLeft}
		<div class="edge left">
			<button type="button" class="arrow" aria-label="Scroll filters left" onclick={() => page(-1)}><Icon name="chevron-left" size={16} /></button>
		</div>
	{/if}
	{#if canRight}
		<div class="edge right">
			<button type="button" class="arrow" aria-label="Scroll filters right" onclick={() => page(1)}><Icon name="chevron-right" size={16} /></button>
		</div>
	{/if}
</div>

<style>
	.scroller {
		position: relative;
		flex: 1 1 auto;
		min-width: 0;
	}
	.chips {
		display: flex;
		gap: 8px;
		overflow-x: auto;
		padding: 1px;
		cursor: grab;
	}
	.chips.dragging {
		cursor: grabbing;
		user-select: none;
	}
	.edge {
		position: absolute;
		top: 0;
		bottom: 0;
		display: flex;
		align-items: center;
		width: 64px;
		pointer-events: none;
	}
	.edge.left {
		left: 0;
		justify-content: flex-start;
		background: linear-gradient(90deg, var(--surface) 40%, transparent);
	}
	.edge.right {
		right: 0;
		justify-content: flex-end;
		background: linear-gradient(270deg, var(--surface) 40%, transparent);
	}
	.arrow {
		pointer-events: auto;
		width: 32px;
		height: 32px;
		display: flex;
		align-items: center;
		justify-content: center;
		border: 1px solid var(--ctl-border);
		border-radius: 50%;
		background: var(--surface);
		color: var(--text);
		box-shadow: 0 2px 8px rgba(var(--shadow), 0.18);
	}
	.arrow:hover {
		background: var(--field);
	}
	@media (max-width: 768px) {
		.arrow {
			display: none;
		}
		.edge {
			width: 20px;
		}
	}
</style>
