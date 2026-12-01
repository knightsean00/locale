/** YYYY-MM-DD for `now` in `tz`, plus whole days. */
export function localDate(now: Date, tz: string, addDays = 0): string {
	const ymd = new Intl.DateTimeFormat('en-CA', {
		timeZone: tz,
		year: 'numeric',
		month: '2-digit',
		day: '2-digit'
	}).format(now);
	const d = new Date(`${ymd}T00:00:00Z`);
	d.setUTCDate(d.getUTCDate() + addDays);
	return d.toISOString().slice(0, 10);
}

export type RangePreset = 'today' | 'tomorrow' | 'weekend' | 'week' | 'month';

/** A range of local dates (YYYY-MM-DD) in the viewer's zone; '' leaves that end open. */
export interface DateRange {
	from: string;
	to: string;
}

/** How far ahead the API accepts a range, in days from today. */
export const HORIZON_DAYS = 365;

export const RANGE_PRESETS: { key: RangePreset; label: string }[] = [
	{ key: 'today', label: 'Today' },
	{ key: 'tomorrow', label: 'Tomorrow' },
	{ key: 'weekend', label: 'This weekend' },
	{ key: 'week', label: 'Next 7 days' },
	{ key: 'month', label: 'Next 30 days' }
];

export function presetRange(key: RangePreset, now: Date, tz: string): DateRange {
	const day = (n = 0) => localDate(now, tz, n);
	switch (key) {
		case 'today':
			return { from: day(), to: day() };
		case 'tomorrow':
			return { from: day(1), to: day(1) };
		case 'weekend': {
			const dow = new Date(`${day()}T00:00:00Z`).getUTCDay();
			const toSat = dow === 0 ? -1 : 6 - dow;
			return { from: day(Math.max(toSat, 0)), to: day(toSat + 1) };
		}
		case 'week':
			return { from: day(), to: day(6) };
		case 'month':
			return { from: day(), to: day(29) };
	}
}

/** What the map shows when the URL names no dates. */
export const defaultRange = (now: Date, tz: string): DateRange => presetRange('week', now, tz);

export const isDefaultRange = (r: DateRange, now: Date, tz: string): boolean => {
	const d = defaultRange(now, tz);
	return r.from === d.from && r.to === d.to;
};

export const minDate = (now: Date, tz: string): string => localDate(now, tz);
export const maxDate = (now: Date, tz: string): string => localDate(now, tz, HORIZON_DAYS);

/** Keeps a range inside [today, horizon] so a stale shared URL never asks for the past or a 400. */
export function effectiveRange(r: DateRange, now: Date, tz: string): DateRange {
	const lo = minDate(now, tz);
	const hi = maxDate(now, tz);
	const clamp = (d: string) => (d < lo ? lo : d > hi ? hi : d);
	return { from: r.from ? clamp(r.from) : '', to: r.to ? clamp(r.to) : '' };
}

const shortDate = (ymd: string, withYear: boolean): string =>
	new Date(`${ymd}T00:00:00Z`).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', ...(withYear ? { year: 'numeric' } : {}), timeZone: 'UTC' });

/** Chip text: "Any date", a preset name, or a custom range such as "12 Dec to 20 Dec" / "From 12 Dec" / "Until 20 Dec". */
export function rangeLabel(r: DateRange, now: Date, tz: string): string {
	if (!r.from && !r.to) return 'Any date';
	const preset = RANGE_PRESETS.find((p) => {
		const x = presetRange(p.key, now, tz);
		return x.from === r.from && x.to === r.to;
	});
	if (preset) return preset.label;
	const year = localDate(now, tz).slice(0, 4);
	const withYear = [r.from, r.to].some((d) => d && d.slice(0, 4) !== year);
	const d = (ymd: string) => shortDate(ymd, withYear);
	if (r.from && r.to) return r.from === r.to ? d(r.from) : `${d(r.from)} to ${d(r.to)}`;
	return r.from ? `From ${d(r.from)}` : `Until ${d(r.to)}`;
}
