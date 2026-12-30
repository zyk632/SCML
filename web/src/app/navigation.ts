export type Page = "overview" | "traces" | "users" | "keys" | "ops" | "rules" | "logs" | "prompts" | "agents" | "automation";

const PAGES: Page[] = ["overview", "traces", "users", "keys", "ops", "prompts", "agents", "automation", "logs"];

export function pageFromHash(hash: string): Page {
  const value = hash.replace(/^#\/?/, "") as Page;
  return PAGES.includes(value) ? value : "overview";
}

export function hashForPage(page: Page): string {
  return `#/${page}`;
}
