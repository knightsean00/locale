import { describe, expect, it } from 'vitest';
import { controlsDock } from './dock';

const base = { mapH: 800, cardBottom: 130 };

describe('controlsDock', () => {
	it('rides above the sheet with the full stack', () => {
		expect(controlsDock({ ...base, dockH: 132 })).toEqual({ bottom: 144, level: 'full', visible: true });
		expect(controlsDock({ ...base, dockH: 400 }).level).toBe('full');
	});
	it('drops the info button, then set-location, then locate, as room runs out', () => {
		expect(controlsDock({ ...base, dockH: 440 }).level).toBe('group');
		expect(controlsDock({ ...base, dockH: 480 }).level).toBe('locate');
		expect(controlsDock({ ...base, dockH: 520 }).level).toBe('zoom');
	});
	it('keeps zoom and locate on an iPhone SE at the half snap', () => {
		expect(controlsDock({ mapH: 667, cardBottom: 142, dockH: 333 }).level).toBe('locate');
	});
	it('hides when the sheet is raised close to the search card', () => {
		const d = controlsDock({ ...base, dockH: 650 });
		expect(d).toMatchObject({ level: 'none', visible: false });
	});
	it('hides when the carousel leaves no room on a short screen', () => {
		expect(controlsDock({ mapH: 400, cardBottom: 130, dockH: 260 }).visible).toBe(false);
	});
	it('rides above a multi-event carousel including its dots', () => {
		expect(controlsDock({ mapH: 915, cardBottom: 134, dockH: 300 })).toEqual({ bottom: 312, level: 'full', visible: true });
	});
	it('stays put at zero height only when nothing is measured', () => {
		expect(controlsDock({ ...base, dockH: 0 }).bottom).toBe(12);
	});
});
