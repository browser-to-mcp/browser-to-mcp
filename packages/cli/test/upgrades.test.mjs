import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  renameSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';

import { updateNotice } from '../dist/commands/updates.js';
import { activate, lease, readHistory, snapshot } from '../dist/runtime/history.js';
import { withSetupLock } from '../dist/runtime/lock.js';

function temporary(t) {
  const root = mkdtempSync(join(tmpdir(), 'browser-to-mcp-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return root;
}

function install(root, version) {
  const dir = mkdtempSync(
    join(root, '0.0.1-alpha.' + version + '-linux-x64-0123456789abcdef-'),
  );
  mkdirSync(join(dir, 'bin'));
  for (const path of ['.browser-to-mcp-managed', 'bin/python', 'bin/browser-to-mcp']) {
    writeFileSync(join(dir, path), '', { mode: 0o700 });
  }
  activate(root, snapshot(dir), readHistory(root));
  return dir;
}

test('retire only inactive copies after activation and preserve rollback', (t) => {
  const root = temporary(t);
  const one = install(root, 1);
  const end = lease(one, process.pid);
  const two = install(root, 2);
  install(root, 3);
  assert.ok(existsSync(one));
  assert.ok(existsSync(two));
  end();
  const four = install(root, 4);
  assert.ok(!existsSync(one));
  assert.ok(!existsSync(two));
  assert.equal(readHistory(root).length, 2);
  assert.equal(readHistory(root)[0].snapshot, snapshot(four).snapshot);
});

test('leave user files, caches, untracked installations and replaced directories alone', (t) => {
  const root = temporary(t);
  const legacy = join(root, 'old-install');
  mkdirSync(legacy);
  writeFileSync(join(legacy, '.browser-to-mcp-managed'), '');
  const one = install(root, 1);
  const workflow = join(one, 'mine.yaml');
  writeFileSync(workflow, 'user data');
  const two = install(root, 2);
  const cache = join(two, '.local-browsers');
  mkdirSync(cache);
  const three = install(root, 3);
  const binary = join(three, 'bin/browser-to-mcp');
  writeFileSync(binary, 'customized');
  const four = install(root, 4);
  renameSync(four, join(root, 'moved'));
  symlinkSync(legacy, four);
  install(root, 5);
  install(root, 6);
  assert.equal(readFileSync(workflow, 'utf8'), 'user data');
  assert.ok(existsSync(cache));
  assert.equal(readFileSync(binary, 'utf8'), 'customized');
  assert.ok(existsSync(four));
  assert.ok(existsSync(join(legacy, '.browser-to-mcp-managed')));
});

test('reject ambiguous or escaping history before attempting cleanup', (t) => {
  const root = temporary(t);
  const revision = snapshot(install(root, 1));
  for (const entries of [
    [revision, revision],
    [{ ...revision, name: '../' + revision.name }],
    [{}],
  ]) {
    writeFileSync(join(root, 'history.json'), JSON.stringify(entries));
    assert.throws(() => readHistory(root), /Invalid managed runtime history/);
    assert.ok(existsSync(join(root, revision.name)));
  }
});

test('serialize simultaneous startups and recover a dead installer lock', async (t) => {
  const root = temporary(t);
  mkdirSync(join(root, '.setup'));
  writeFileSync(join(root, '.setup', '2147483647-' + randomUUID()), '');
  let busy = false;
  const start = () =>
    withSetupLock(root, async () => {
      assert.equal(busy, false);
      busy = true;
      await delay(20);
      busy = false;
    });
  await Promise.all([start(), start()]);
  await assert.rejects(
    withSetupLock(root, async () => {
      throw new Error('interrupted');
    }),
  );
  await start();
  assert.ok(!existsSync(join(root, '.setup')));
});

test('notices require opt-in, an interactive terminal and a valid newer version', async (t) => {
  const previous = process.env;
  process.env = {};
  t.after(() => {
    process.env = previous;
  });
  for (const stream of [process.stdin, process.stdout, process.stderr]) {
    const original = Object.getOwnPropertyDescriptor(stream, 'isTTY');
    Object.defineProperty(stream, 'isTTY', { value: true, configurable: true });
    t.after(() => {
      if (original) Object.defineProperty(stream, 'isTTY', original);
      else delete stream.isTTY;
    });
  }
  let latest = '0.0.1-alpha.10';
  const request = t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, 'https://registry.npmjs.org/-/package/browser-to-mcp/dist-tags');
    assert.equal(options.redirect, 'error');
    if (!latest) throw new Error('offline');
    return { ok: true, json: async () => ({ latest }) };
  });
  const err = t.mock.method(console, 'error', () => {});
  const out = t.mock.method(console, 'log', () => {});
  const check = () => updateNotice('0.0.1-alpha.9');
  await check();
  process.env.BROWSER_TO_MCP_UPDATE_CHECK = '1';
  process.env.npm_config_offline = 'true';
  await check();
  delete process.env.npm_config_offline;
  process.env.CI = '1';
  await check();
  delete process.env.CI;
  assert.equal(request.mock.callCount(), 0);
  await check();
  assert.match(err.mock.calls[0].arguments[0], /alpha\.10.*npm install/);
  for (latest of ['0.0.1-alpha.9', '0.0.1-alpha.8', 'bad\noutput', '']) await check();
  Object.defineProperty(process.stdout, 'isTTY', { value: false });
  await check();
  assert.equal(request.mock.callCount(), 5);
  assert.equal(err.mock.callCount(), 1);
  assert.equal(out.mock.callCount(), 0);
});
