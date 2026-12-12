// @vitest-environment node
import { readFileSync } from 'node:fs';

import { JSDOM } from 'jsdom';
import { afterEach, describe, expect, it, vi } from 'vitest';

/**
 * Boot the real admin panel (admin.html + admin.js) in jsdom.
 *
 * The panel ships unbundled, so nothing else in the toolchain ever executes it;
 * this is the only place a broken top-level statement, a bad element reference
 * or a regression in the pairing flow surfaces before a device install.
 */

const read = (name: string) =>
  readFileSync(new URL(`../../defaults/static/${name}`, import.meta.url), 'utf8');

const adminHtml = read('admin.html');
const adminJs = read('admin.js');

interface Booted {
  dom: JSDOM;
  doc: Document;
  fetchMock: ReturnType<typeof vi.fn>;
  el: (id: string) => HTMLElement;
}

/** Let the panel's promise chains settle (it polls as soon as it has a token). */
const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};

interface ApiReply {
  status: number;
  body: unknown;
}

/**
 * Load the panel at `search` (e.g. '?token=abc'). Scripts are evaluated by hand
 * rather than via a <script src>, so jsdom never reaches for the network — the
 * stylesheet and favicon references in admin.html stay inert.
 */
function boot(
  search = '',
  language = 'en-US',
  reply: ApiReply = { status: 200, body: { success: true } }
): Booted {
  const dom = new JSDOM(adminHtml, {
    url: `https://192.168.1.5:8765/admin${search}`,
    runScripts: 'outside-only',
    pretendToBeVisual: true,
  });
  const { window } = dom;

  Object.defineProperty(window.navigator, 'language', { value: language, configurable: true });

  const fetchMock = vi.fn(async () => ({
    status: reply.status,
    json: async () => reply.body,
  }));
  // The panel starts polling as soon as it holds a token.
  (window as unknown as { fetch: unknown }).fetch = fetchMock;

  window.eval(adminJs);

  return {
    dom,
    doc: window.document,
    fetchMock,
    el: (id: string) => {
      const node = window.document.getElementById(id);
      if (!node) throw new Error(`#${id} missing from admin.html`);
      return node;
    },
  };
}

let booted: Booted | null = null;

afterEach(() => {
  vi.useRealTimers();
  booted?.dom.window.close();
  booted = null;
});

describe('boot without a token', () => {
  it('shows the pairing screen and hides the panel', () => {
    booted = boot();

    expect(booted.el('locked').hidden).toBe(false);
    expect(booted.el('panel').hidden).toBe(true);
    // No message means "not yet paired" rather than "that token was wrong".
    expect(booted.el('token-error').hidden).toBe(true);
  });

  it('makes no API calls before it is paired', () => {
    booted = boot();
    expect(booted.fetchMock).not.toHaveBeenCalled();
  });

  it('applies static translations to the markup', () => {
    booted = boot();

    const labelled = booted.doc.querySelectorAll('[data-i18n]');
    expect(labelled.length).toBeGreaterThan(20);
    for (const node of labelled) {
      // An unresolved key renders as the dotted key itself.
      expect(
        node.textContent?.trim(),
        `key ${node.getAttribute('data-i18n')} did not resolve`
      ).not.toMatch(/^[a-z]+(\.[a-zA-Z]+)+$/);
    }
    expect(booted.doc.documentElement.lang).toBe('en');
  });

  it('resolves placeholder and aria translations too', () => {
    booted = boot();

    for (const node of booted.doc.querySelectorAll('[data-i18n-ph]')) {
      expect(node.getAttribute('placeholder')).toBeTruthy();
      expect(node.getAttribute('placeholder')).not.toBe(node.getAttribute('data-i18n-ph'));
    }
    for (const node of booted.doc.querySelectorAll('[data-i18n-aria]')) {
      expect(node.getAttribute('aria-label')).toBeTruthy();
      expect(node.getAttribute('aria-label')).not.toBe(node.getAttribute('data-i18n-aria'));
    }
  });

  it('renders the Russian panel for a ru locale', () => {
    booted = boot('', 'ru-RU');
    expect(booted.doc.documentElement.lang).toBe('ru');
    expect(booted.el('lang-toggle').textContent).toBe('RU');
  });
});

