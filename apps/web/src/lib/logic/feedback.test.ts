import { resolve } from '$app/paths';
import { describe, expect, it } from 'vitest';
import { eventLink, feedbackHref, parseEventParam } from './feedback';

describe('feedbackHref', () => {
	it('links to the bare page without an event', () => expect(feedbackHref()).toBe(resolve('/feedback')));
	it('carries the event id', () => expect(feedbackHref(42)).toBe(`${resolve('/feedback')}?event=42`));
});

describe('parseEventParam', () => {
	it('reads a positive integer', () => expect(parseEventParam('42')).toBe(42));
	it.each([null, '', '0', '-3', '1.5', 'abc', '12x', '99999999999999999999'])('rejects %j', (v) => expect(parseEventParam(v)).toBeNull());
});

describe('eventLink', () => {
	it('opens the event on the map', () => expect(eventLink('https://locale.example', 7)).toBe(`https://locale.example${resolve('/')}?sel=7`));
});
