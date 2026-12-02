import { env } from '$env/dynamic/private';
import type { RequestHandler } from './$types';

// Not part of the static demo: it has no server to forward to.
export const prerender = false;

// Production passthrough to the Go API. In dev, vite proxies /api before this route is reached.
export const GET: RequestHandler = async ({ params, url, fetch }) => {
	const base = env.LOCALE_API_URL;
	if (!base) return new Response(JSON.stringify({ error: 'LOCALE_API_URL is not set' }), { status: 502, headers: { 'content-type': 'application/json' } });
	const upstream = await fetch(`${base.replace(/\/$/, '')}/api/${params.path}${url.search}`, { headers: { accept: 'application/json' } });
	return new Response(upstream.body, { status: upstream.status, headers: { 'content-type': upstream.headers.get('content-type') ?? 'application/json' } });
};
