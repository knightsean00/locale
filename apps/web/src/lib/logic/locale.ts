export const DEFAULT_LOCALE = 'en-GB';

const IMPERIAL_REGIONS = new Set(['US', 'LR', 'MM']);
const M_PER_MILE = 1609.344;
const FT_PER_M = 3.28084;
/** Imperial distances under this many feet are shown in feet, else miles. */
const FEET_MAX = 1000;

/** The browser language, or en-GB where there is no browser (SSR) or it is unusable. */
export function browserLocale(nav: Pick<Navigator, 'language'> | null = typeof navigator === 'undefined' ? null : navigator): string {
	const tag = nav?.language;
	try {
		return tag ? Intl.getCanonicalLocales(tag)[0] : DEFAULT_LOCALE;
	} catch {
		return DEFAULT_LOCALE;
	}
}

function regionOf(locale: string): string | null {
	try {
		const l = new Intl.Locale(locale);
		return l.region ?? l.maximize().region ?? null;
	} catch {
		return null;
	}
}

export type Units = 'metric' | 'imperial';

export const unitsFor = (locale: string): Units => (IMPERIAL_REGIONS.has(regionOf(locale) ?? '') ? 'imperial' : 'metric');

/** The device time zone, used to turn the day chips into local dates. */
export const deviceTz = (): string => Intl.DateTimeFormat().resolvedOptions().timeZone;

const num = (locale: string, n: number, min: number, max: number) =>
	new Intl.NumberFormat(locale, { minimumFractionDigits: min, maximumFractionDigits: max }).format(n);

/** "800 m", "2.4 km", "300 ft", "1.5 mi" depending on the locale's units. `m` is metres. */
export function fmtDistance(m: number, locale: string = DEFAULT_LOCALE): string {
	if (unitsFor(locale) === 'imperial') {
		const miles = m / M_PER_MILE;
		if (m * FT_PER_M < FEET_MAX) return `${num(locale, Math.round(m * FT_PER_M), 0, 0)} ft`;
		return `${num(locale, miles, 0, miles < 1 ? 2 : 1)} mi`;
	}
	return m < 1000 ? `${Math.round(m)} m` : `${num(locale, m / 1000, 1, 1)} km`;
}

/** Same as fmtDistance but one decimal below 10 and none above, for GPS accuracy. */
export function fmtAccuracy(m: number, locale: string = DEFAULT_LOCALE): string {
	if (unitsFor(locale) === 'imperial') {
		const miles = m / M_PER_MILE;
		if (m * FT_PER_M < FEET_MAX) return `${num(locale, Math.round(m * FT_PER_M), 0, 0)} ft`;
		return `${num(locale, miles, 0, miles >= 10 ? 0 : 1)} mi`;
	}
	const km = m >= 10000 ? 0 : 1;
	return m >= 1000 ? `${num(locale, m / 1000, km, km)} km` : `${Math.round(m)} m`;
}

/** Distance filter options in metres: round numbers in the locale's units. */
export const distancePresets = (locale: string): number[] =>
	unitsFor(locale) === 'imperial' ? [0.25, 0.5, 1, 2].map((mi) => Math.round(mi * M_PER_MILE)) : [400, 800, 1500, 3000];

/** Every metres value a distance preset can take in any locale, for validating shared URLs. */
export const ALL_DISTANCE_PRESETS: number[] = [...distancePresets('en-GB'), ...distancePresets('en-US')];

export function fmtPrice(n: number, currency: string, locale: string = DEFAULT_LOCALE): string {
	try {
		return new Intl.NumberFormat(locale, { style: 'currency', currency }).format(n);
	} catch {
		return `${currency} ${n.toFixed(2)}`;
	}
}
