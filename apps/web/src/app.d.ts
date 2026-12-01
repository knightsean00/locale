declare global {
	namespace App {
		interface Locals {
			theme: 'light' | 'dark' | null;
		}
		interface PageData {
			theme: 'light' | 'dark' | null;
		}
	}
}

export {};