describe('pairing via the QR token', () => {
  it('stores the token and strips it from the address bar', () => {
    booted = boot('?token=s3cret-token');
    const { window } = booted.dom;

    expect(window.sessionStorage.getItem('xray-decky-admin-token')).toBe('s3cret-token');
    // The QR URL carries the token; leaving it in the URL would persist it in
    // history and in any Referer the page emits.
    expect(window.location.search).toBe('');
    expect(window.location.pathname).toBe('/admin');
  });

  it('polls the API with the token in the header', async () => {
    booted = boot('?token=s3cret-token');
    await flush();

    expect(booted.fetchMock).toHaveBeenCalled();
    expect(booted.fetchMock.mock.calls.map((call) => call[0])).toContain('/api/v1/status');

    const headers = booted.fetchMock.mock.calls.map(
      (call) => (call[1] as { headers: Record<string, string> })?.headers?.['X-Admin-Token']
    );
    expect(headers.every((value) => value === 's3cret-token')).toBe(true);
  });

  it('unlocks the panel once the first status call succeeds', async () => {
    booted = boot('?token=s3cret-token');
    await flush();

    expect(booted.el('locked').hidden).toBe(true);
    expect(booted.el('panel').hidden).toBe(false);
  });

  it('re-locks and drops the stored token when the API answers 401', async () => {
    // A token that the Deck has rotated (plugin reinstall) must not leave the
    // panel showing a stale connected view.
    booted = boot('?token=stale-token', 'en-US', { status: 401, body: { success: false } });
    await flush();

    expect(booted.el('locked').hidden).toBe(false);
    expect(booted.el('panel').hidden).toBe(true);
    expect(booted.el('token-error').hidden).toBe(false);
    expect(booted.el('token-error').textContent).toBeTruthy();
    expect(booted.dom.window.sessionStorage.getItem('xray-decky-admin-token')).toBeNull();
  });

  it('preserves other query parameters while removing the token', () => {
    booted = boot('?token=abc&keep=1');
    expect(booted.dom.window.location.search).toBe('?keep=1');
  });

  it('reads #token= fragment first and strips it while keeping query and other hash params', async () => {
    booted = boot('?keep=1#token=hash-secret&tab=servers');
    const { window } = booted.dom;

    expect(window.sessionStorage.getItem('xray-decky-admin-token')).toBe('hash-secret');
    expect(window.location.search).toBe('?keep=1');
    expect(window.location.hash).toBe('#tab=servers');
    await flush();
    const headers = booted.fetchMock.mock.calls.map(
      (call) => (call[1] as { headers: Record<string, string> })?.headers?.['X-Admin-Token']
    );
    expect(headers.every((value) => value === 'hash-secret')).toBe(true);
  });

  it('strips bare #token= fragment completely', () => {
    booted = boot('#token=hash-only');
    const { window } = booted.dom;

    expect(window.sessionStorage.getItem('xray-decky-admin-token')).toBe('hash-only');
    expect(window.location.hash).toBe('');
    expect(window.location.search).toBe('');
  });

  it('clears cached exported credentials when hiding the export panel', async () => {
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=exp-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    const writeText = vi.fn(async () => {});
    Object.defineProperty(window.navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    const fetchMock = vi.fn(async (path: string) => {
      if (path === '/api/v1/export') {
        return {
          status: 200,
          json: async () => ({
            success: true,
            count: 1,
            links: [{ id: 'p1', name: 'A', protocol: 'trojan', link: 'trojan://s3cr3t@a:443' }],
            subscription: 'dHJvamFuOi8v',
          }),
        };
      }
      return { status: 200, json: async () => ({ success: true }) };
    });
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => {
        const node = window.document.getElementById(id);
        if (!node) throw new Error(`#${id} missing`);
        return node;
      },
    };
    await flush();

    // Reveal export
    booted.el('export-btn').click();
    await flush();
    expect((booted.el('export-text') as HTMLTextAreaElement).value).toContain('trojan://s3cr3t');

    // Hide export -> must clear DOM value AND in-memory state.lastExport
    booted.el('export-btn').click();
    expect((booted.el('export-text') as HTMLTextAreaElement).value).toBe('');

    // Clicking copy after hide must NOT copy stale credentials.
    booted.el('export-copy-links').click();
    booted.el('export-copy-sub').click();
    expect(writeText).not.toHaveBeenCalled();
  });
});

