/**
 * Build-time Keep a Changelog parser and XSS-safe inline Markdown renderer
 * for site/src/pages/changelog.astro (imported statically via CHANGELOG.md?raw).
 */

export const RELEASE_URL = 'https://github.com/VadimOnix/xray-decky/releases/tag/v';

export type ChangelogBlock =
  | { type: 'category'; name: string }
  | { type: 'list'; items: string[] }
  | { type: 'quote'; text: string }
  | { type: 'para'; text: string };

export interface ChangelogEntry {
  version: string;
  date: string;
  blocks: ChangelogBlock[];
  isUnreleased: boolean;
  isPre: boolean;
  isLatest: boolean;
}

const KNOWN_CATEGORIES: Record<string, string> = {
  added: 'cl-cat-added',
  fixed: 'cl-cat-fixed',
  changed: 'cl-cat-changed',
  security: 'cl-cat-security',
  removed: 'cl-cat-removed',
  deprecated: 'cl-cat-deprecated',
};

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderNonCodeInline(escaped: string): string {
  let html = escaped;
  html = html.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  html = html.replace(/\*([^*\s][^*]*)\*/g, '<i>$1</i>');
  html = html.replace(
    /\[([^\]]+)\]\((https?:[^)\s]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener">$1</a>'
  );
  return html;
}

/**
 * Inline markdown: `code`, **bold**, *italic*, [text](https://...).
 * Escapes HTML before formatting and isolates backtick code spans so literal
 * asterisks/links inside code never split across tags.
 */
export function renderInline(text: string): string {
  const parts = text.split(/(`[^`]+`)/g);
  return parts
    .map((part) => {
      if (part.length >= 2 && part.startsWith('`') && part.endsWith('`')) {
        return `<code>${escapeHtml(part.slice(1, -1))}</code>`;
      }
      return renderNonCodeInline(escapeHtml(part));
    })
    .join('');
}

export function categoryClass(name: string): string {
  return KNOWN_CATEGORIES[name.toLowerCase()] ?? 'cl-cat-other';
}

/**
 * Parse a Keep a Changelog markdown document into renderable entries.
 * Bullets continuing on indented lines are joined into the previous item.
 */
export function parseChangelog(markdown: string): ChangelogEntry[] {
  const rawEntries: Array<{ version: string; date: string; blocks: ChangelogBlock[] }> = [];
  let entry: { version: string; date: string; blocks: ChangelogBlock[] } | null = null;
  let list: string[] | null = null;
  let quote: string[] | null = null;

  const flushList = () => {
    if (list && entry) entry.blocks.push({ type: 'list', items: list });
    list = null;
  };
  const flushQuote = () => {
    if (quote && entry) entry.blocks.push({ type: 'quote', text: quote.join(' ') });
    quote = null;
  };
  const flushAll = () => {
    flushList();
    flushQuote();
  };

  for (const line of markdown.split(/\r?\n/)) {
    const version = line.match(/^## \[([^\]]+)\](?:\s*-\s*(.+))?/);
    if (version) {
      flushAll();
      entry = { version: version[1], date: (version[2] ?? '').trim(), blocks: [] };
      rawEntries.push(entry);
      continue;
    }
    if (!entry) continue;

    const category = line.match(/^### (.+)/);
    if (category) {
      flushAll();
      entry.blocks.push({ type: 'category', name: category[1].trim() });
      continue;
    }
    const bullet = line.match(/^\s*[-*] (.*)/);
    if (bullet) {
      flushQuote();
      if (!list) list = [];
      list.push(bullet[1].trim());
      continue;
    }
    const quoted = line.match(/^> ?(.*)/);
    if (quoted) {
      flushList();
      if (!quote) quote = [];
      if (quoted[1].trim()) quote.push(quoted[1].trim());
      continue;
    }
    if (/^\s+\S/.test(line) && list) {
      list[list.length - 1] += ` ${line.trim()}`;
      continue;
    }
    flushAll();
    if (line.trim()) entry.blocks.push({ type: 'para', text: line.trim() });
  }
  flushAll();

  let latestSeen = false;
  return rawEntries
    .filter((e) => e.blocks.length > 0 || e.version.toLowerCase() !== 'unreleased')
    .map((e) => {
      const isUnreleased = e.version.toLowerCase() === 'unreleased';
      const isPre = !isUnreleased && e.version.includes('-');
      const isLatest = !isUnreleased && !isPre && !latestSeen;
      if (isLatest) latestSeen = true;
      return { ...e, isUnreleased, isPre, isLatest };
    });
}
