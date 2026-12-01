export type BBox = [minLon: number, minLat: number, maxLon: number, maxLat: number];
export interface LatLon {
	lat: number;
	lon: number;
}

export interface City {
	slug: string;
	name: string;
	tz: string;
	center: LatLon;
	bbox: BBox;
}

export interface Category {
	slug: string;
	label: string;
}

export interface Place {
	name: string;
	label: string;
	lat: number;
	lon: number;
}

export interface EventItem {
	id: number;
	title: string;
	description: string | null;
	status: 'scheduled' | 'cancelled' | 'postponed';
	next: {
		starts_at: string;
		ends_at: string | null;
		local_date: string;
		local_time: string;
		/** IANA zone of the occurrence; local_date and local_time are in it. */
		tz: string;
		/** Absent until the API exposes it; 'day' means local_time is not a real start time. */
		time_precision?: 'exact' | 'hour' | 'day';
		/** Started and still shown: it has a stated end in the future, or began within the server's grace. */
		in_progress?: boolean;
		lat: number;
		lon: number;
	};
	upcoming_count: number;
	upcoming_times: string[];
	is_series: boolean;
	venue: { id: number | null; name: string; address: string | null } | null;
	distance_m: number | null;
	price: { state: 'free' | 'known' | 'unknown'; min: number | null; max: number | null; currency: string };
	categories: string[];
	sources: { name: string; url: string }[];
	url: string | null;
}

export interface EventsResponse {
	events: EventItem[];
	next_cursor: string | null;
	count: number;
}
