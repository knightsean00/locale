// Snapshot of real London events from the public read API, for the static portfolio demo.
// Times are stored as local-day offsets from the export day plus wall-clock time, so the
// web app can re-date them against the visitor's "now". Usage:
//   node scripts/export-portfolio.mjs [out.json]      (API_BASE overrides the server)
import { writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const API = (process.env.API_BASE ?? 'https://locale-1.tail173ac4.ts.net/api/v1').replace(/\/$/, '');
const OUT = process.argv[2] ?? fileURLToPath(new URL('../src/lib/fixtures/portfolio.json', import.meta.url));
const CITY = 'london';
const TARGET = 420;
const WINDOW_DAYS = 35;
/** Share of each category's quota drawn from the first week, which is what the app shows by default. */
const NEAR_DAYS = 7;
const NEAR_SHARE = 0.6;
const MAX_DESC = 600;
const PAUSE_MS = 800;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let requests = 0;

async function get(path, params) {
	if (requests++) await sleep(PAUSE_MS);
	const res = await fetch(`${API}${path}${params ? `?${new URLSearchParams(params)}` : ''}`, {
		headers: { accept: 'application/json', 'user-agent': 'locale-portfolio-export' }
	});
	if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
	return res.json();
}

const ymd = (d, tz) => new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).format(d);
const hm = (d, tz) => new Intl.DateTimeFormat('en-GB', { timeZone: tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(d);
const dayNumber = (date) => Math.round(Date.parse(`${date}T00:00:00Z`) / 86400000);
const addDays = (date, n) => new Date((dayNumber(date) + n) * 86400000).toISOString().slice(0, 10);

/** Evenly spaced pick of `n` items, keeping the list's order. */
function spread(list, n) {
	if (n >= list.length) return list;
	return Array.from({ length: n }, (_, i) => list[Math.floor((i * list.length) / n)]);
}

function trim(text) {
	if (!text || text.length <= MAX_DESC) return text ?? null;
	return `${text.slice(0, MAX_DESC - 1).trimEnd()}…`;
}

function compact(e, today, tz) {
	// The API may write an instant in UTC, so read local date and time through the zone.
	const starts = [...new Set([e.next.starts_at, ...e.upcoming_times].map((s) => Date.parse(s)))].sort((a, b) => a - b);
	const occ = starts.map((t) => [dayNumber(ymd(new Date(t), tz)) - dayNumber(today), hm(new Date(t), tz)]);
	const span = e.next.ends_at ? (Date.parse(e.next.ends_at) - Date.parse(e.next.starts_at)) / 60000 : 0;
	return {
		id: e.id,
		title: e.title,
		description: trim(e.description),
		status: e.status,
		venue: e.venue,
		lat: Number(e.next.lat.toFixed(5)),
		lon: Number(e.next.lon.toFixed(5)),
		...(e.next.time_precision ? { time_precision: e.next.time_precision } : {}),
		price: e.price,
		categories: e.categories,
		sources: e.sources,
		url: e.url,
		occ,
		...(span > 0 ? { dur: Math.round(span) } : {})
	};
}

const cities = (await get('/cities')).cities.filter((c) => c.slug === CITY);
if (!cities.length) throw new Error(`city ${CITY} not served`);
const [city] = cities;
city.name = 'London';
const { categories } = await get('/categories');
const now = new Date();
const today = ymd(now, city.tz);

const picked = new Map();
const leftovers = [];
const perCat = Math.ceil(TARGET / categories.length);
for (const c of categories) {
	const query = (from) => ({ city: CITY, cats: c.slug, sort: 'soon', limit: '500', from, to: addDays(today, WINDOW_DAYS) });
	const events = (await get('/events', query(today))).events;
	// A full page is all near-term: fetch the rest of the window separately so later days are represented.
	if (events.length >= 500) {
		const ids = new Set(events.map((e) => e.id));
		events.push(...(await get('/events', query(addDays(today, NEAR_DAYS)))).events.filter((e) => !ids.has(e.id)));
	}
	const usable = events.filter((e) => Number.isFinite(e.next?.lat) && e.upcoming_times?.length);
	const near = usable.filter((e) => dayNumber(e.next.local_date) - dayNumber(today) < NEAR_DAYS);
	const far = usable.filter((e) => !near.includes(e));
	const nNear = Math.round(perCat * NEAR_SHARE);
	const take = [...spread(near, nNear), ...spread(far, perCat - nNear)];
	for (const e of take) picked.set(e.id, e);
	for (const e of spread(usable.filter((u) => !take.includes(u)), 60)) leftovers.push(e);
	console.log(`${c.slug}: ${usable.length} usable, took ${take.length}`);
}
// Top up from what the per-category quotas left behind.
const byCat = Object.values(Object.groupBy(leftovers, (e) => e.categories[0] ?? ''));
for (let i = 0; picked.size < TARGET && byCat.some((l) => i < l.length); i++) {
	for (const l of byCat) if (i < l.length && picked.size < TARGET) picked.set(l[i].id, l[i]);
}

const events = [...picked.values()].slice(0, TARGET).map((e) => compact(e, today, city.tz));
const body = [
	'{',
	`"exported_at":${JSON.stringify(now.toISOString())},"tz":${JSON.stringify(city.tz)},`,
	`"cities":${JSON.stringify([city])},"categories":${JSON.stringify(categories)},`,
	`"events":[\n${events.map((e) => JSON.stringify(e)).join(',\n')}\n]`,
	'}\n'
].join('\n');
writeFileSync(OUT, body);
console.log(`${events.length} events, ${(body.length / 1024).toFixed(0)} KB, ${requests} requests -> ${OUT}`);
