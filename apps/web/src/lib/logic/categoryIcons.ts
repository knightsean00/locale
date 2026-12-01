/** Category slugs from /api/v1/categories; order breaks ties for "most common". */
export const CATEGORY_SLUGS = [
	'music', 'comedy', 'theatre', 'film', 'exhibition', 'literature', 'talk', 'workshop',
	'networking', 'volunteering', 'community', 'family', 'food-drink', 'market', 'nightlife', 'sport'
] as const;

export const GENERIC_ICON = 'other';
export const ICON_KEYS: readonly string[] = [...CATEGORY_SLUGS, GENERIC_ICON];

/** The icon key for an event: volunteering if tagged (it is the more specific of the pair with
 *  community), else its first known category, else the generic icon. */
export function iconKey(categories: readonly string[] | null | undefined): string {
	if (categories?.includes('volunteering')) return 'volunteering';
	return categories?.find((c) => (CATEGORY_SLUGS as readonly string[]).includes(c)) ?? GENERIC_ICON;
}

/** Most common icon key; ties go to the earlier key in ICON_KEYS. */
export function mostCommon(counts: Readonly<Record<string, number>>): string {
	let best = GENERIC_ICON;
	let bestN = 0;
	for (const k of ICON_KEYS) {
		const n = counts[k] ?? 0;
		if (n > bestN) {
			best = k;
			bestN = n;
		}
	}
	return best;
}

export const countProp = (key: string): string => `n_${key}`;

/** MapLibre clusterProperties: one counter per icon key, summed over a cluster's points. */
export function clusterCounters(): Record<string, any> {
	return Object.fromEntries(
		ICON_KEYS.map((k) => [countProp(k), ['+', ['case', ['==', ['get', 'cat'], k], 1, 0]]])
	);
}

/** Expression yielding the most common icon key of a cluster (same tie rule as mostCommon). */
export function clusterIconExpression(): any {
	const n = (k: string) => ['coalesce', ['get', countProp(k)], 0];
	const branches: any[] = [];
	ICON_KEYS.forEach((k, i) => {
		const rivals = ICON_KEYS.filter((o) => o !== k).map((o, _j) =>
			ICON_KEYS.indexOf(o) < i ? ['>', n(k), n(o)] : ['>=', n(k), n(o)]
		);
		branches.push(['all', ['>', n(k), 0], ...rivals], k);
	});
	return ['case', ...branches, GENERIC_ICON];
}

/** Cluster radius (px) growing with sqrt(point_count), clamped to [min, max]. */
export function clusterRadius(extra = 0): any {
	return ['interpolate', ['linear'], ['sqrt', ['get', 'point_count']], 1.4, 18 + extra, 8, 24 + extra, 32, 38 + extra];
}
