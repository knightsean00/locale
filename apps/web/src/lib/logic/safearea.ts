export interface SafeInsets {
	top: number;
	right: number;
	bottom: number;
	left: number;
}

let probe: HTMLElement | undefined;

/** Current env(safe-area-inset-*) in px; env() is only readable through a computed style. */
export function readSafeInsets(): SafeInsets {
	if (!probe) {
		probe = document.createElement('div');
		probe.setAttribute('aria-hidden', 'true');
		probe.style.cssText =
			'position:fixed;visibility:hidden;pointer-events:none;width:0;height:0;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)';
		document.body.appendChild(probe);
	}
	const cs = getComputedStyle(probe);
	return {
		top: parseFloat(cs.paddingTop) || 0,
		right: parseFloat(cs.paddingRight) || 0,
		bottom: parseFloat(cs.paddingBottom) || 0,
		left: parseFloat(cs.paddingLeft) || 0
	};
}
