import type { Place } from '$lib/types';

const p = (name: string, area: string, lat: number, lon: number): Place => ({ name, label: `${name}, ${area}, London`, lat, lon });

/** Stand-in for place search in the static demo. */
export const londonPlaces: Place[] = [
	p("King's Cross", 'Camden', 51.5308, -0.1238),
	p('Angel', 'Islington', 51.5322, -0.1058),
	p('Camden Town', 'Camden', 51.5392, -0.1426),
	p('Brixton', 'Lambeth', 51.4613, -0.1156),
	p('Shoreditch', 'Hackney', 51.5246, -0.0798),
	p('Hackney Central', 'Hackney', 51.5470, -0.0560),
	p('Dalston', 'Hackney', 51.5460, -0.0750),
	p('Peckham', 'Southwark', 51.4736, -0.0690),
	p('Soho', 'Westminster', 51.5136, -0.1337),
	p('Covent Garden', 'Westminster', 51.5129, -0.1243),
	p('Southbank', 'Lambeth', 51.5055, -0.1160),
	p('Borough Market', 'Southwark', 51.5055, -0.0910),
	p('Greenwich', 'Greenwich', 51.4826, -0.0077),
	p('Stratford', 'Newham', 51.5416, -0.0033),
	p('Notting Hill', 'Kensington and Chelsea', 51.5090, -0.1960),
	p('Kensington', 'Kensington and Chelsea', 51.4990, -0.1938),
	p('Islington', 'Islington', 51.5362, -0.1030),
	p('Clapham', 'Lambeth', 51.4620, -0.1380),
	p('Hampstead', 'Camden', 51.5560, -0.1780),
	p('Richmond', 'Richmond upon Thames', 51.4613, -0.3037),
	p('London Bridge', 'Southwark', 51.5079, -0.0877),
	p('Waterloo', 'Lambeth', 51.5031, -0.1132),
	p('Victoria', 'Westminster', 51.4965, -0.1447),
	p('Paddington', 'Westminster', 51.5154, -0.1755),
	p('Euston', 'Camden', 51.5282, -0.1337),
	p('Liverpool Street', 'City of London', 51.5178, -0.0823),
	p('Canary Wharf', 'Tower Hamlets', 51.5054, -0.0235),
	p('Bethnal Green', 'Tower Hamlets', 51.5270, -0.0549),
	p('Walthamstow', 'Waltham Forest', 51.5830, -0.0200),
	p('Brixton Academy', 'Lambeth', 51.4651, -0.1148)
];
