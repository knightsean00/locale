import { resolve } from '$app/paths';

/** Feedback page link, carrying the event being reported when there is one. */
export const feedbackHref = (eventId?: number): string => (eventId === undefined ? resolve('/feedback') : `${resolve('/feedback')}?event=${eventId}`);

/** The `event` query value as an event id, or null when absent or not a positive integer. */
export function parseEventParam(v: string | null): number | null {
	if (v === null || !/^\d+$/.test(v)) return null;
	const n = Number(v);
	return Number.isSafeInteger(n) && n > 0 ? n : null;
}

/** Shareable map link that opens the event, for pasting into the form. */
export const eventLink = (origin: string, eventId: number): string => `${origin}${resolve('/')}?sel=${eventId}`;
