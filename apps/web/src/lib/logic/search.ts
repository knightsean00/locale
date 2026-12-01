/** Text the search box should switch to when the stored query changes, or null to leave what the user typed. */
export function boxTextFor(storedQuery: string, boxText: string): string | null {
	return storedQuery !== boxText.trim() ? storedQuery : null;
}
