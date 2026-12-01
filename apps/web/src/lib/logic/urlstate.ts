import { defaultRange } from './daterange';
import { deviceTz } from './locale';
import { SORTS, defaultFilters, hhmm, isPresetValue, timeActive, type DistMode, type Filters, type Sort } from './filters';

export interface View {
	lat: number;
	lon: number;
	zoom: number;
}

export interface UrlState {
	filters: Filters;
	sort: Sort;
	sel: number | null;
	view: View | null;
}

const MODES: DistMode[] = ['dist', 'walk', 'cycle', 'drive'];

const toHalfHours = (s: string): number | null => {
	const m = /^(\d{1,2}):(00|30)$/.exec(s);
	if (!m) return null;
	const v = Number(m[1]) * 2 + (m[2] === '30' ? 1 : 0);
	return v <= 48 ? v : null;
};

const validDate = (s: string | null): string => {
	if (!s || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return '';
	return new Date(`${s}T00:00:00Z`).toISOString().slice(0, 10) === s ? s : '';
};

/** "lat,lon,zoom" */
export function parseView(s: string | null | undefined): View | null {
	const m = /^(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(\d+(?:\.\d+)?)$/.exec(s?.trim() ?? '');
	if (!m) return null;
	const v = { lat: Number(m[1]), lon: Number(m[2]), zoom: Number(m[3]) };
	return Math.abs(v.lat) <= 90 && Math.abs(v.lon) <= 180 && v.zoom <= 22 ? v : null;
}

export function encodeState(s: UrlState, now: Date = new Date(), tz: string = deviceTz()): URLSearchParams {
	const p = new URLSearchParams();
	const f = s.filters;
	if (f.q.trim()) p.set('q', f.q.trim());
	if (f.distMode !== 'any' && f.distVal > 0) p.set('dist', `${f.distMode}:${f.distVal}`);
	if (timeActive(f)) p.set('time', `${hhmm(f.tFrom)}-${hhmm(f.tTo)}`);
	const def = defaultRange(now, tz);
	if (f.from === '' && f.to === '') p.set('date', 'any');
	else if (f.from !== def.from || f.to !== def.to) {
		if (f.from) p.set('from', f.from);
		if (f.to) p.set('to', f.to);
	}
	if (f.free) p.set('free', '1');
	if (f.cats.length) p.set('cats', f.cats.join(','));
	if (f.exclCats.length) p.set('xcats', f.exclCats.join(','));
	if (s.sort !== 'soon') p.set('sort', s.sort);
	if (s.sel !== null) p.set('sel', String(s.sel));
	if (s.view) p.set('ll', `${s.view.lat.toFixed(4)},${s.view.lon.toFixed(4)},${s.view.zoom.toFixed(1)}`);
	return p;
}

export function decodeState(p: URLSearchParams, now: Date = new Date(), tz: string = deviceTz()): UrlState {
	const f = defaultFilters(now, tz);
	f.q = p.get('q') ?? '';

	const dist = /^(dist|walk|cycle|drive):(\d+)$/.exec(p.get('dist') ?? '');
	if (dist && MODES.includes(dist[1] as DistMode)) {
		const mode = dist[1] as Exclude<DistMode, 'any'>;
		const val = Number(dist[2]);
		if (isPresetValue(mode, val)) {
			f.distMode = mode;
			f.distVal = val;
		}
	}

	const time = /^(\d{1,2}:\d\d)-(\d{1,2}:\d\d)$/.exec(p.get('time') ?? '');
	if (time) {
		const a = toHalfHours(time[1]);
		const b = toHalfHours(time[2]);
		if (a !== null && b !== null && a < b) {
			f.tFrom = a;
			f.tTo = b;
		}
	}

	const from = validDate(p.get('from'));
	const to = validDate(p.get('to'));
	if (p.get('date') === 'any') {
		f.from = '';
		f.to = '';
	} else if ((from || to) && (!from || !to || from <= to)) {
		f.from = from;
		f.to = to;
	}
	f.free = p.get('free') === '1';
	f.cats = (p.get('cats') ?? '').split(',').filter(Boolean);
	f.exclCats = (p.get('xcats') ?? '').split(',').filter((c) => c && !f.cats.includes(c));

	const sortRaw = p.get('sort');
	const sort = SORTS.find((o) => o.key === sortRaw)?.key ?? 'soon';

	const selRaw = p.get('sel');
	const sel = selRaw && /^\d+$/.test(selRaw) ? Number(selRaw) : null;

	return { filters: f, sort, sel, view: parseView(p.get('ll')) };
}
