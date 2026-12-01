import { localDate } from './filters';
import { DEFAULT_LOCALE, fmtPrice } from './locale';
import type { EventItem } from '$lib/types';

const dayDiff = (from: string, to: string) => Math.round((Date.parse(to) - Date.parse(from)) / 86400000);

const utcFormat = (locale: string, opts: Intl.DateTimeFormatOptions, ymd: string) =>
	new Intl.DateTimeFormat(locale, { timeZone: 'UTC', ...opts }).format(new Date(`${ymd}T12:00:00Z`));

type WhenSource = Pick<EventItem['next'], 'local_date' | 'local_time' | 'time_precision' | 'tz'>;

export interface WhenParts {
	/** "Today", "Tomorrow", "Sat" or "Tue" */
	day: string;
	/** "14 Oct" or "3 Jan 2027" for dates beyond the next 6 days, else null */
	date: string | null;
	/** "19:30", or null when the start time is not known */
	time: string | null;
}

/**
 * `next.local_date` is YYYY-MM-DD in the event's own time zone (`next.tz`), and "today" is taken
 * in that same zone, whatever zone the viewer is in. A weekday alone is used
 * only for the next 6 days, so it never names a day that has already repeated; later dates are spelled out.
 */
export function whenParts(next: WhenSource, now: Date, locale: string = DEFAULT_LOCALE): WhenParts {
	const today = localDate(now, next.tz);
	const time = next.time_precision === 'day' ? null : next.local_time;
	const diff = dayDiff(today, next.local_date);
	if (diff === 0) return { day: 'Today', date: null, time };
	if (diff === 1) return { day: 'Tomorrow', date: null, time };
	const day = utcFormat(locale, { weekday: 'short' }, next.local_date);
	if (diff > 1 && diff <= 6) return { day, date: null, time };
	const sameYear = next.local_date.slice(0, 4) === today.slice(0, 4);
	const date = utcFormat(locale, sameYear ? { day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short', year: 'numeric' }, next.local_date);
	return { day, date, time };
}

/** "Today 19:30", "Sat 19:30", "Tue 14 Oct, 19:30"; the time is left out for day-precision events. */
export function whenLabel(e: { next: WhenSource }, now: Date, locale: string = DEFAULT_LOCALE): string {
	const { day, date, time } = whenParts(e.next, now, locale);
	if (!date) return time ? `${day} ${time}` : day;
	return time ? `${day} ${date}, ${time}` : `${day} ${date}`;
}

/** Amber badge text when an event starts within 90 minutes, else null. */
export function soonLabel(startsAt: string, now: Date): string | null {
	const mins = Math.round((new Date(startsAt).getTime() - now.getTime()) / 60000);
	if (!(mins > 0 && mins <= 90)) return null;
	return mins < 60 ? `Starts in ${mins} min` : `Starts in ${Math.floor(mins / 60)} h ${mins % 60} min`;
}

/** "On now", or "On now until 19 Jan" for a run that ends on a later day than it started. */
export function onNowLabel(next: Pick<EventItem['next'], 'in_progress' | 'ends_at' | 'local_date'>, locale: string = DEFAULT_LOCALE): string | null {
	if (!next.in_progress) return null;
	const end = next.ends_at?.slice(0, 10);
	if (!end || end <= next.local_date) return 'On now';
	const sameYear = end.slice(0, 4) === next.local_date.slice(0, 4);
	const opts: Intl.DateTimeFormatOptions = sameYear ? { day: 'numeric', month: 'short' } : { day: 'numeric', month: 'short', year: 'numeric' };
	return `On now until ${utcFormat(locale, opts, end)}`;
}

/** The badge for an event that is starting or under way, else null. */
export function startBadge(next: EventItem['next'], now: Date, locale: string = DEFAULT_LOCALE): string | null {
	return onNowLabel(next, locale) ?? soonLabel(next.starts_at, now);
}

export function priceLabel(p: EventItem['price'], locale: string = DEFAULT_LOCALE): string {
	if (p.state === 'free') return 'Free';
	if (p.state === 'unknown' || p.min === null) return 'Price not listed';
	const one = (n: number) => fmtPrice(n, p.currency, locale);
	return p.max !== null && p.max > p.min ? `${one(p.min)} to ${one(p.max)}` : one(p.min);
}

/** The local wall-clock part of an ISO string; the API emits times with the city offset. */
const localParts = (iso: string) => ({ date: iso.slice(0, 10), time: iso.slice(11, 16) });

/** "Daily · 07:00, 08:00, 14:00 and more". Empty when there is nothing to summarise. */
export function seriesLabel(times: string[], locale: string = DEFAULT_LOCALE): string {
	if (times.length < 2) return '';
	const parts = times.map(localParts);
	const dates = [...new Set(parts.map((p) => p.date))].sort();
	const clock = [...new Set(parts.map((p) => p.time))].sort();

	let cadence = 'Several times';
	if (dates.length > 1) {
		const gaps = new Set<number>();
		for (let i = 1; i < dates.length; i++) {
			gaps.add(Math.round((Date.parse(dates[i]) - Date.parse(dates[i - 1])) / 86400000));
		}
		if (gaps.size === 1 && gaps.has(1)) cadence = 'Daily';
		else if (gaps.size === 1 && gaps.has(7)) {
			cadence = `Weekly on ${new Intl.DateTimeFormat(locale, { timeZone: 'UTC', weekday: 'long' }).format(new Date(`${dates[0]}T12:00:00Z`))}s`;
		} else cadence = 'Several dates';
	}
	const shown = clock.slice(0, 3).join(', ');
	return `${cadence} · ${shown}${clock.length > 3 ? ' and more' : ''}`;
}

export interface SourceInfo {
	name: string | null;
	href: string | null;
	cta: string;
	listedOn: string;
}

export function sourceInfo(e: Pick<EventItem, 'sources' | 'url'>): SourceInfo {
	const name = e.sources[0]?.name ?? null;
	const names = [...new Set(e.sources.map((s) => s.name))];
	return {
		name,
		href: e.url ?? e.sources[0]?.url ?? null,
		cta: name ? `View on ${name}` : 'View listing',
		listedOn: names.length ? `Listed on ${names.join(' and ')}` : ''
	};
}

/** Fallback copy for events without a description. */
export function noDescriptionText(sourceName: string | null): string {
	return `${sourceName ?? 'The source'} doesn't share a description. The full listing has the details.`;
}

export function descriptionOrFallback(desc: string | null, sourceName: string | null): { text: string | null; fallback: string | null } {
	const text = desc?.trim() || null;
	return text ? { text, fallback: null } : { text: null, fallback: noDescriptionText(sourceName) };
}
