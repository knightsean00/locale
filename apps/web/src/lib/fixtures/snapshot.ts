import { localDate } from '$lib/logic/filters';
import type { Category, City, EventItem, Place } from '$lib/types';
import type { Base, Dataset } from './mock';
import { isoAt, isoOf } from './redate';

/** One occurrence as [local-day offset from the export day, "HH:MM" local]. */
export type SnapOcc = [day: number, time: string];

export interface SnapEvent {
	id: number;
	title: string;
	description: string | null;
	status: EventItem['status'];
	venue: EventItem['venue'];
	lat: number;
	lon: number;
	time_precision?: 'exact' | 'hour' | 'day';
	price: EventItem['price'];
	categories: string[];
	sources: EventItem['sources'];
	url: string | null;
	occ: SnapOcc[];
	/** minutes from each start to its end; absent when the event has no stated end */
	dur?: number;
}

export interface Snapshot {
	exported_at: string;
	tz: string;
	cities: City[];
	categories: Category[];
	events: SnapEvent[];
}

const dayNumber = (ymd: string): number => Math.round(Date.parse(`${ymd}T00:00:00Z`) / 86400000);

/** Whole weeks between the export day and the viewer's today, in days, so weekdays are preserved. */
export function weekShift(exportedAt: string, tz: string, now: Date): number {
	const days = dayNumber(localDate(now, tz)) - dayNumber(localDate(new Date(exportedAt), tz));
	return Math.floor(days / 7) * 7;
}

/**
 * Move an exported event forward by `shift` days (a multiple of 7), keeping weekday and local wall-clock time.
 * An occurrence still over before `today` wraps one more week, so the near term never thins out.
 */
export function redate(e: SnapEvent, tz: string, exportedAt: string, shift: number, today: string): Base {
	const exportDay = new Date(exportedAt);
	const place = ([day, time]: SnapOcc, extra: number) => {
		const date = localDate(exportDay, tz, day + shift + extra);
		const starts_at = isoAt(date, time, tz);
		const ends_at = e.dur ? isoOf(new Date(Date.parse(starts_at) + e.dur * 60000), tz) : null;
		return { starts_at, ends_at, local_date: date, local_time: time, tz };
	};
	const occurrences = e.occ.map((o) => {
		const first = place(o, 0);
		return (first.ends_at ?? first.starts_at).slice(0, 10) < today ? place(o, 7) : first;
	});
	const seen = new Set<string>();
	const unique = occurrences.filter((o) => !seen.has(o.starts_at) && seen.add(o.starts_at));
	unique.sort((x, y) => Date.parse(x.starts_at) - Date.parse(y.starts_at));
	const { occ: _occ, dur: _dur, ...rest } = e;
	return { ...rest, occurrences: unique };
}

export function snapshotDataset(s: Snapshot, places: Place[]): Dataset {
	return {
		cities: s.cities,
		categories: s.categories,
		places,
		events: (now) => {
			const shift = weekShift(s.exported_at, s.tz, now);
			const today = localDate(now, s.tz);
			return s.events.map((e) => redate(e, s.tz, s.exported_at, shift, today));
		}
	};
}
