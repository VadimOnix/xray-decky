import { defineConfig } from 'vitest/config';

/**
 * Frontend test runner.
 *
 * Two things are under test here, neither of which the Python suite can reach:
 * `src/` (the QAM plugin, TypeScript) and `defaults/static/` (the web admin
 * panel — 1300 lines of no-build browser JS that ships to the device as-is).
 *
 * Node is the default environment: pure-logic suites run directly in Node, and
 * admin-panel-boot constructs its own `new JSDOM(...)` instance per test.
 */
export default defineConfig({
  test: {
    include: ['tests/frontend/**/*.test.ts'],
    environment: 'node',
    restoreMocks: true,
  },
});
