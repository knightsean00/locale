import { sourceList } from '$lib/server/sources';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = () => ({ sources: sourceList });
