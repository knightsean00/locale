import { localDate } from '$lib/logic/filters';

/** "+HH:MM" UTC offset of `tz` at the instant `at`. */
export function offsetOf(at: Date, tz: string): string {
	const part = new Intl.DateTimeFormat('en-GB', { timeZone: tz, timeZoneName: 'longOffset' })
		.formatToParts(at)
		.find((p) => p.type === 'timeZoneName')?.value;
	const m = /GMT([+-]\d\d:\d\d)/.exec(part ?? '');
	return m ? m[1] : '+00:00';
}

const offsetMs = (o: string): number => (o[0] === '-' ? -1 : 1) * (Number(o.slice(1, 3)) * 60 + Number(o.slice(4, 6))) * 60000;

/** ISO 8601 for the wall-clock `date` + `time` in `tz`, with the offset that applies there (DST-aware). */
export function isoAt(date: string, time: string, tz: string): string {
	const wall = Date.parse(`${date}T${time}:00Z`);
	const guess = offsetOf(new Date(wall), tz);
	return `${date}T${time}:00${offsetOf(new Date(wall - offsetMs(guess)), tz)}`;
}

/** ISO 8601 for an instant, written in `tz`. */
export function isoOf(t: Date, tz: string): string {
	const f = new Intl.DateTimeFormat('en-GB', { timeZone: tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
	return `${localDate(t, tz)}T${f.format(t)}:00${offsetOf(t, tz)}`;
}

/** Local date and time `plusMin` minutes after `now`, in `tz`. */
export function clock(now: Date, plusMin: number, tz: string): { date: string; time: string } {
	const iso = isoOf(new Date(now.getTime() + plusMin * 60000), tz);
	return { date: iso.slice(0, 10), time: iso.slice(11, 16) };
}
