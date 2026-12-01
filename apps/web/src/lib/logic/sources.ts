import { parse } from 'yaml';

export interface SourceCredit {
	name: string;
	/** attribution text to show, null when the source states none */
	text: string | null;
}

export interface SourceList {
	credits: SourceCredit[];
	/** enabled sites found by discovery, summarised rather than listed */
	independent: number;
}

interface SourceFile {
	display_name?: unknown;
	enabled?: unknown;
	attribution_required?: unknown;
}

/** Drops implementation notes such as "(EventCandidate.ticket_url)" and folds whitespace. */
export function cleanAttribution(raw: unknown): string | null {
	if (typeof raw !== 'string') return null;
	const t = raw
		.replace(/\s*\((?:see\s+)?EventCandidate\.\w+\)/g, '')
		.replace(/\s+/g, ' ')
		.trim();
	return t || null;
}

/** Builds the credits from packages/sources YAML, keyed by path. Files under /discovered/ are counted, not listed. */
export function buildSourceList(files: Record<string, string>): SourceList {
	const credits: SourceCredit[] = [];
	let independent = 0;
	for (const [path, raw] of Object.entries(files)) {
		const doc = parse(raw) as SourceFile | null;
		if (!doc || doc.enabled !== true) continue;
		if (path.includes('/discovered/')) {
			independent++;
			continue;
		}
		if (typeof doc.display_name !== 'string' || !doc.display_name) continue;
		credits.push({ name: doc.display_name, text: cleanAttribution(doc.attribution_required) });
	}
	credits.sort((a, b) => a.name.localeCompare(b.name, 'en'));
	return { credits, independent };
}