describe('polling lifecycle, rate limits, DOM semantics, and restricted storage', () => {
  it('stops polling immediately on 401 and clears stored token', async () => {
    vi.useFakeTimers();
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=expired-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    const fetchMock = vi.fn(async (path: string) => {
      if (path === '/api/v1/status') {
        return {
          status: 401,
          json: async () => ({ success: false, error: 'Invalid or missing admin token' }),
        };
      }
      return { status: 401, json: async () => ({ success: false }) };
    });
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    await flush();
    const statusCallsAt401 = fetchMock.mock.calls.filter((c) => c[0] === '/api/v1/status').length;
    expect(statusCallsAt401).toBe(1);
    expect(window.sessionStorage.getItem('xray-decky-admin-token')).toBeNull();
    expect(booted.el('locked').hidden).toBe(false);

    // Advance 15 seconds — must NOT keep polling and trigger 429 lockout!
    await vi.advanceTimersByTimeAsync(15000);
    const statusCallsAfter = fetchMock.mock.calls.filter((c) => c[0] === '/api/v1/status').length;
    expect(statusCallsAfter).toBe(1);
  });

  it('handles 429 on tokenForm submit and re-enables submit button', async () => {
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    const fetchMock = vi.fn(async () => ({
      status: 429,
      json: async () => ({ success: false, error: 'Too many attempts — try again shortly' }),
    }));
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    const input = booted.el('token-input') as HTMLInputElement;
    const submitBtn = booted
      .el('token-form')
      .querySelector('button[type="submit"]') as HTMLButtonElement;
    input.value = 'bad-token';
    booted
      .el('token-form')
      .dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();

    expect(booted.el('locked').hidden).toBe(false);
    expect(booted.el('token-error').hidden).toBe(false);
    expect(booted.el('token-error').textContent).toContain('Too many attempts');
    expect(submitBtn.disabled).toBe(false);
  });

  it('pauses polling while document is hidden and resumes on visible', async () => {
    vi.useFakeTimers();
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=live-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    let isHidden = false;
    Object.defineProperty(window.document, 'hidden', {
      get: () => isHidden,
      configurable: true,
    });
    const fetchMock = vi.fn<(path: string) => Promise<unknown>>(async () => ({
      status: 200,
      json: async () => ({
        success: true,
        connection: { status: 'disconnected' },
        config: null,
        tun: { enabled: false, hasPrivileges: false },
        killSwitch: { enabled: false, isActive: false },
      }),
    }));
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    await flush();
    const callsInitial = fetchMock.mock.calls.filter((c) => c[0] === '/api/v1/status').length;
    expect(callsInitial).toBe(1);

    // Hide tab -> zero additional polls over 15s.
    isHidden = true;
    window.document.dispatchEvent(new window.Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(15000);
    expect(fetchMock.mock.calls.filter((c) => c[0] === '/api/v1/status').length).toBe(1);

    // Show tab -> resumes immediately.
    isHidden = false;
    window.document.dispatchEvent(new window.Event('visibilitychange'));
    await flush();
    expect(fetchMock.mock.calls.filter((c) => c[0] === '/api/v1/status').length).toBe(2);
  });

  it('renders server rows without nested buttons and marks active row with aria-current', async () => {
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=prof-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    const fetchMock = vi.fn(async (path: string) => {
      if (path === '/api/v1/profiles') {
        return {
          status: 200,
          json: async () => ({
            success: true,
            activeId: 'p1',
            profiles: [
              { id: 'p1', name: 'Tokyo', protocol: 'vless', address: 'jp.example.com', port: 443 },
              {
                id: 'p2',
                name: 'Frankfurt',
                protocol: 'trojan',
                address: 'de.example.com',
                port: 443,
              },
            ],
            subscription: null,
          }),
        };
      }
      return { status: 200, json: async () => ({ success: true }) };
    });
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    await flush();
    expect(booted.doc.querySelectorAll('button button').length).toBe(0);
    const selectBtns = booted.doc.querySelectorAll('.server-select');
    const delBtns = booted.doc.querySelectorAll('.server-delete');
    expect(selectBtns.length).toBe(2);
    expect(delBtns.length).toBe(2);
    expect(selectBtns[0].getAttribute('aria-current')).toBe('true');
    expect(selectBtns[1].hasAttribute('aria-current')).toBe(false);
  });

  it('boots cleanly when localStorage and sessionStorage throw SecurityError', async () => {
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=private-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    Object.defineProperty(window, 'localStorage', {
      get() {
        throw new Error('SecurityError');
      },
      configurable: true,
    });
    Object.defineProperty(window, 'sessionStorage', {
      get() {
        throw new Error('SecurityError');
      },
      configurable: true,
    });
    const fetchMock = vi.fn(async () => ({
      status: 200,
      json: async () => ({ success: true, connection: { status: 'disconnected' } }),
    }));
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    await flush();
    expect(booted.el('panel').hidden).toBe(false);
  });

  it('gives /api/v1/connection and /api/v1/profiles/activate 60s timeout without aborting at 10s', async () => {
    vi.useFakeTimers();
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=slow-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    const signals: Record<string, AbortSignal | undefined> = {};
    const fetchMock = vi.fn(async (path: string, init?: { signal?: AbortSignal }) => {
      signals[path] = init?.signal;
      if (path === '/api/v1/connection' || path === '/api/v1/profiles/activate') {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => reject(new Error('AbortError')));
        });
      }
      if (path === '/api/v1/profiles') {
        return {
          status: 200,
          json: async () => ({
            success: true,
            activeId: 'p1',
            profiles: [
              { id: 'p1', name: 'A', protocol: 'vless', address: 'a', port: 443 },
              { id: 'p2', name: 'B', protocol: 'hysteria2', address: 'b', port: 443 },
            ],
            subscription: null,
          }),
        };
      }
      return {
        status: 200,
        json: async () => ({
          success: true,
          connection: { status: 'disconnected' },
          config: { address: 'a' },
          tun: { enabled: false, hasPrivileges: false },
          killSwitch: { enabled: false, isActive: false },
        }),
      };
    });
    (window as unknown as { fetch: unknown }).fetch = fetchMock;
    window.eval(adminJs);
    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => window.document.getElementById(id)!,
    };

    await flush();
    booted.el('connect-btn').click();
    const selectBtns = booted.doc.querySelectorAll<HTMLButtonElement>('.server-select');
    selectBtns[1].click();
    await flush();

    // Advance 15 seconds: neither slow endpoint may abort at the 10s default!
    await vi.advanceTimersByTimeAsync(15000);
    expect(signals['/api/v1/connection']?.aborted).toBe(false);
    expect(signals['/api/v1/profiles/activate']?.aborted).toBe(false);

    // Advance past 60 seconds total: both MUST abort cleanly.
    await vi.advanceTimersByTimeAsync(50000);
    expect(signals['/api/v1/connection']?.aborted).toBe(true);
    expect(signals['/api/v1/profiles/activate']?.aborted).toBe(true);
  });

  it('renders subscription HWID, toggles /api/v1/hwid, and guards regenerate behind confirm()', async () => {
    const dom = new JSDOM(adminHtml, {
      url: 'https://192.168.1.5:8765/admin#token=hwid-tok',
      runScripts: 'outside-only',
      pretendToBeVisual: true,
    });
    const { window } = dom;
    let hwidState = { enabled: true, hwid: '0123456789abcdef0123456789abcdef' };
    const calls: Array<{ path: string; method: string; body?: string }> = [];

    const fetchMock = vi.fn(async (path: string, init?: { method?: string; body?: string }) => {
      calls.push({ path, method: init?.method || 'GET', body: init?.body });
      if (path === '/api/v1/hwid') {
        const parsed = JSON.parse(init?.body || '{}') as { enabled: boolean };
        hwidState = { ...hwidState, enabled: parsed.enabled };
        return { status: 200, json: async () => ({ success: true, ...hwidState }) };
      }
      if (path === '/api/v1/hwid/regenerate') {
        hwidState = { ...hwidState, hwid: 'fedcba9876543210fedcba9876543210' };
        return { status: 200, json: async () => ({ success: true, ...hwidState }) };
      }
      return {
        status: 200,
        json: async () => ({
          success: true,
          connection: { status: 'disconnected' },
          config: null,
          tun: { enabled: false, hasPrivileges: false },
          killSwitch: { enabled: false, isActive: false, armed: false },
          hwid: hwidState,
        }),
      };
    });
    const confirmMock = vi.fn(() => false);
    (window as unknown as { fetch: unknown; confirm: unknown }).fetch = fetchMock;
    (window as unknown as { confirm: unknown }).confirm = confirmMock;
    window.eval(adminJs);

    booted = {
      dom,
      doc: window.document,
      fetchMock,
      el: (id: string) => {
        const node = window.document.getElementById(id);
        if (!node) throw new Error(`#${id} missing`);
        return node;
      },
    };
    await flush();

    const toggle = booted.el('hwid-toggle') as HTMLInputElement;
    const valueEl = booted.el('hwid-value');
    const regenBtn = booted.el('hwid-regen-btn') as HTMLButtonElement;

    expect(toggle.checked).toBe(true);
    expect(valueEl.textContent).toBe('0123456789abcdef0123456789abcdef');

    // Toggle off -> POST /api/v1/hwid {"enabled": false}
    toggle.checked = false;
    toggle.dispatchEvent(new window.Event('change'));
    await flush();
    expect(
      calls.some(
        (c) => c.path === '/api/v1/hwid' && c.method === 'POST' && c.body === '{"enabled":false}'
      )
    ).toBe(true);

    // Regenerate cancelled via confirm() -> MUST NOT POST /api/v1/hwid/regenerate
    regenBtn.click();
    await flush();
    expect(confirmMock).toHaveBeenCalledTimes(1);
    expect(calls.some((c) => c.path === '/api/v1/hwid/regenerate')).toBe(false);
    expect(valueEl.textContent).toBe('0123456789abcdef0123456789abcdef');

    // Regenerate accepted -> POST /api/v1/hwid/regenerate and updates #hwid-value
    confirmMock.mockReturnValue(true);
    regenBtn.click();
    await flush();
    expect(calls.some((c) => c.path === '/api/v1/hwid/regenerate' && c.method === 'POST')).toBe(
      true
    );
    expect(valueEl.textContent).toBe('fedcba9876543210fedcba9876543210');
  });
});
