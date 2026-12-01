export class ApiError extends Error {
	constructor(
		message: string,
		readonly status: number,
		/** Machine-readable `code` from the error body, when the API sends one. */
		readonly code: string | null = null
	) {
		super(message);
	}
}

export type LoadFailure = { status: 'too_large' } | { status: 'error'; error: string };

/** A viewport the API refuses as too big is a prompt to zoom in, not a failure. */
export function loadFailure(e: unknown): LoadFailure {
	if (e instanceof ApiError && e.code === 'bbox_too_large') return { status: 'too_large' };
	return { status: 'error', error: e instanceof Error ? e.message : 'Something went wrong' };
}
