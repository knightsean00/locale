import { fmtDistance, DEFAULT_LOCALE } from './locale';
import { TIME_PRESETS, hhmm, type Filters } from './filters';

/** Distance button text: "Any distance", "< 2 km", "< 10 min walk". */
export function distChipLabel(f: Pick<Filters, 'distMode' | 'distVal'>, locale: string = DEFAULT_LOCALE): string {
	if (f.distMode === 'any') return 'Any distance';
	if (f.distMode === 'dist') return `< ${fmtDistance(f.distVal, locale)}`;
	return `< ${f.distVal} min ${f.distMode}`;
}

/** Time button text: "Any time", a preset name, or "18:00 to 22:00". */
export function timeChipLabel(f: Pick<Filters, 'tFrom' | 'tTo'>): string {
	if (f.tFrom === 0 && f.tTo === 48) return 'Any time';
	const preset = TIME_PRESETS.find((p) => p.from === f.tFrom && p.to === f.tTo);
	return preset ? preset.label : `${hhmm(f.tFrom)} to ${hhmm(f.tTo)}`;
}

/** Categories button text: "Categories", one name, or "3 categories". */
export function catChipLabel(f: Pick<Filters, 'cats' | 'exclCats'>, labels: Record<string, string>): string {
	const n = f.cats.length + f.exclCats.length;
	if (n === 0) return 'Categories';
	if (n === 1) {
		const slug = f.cats[0] ?? f.exclCats[0];
		const name = labels[slug] ?? slug;
		return f.cats.length ? name : `${name} hidden`;
	}
	return `${n} categories`;
}
