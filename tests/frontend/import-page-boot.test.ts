// @vitest-environment node
import { readFileSync } from 'node:fs';

import { JSDOM, VirtualConsole } from 'jsdom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const read = (name: string) =>
  readFileSync(new URL(`../../defaults/static/${name}`, import.meta.url), 'utf8');

const importHtml = read('import.html');

interface Booted {
  dom: JSDOM;
  doc: Document;
  fetchMock: ReturnType<typeof vi.fn>;
  navAttempts: number[];
  el: (id: string) => HTMLElement;
}

const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};

interface BootOptions {
  suffix?: string;
  reply?: { status: number; body?: unknown; jsonThrows?: boolean };
  failStorage?: boolean;
}

function boot(options: BootOptions = {}): Booted {
  const importJs = read('import.js');
  const suffix = options.suffix ?? '';
  const reply = options.reply ?? { status: 200, body: { success: true } };

  const navAttempts: number[] = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (err: Error) => {
    if (err.message.includes('Not implemented: navigation')) {
      navAttempts.push(1);
    }
  });

  const dom = new JSDOM(importHtml, {
    url: `https://192.168.1.5:8765/import${suffix}`,
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    virtualConsole,
  });
  const { window } = dom;

  if (options.failStorage) {
    Object.defineProperty(window, 'sessionStorage', {
      get() {
        throw new Error('SecurityError');
      },
      configurable: true,
    });
  }

  const fetchMock = vi.fn(async () => ({
    status: reply.status,
    json: async () => {
      if (reply.jsonThrows) throw new SyntaxError('Unexpected token <');
      return reply.body;
    },
  }));
  (window as unknown as { fetch: unknown }).fetch = fetchMock;

  window.eval(importJs);

  return {
    dom,
    doc: window.document,
    fetchMock,
    navAttempts,
    el: (id: string) => {
      const node = window.document.getElementById(id);
      if (!node) throw new Error(`#${id} missing from import.html`);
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

describe('import page CSP & markup contracts', () => {
  it('loads external import.js with zero inline scripts and no form action/method', () => {
    const dom = new JSDOM(importHtml);
    const scripts = [...dom.window.document.querySelectorAll('script')];
    expect(scripts).toHaveLength(1);
    expect(scripts[0].getAttribute('src')).toBe('/import/static/import.js');
    expect(scripts[0].textContent?.trim()).toBe('');

    for (const form of dom.window.document.querySelectorAll('form')) {
      expect(form.hasAttribute('action')).toBe(false);
      expect(form.hasAttribute('method')).toBe(false);
    }

    // Every getElementById in import.js must exist in import.html.
    const importJs = read('import.js');
    const looked = [...importJs.matchAll(/getElementById\('([^']+)'\)/g)].map((m) => m[1]);
    expect(looked.length).toBeGreaterThan(5);
    for (const id of looked) {
      expect(dom.window.document.getElementById(id), `#${id} missing`).not.toBeNull();
    }
    dom.window.close();
  });

  it('never writes to dangerous DOM sinks in import.js', () => {
    const code = read('import.js')
      .replace(/\/\/[^\n]*/g, '')
      .replace(/\/\*[\s\S]*?\*\//g, '');
    expect(/\.innerHTML\s*=/.test(code)).toBe(false);
    expect(/\.outerHTML\s*=/.test(code)).toBe(false);
    expect(/\.insertAdjacentHTML\s*\(/.test(code)).toBe(false);
    expect(/document\s*\.\s*write\s*\(/.test(code)).toBe(false);
  });
});

describe('QR #token= onboarding and manual token fallback', () => {
  it('extracts #token=, strips hash from history, and shows import form directly', () => {
    booted = boot({ suffix: '#token=qr-imp-123' });
    const { window } = booted.dom;

    expect(window.sessionStorage.getItem('xray-decky-import-token')).toBe('qr-imp-123');
    expect(window.location.hash).toBe('');
    expect(window.location.pathname).toBe('/import');
    expect(booted.el('token-section').hidden).toBe(true);
    expect(booted.el('import-form').hidden).toBe(false);
  });

  it('shows manual token-entry form when opened without a token (hand-typed URL)', () => {
    booted = boot();

    expect(booted.el('token-section').hidden).toBe(false);
    expect(booted.el('import-form').hidden).toBe(true);

    const tokenInput = booted.el('token-input') as HTMLInputElement;
    tokenInput.value = 'manual-tok-456';
    booted
      .el('token-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));

    expect(booted.dom.window.sessionStorage.getItem('xray-decky-import-token')).toBe(
      'manual-tok-456'
    );
    expect(booted.el('token-section').hidden).toBe(true);
    expect(booted.el('import-form').hidden).toBe(false);
  });

  it('submits JSON with X-Import-Token and clears token on 200', async () => {
    booted = boot({
      suffix: '#token=qr-imp-123',
      reply: { status: 200, body: { success: true } },
    });

    const linkInput = booted.el('link') as HTMLInputElement;
    linkInput.value = 'vless://test@example.com:443?security=tls';
    booted
      .el('import-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();

    expect(booted.fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = booted.fetchMock.mock.calls[0] as [
      string,
      { method: string; headers: Record<string, string>; body: string },
    ];
    expect(url).toBe('/import');
    expect(init.method).toBe('POST');
    expect(init.headers['Content-Type']).toBe('application/json');
    expect(init.headers['X-Import-Token']).toBe('qr-imp-123');
    expect(JSON.parse(init.body)).toEqual({ link: 'vless://test@example.com:443?security=tls' });
    expect(booted.el('success').hidden).toBe(false);
    // Server rotates the token on success -> client clears stored copy.
    expect(booted.dom.window.sessionStorage.getItem('xray-decky-import-token')).toBeNull();
  });

  it('validates adminUrl origin and pathname before redirecting', async () => {
    for (const evil of [
      'https://evil.com/admin#token=x',
      '//evil.com/admin',
      'javascript:alert(1)',
      '/\\evil.com',
      '/other-path#token=x',
    ]) {
      vi.useFakeTimers();
      booted = boot({
        suffix: '#token=tok-1',
        reply: { status: 200, body: { success: true, adminUrl: evil } },
      });
      const linkInput = booted.el('link') as HTMLInputElement;
      linkInput.value = 'vless://a@example.com:443?security=tls';
      booted
        .el('import-form')
        .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
      await flush();
      vi.advanceTimersByTime(1000);
      expect(booted.navAttempts, `must reject ${evil}`).toHaveLength(0);
      expect(booted.el('success').textContent).not.toContain('Opening the admin panel');
      booted.dom.window.close();
      booted = null;
      vi.useRealTimers();
    }

    // Valid same-origin /admin#token=... is accepted.
    vi.useFakeTimers();
    booted = boot({
      suffix: '#token=tok-2',
      reply: { status: 200, body: { success: true, adminUrl: '/admin#token=adm-999' } },
    });
    const linkInput = booted.el('link') as HTMLInputElement;
    linkInput.value = 'vless://a@example.com:443?security=tls';
    booted
      .el('import-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();
    expect(booted.el('success').textContent).toContain('Opening the admin panel');
    vi.advanceTimersByTime(1000);
    expect(booted.navAttempts).toHaveLength(1);
  });

  it('clears token and reveals manual token form on 401', async () => {
    booted = boot({
      suffix: '#token=expired-tok',
      reply: { status: 401, body: { success: false, error: 'Invalid or missing import token' } },
    });
    const linkInput = booted.el('link') as HTMLInputElement;
    linkInput.value = 'vless://a@example.com:443?security=tls';
    booted
      .el('import-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();

    expect(booted.dom.window.sessionStorage.getItem('xray-decky-import-token')).toBeNull();
    expect(booted.el('token-section').hidden).toBe(false);
    expect(booted.el('import-form').hidden).toBe(true);
    expect(booted.el('error').hidden).toBe(false);
  });

  it('surfaces non-JSON HTTP error responses cleanly instead of Network error', async () => {
    booted = boot({
      suffix: '#token=tok-1',
      reply: { status: 413, jsonThrows: true },
    });
    const linkInput = booted.el('link') as HTMLInputElement;
    linkInput.value = 'vless://a@example.com:443?security=tls';
    booted
      .el('import-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();

    expect(booted.el('error').hidden).toBe(false);
    expect(booted.el('error').textContent).toContain('413');
    expect(booted.el('error').textContent).not.toContain('Network error');
  });

  it('falls back to in-memory token when sessionStorage throws SecurityError', async () => {
    booted = boot({
      suffix: '#token=mem-only-tok',
      failStorage: true,
      reply: { status: 200, body: { success: true } },
    });
    expect(booted.el('import-form').hidden).toBe(false);
    const linkInput = booted.el('link') as HTMLInputElement;
    linkInput.value = 'vless://a@example.com:443?security=tls';
    booted
      .el('import-form')
      .dispatchEvent(new booted.dom.window.Event('submit', { bubbles: true, cancelable: true }));
    await flush();

    const [, init] = booted.fetchMock.mock.calls[0] as [
      string,
      { headers: Record<string, string> },
    ];
    expect(init.headers['X-Import-Token']).toBe('mem-only-tok');
  });
});
